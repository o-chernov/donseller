"""Единственное место работы с SDK совместимых подключений. Один запрос без повторов."""

import base64
import json
import math
from importlib.util import find_spec

_MAX_OUTPUT_TOKENS = 2048


class InvalidModelReply(Exception):
    """Нет одного завершённого JSON-объекта без вызовов инструментов."""


class ModelUnavailable(Exception):
    """Только сведения, нужные для классификации сбоя. Не сохранять текст ответа."""

    def __init__(self, status: int | None = None, delay: str | None = None, *, connection: bool = False):
        super().__init__()
        self.status = status
        self.delay = delay
        self.connection = connection


def _messages(instruction: str, data: dict, photos: tuple[bytes, ...]) -> list[dict[str, object]]:
    text = json.dumps(data, ensure_ascii=False)
    content: list[dict[str, object]] = [{"type": "text", "text": text}]
    for photo in photos:
        encoded = base64.b64encode(photo).decode("ascii")
        content.append(
            {"type": "image_url", "image_url": {"url": "data:image/webp;base64," + encoded}}
        )
    return [{"role": "system", "content": instruction}, {"role": "user", "content": content}]


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Запретить два значения одного ключа, в том числе внутри сигнала."""
    data = dict(pairs)
    if len(data) != len(pairs):
        raise InvalidModelReply()
    return data


class CompatibleAIClient:
    @staticmethod
    def is_installed() -> bool:
        """Проверить наличие пакета в сборке без импорта клиента и обращения к сети."""
        return find_spec("openai") is not None

    def __init__(
        self, *, api_key: str, timeout_seconds: float, base_url: str, model: str, project: str | None = None,
    ) -> None:
        """Получить секрет от сборки воркера. Создавать клиент только по требованию.

        Использовать TLS с проверкой сертификата и конечные таймауты.
        Отключить автоматические повторы и журналирование содержимого.
        """
        if not api_key.strip() or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Для обращения к модели нужны ключ и положительный таймаут")
        self._api_key = api_key.strip()
        self._base_url = base_url
        self._model = model
        self._project = project
        self._timeout_seconds = timeout_seconds

    def complete(self, instruction: str, data: dict, photos: tuple[bytes, ...]) -> dict:
        """Передать текст и WebP, принять объект. Формат полей проверяет вызывающий адаптер."""
        try:
            import openai
        except ImportError:
            raise ModelUnavailable() from None

        # Не наследовать идентификаторы чужого проекта OpenAI из окружения
        # и не пересылать материалы при перенаправлении на другой адрес.
        try:
            with openai.OpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                project=self._project,
                max_retries=0,
                timeout=self._timeout_seconds,
                http_client=openai.DefaultHttpx2Client(follow_redirects=False, trust_env=False),
                default_headers={
                    "OpenAI-Organization": openai.omit, "OpenAI-Project": self._project or openai.omit,
                },
            ) as client:
                response = client.chat.completions.create(
                    model=self._model,
                    messages=_messages(instruction, data, photos),
                    response_format={"type": "json_object"},
                    reasoning_effort="none",
                    max_tokens=_MAX_OUTPUT_TOKENS,
                    stream=False,
                )
        except (openai.APIResponseValidationError, json.JSONDecodeError):
            raise InvalidModelReply() from None
        except openai.APIStatusError as error:
            status = error.status_code
            if status in (400, 413, 422):
                raise InvalidModelReply() from None
            raise ModelUnavailable(status, error.response.headers.get("retry-after")) from None
        except openai.APIConnectionError:
            raise ModelUnavailable(connection=True) from None
        except openai.OpenAIError:
            raise ModelUnavailable() from None

        choices = getattr(response, "choices", None)
        if not isinstance(choices, list) or len(choices) != 1:
            raise InvalidModelReply()
        choice = choices[0]
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        if (
            getattr(choice, "finish_reason", None) != "stop"
            or getattr(message, "refusal", None)
            or getattr(message, "tool_calls", None)
            or getattr(message, "function_call", None)
            or not isinstance(content, str)
        ):
            raise InvalidModelReply()
        try:
            result = json.loads(content, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            raise InvalidModelReply() from None
        if not isinstance(result, dict):
            raise InvalidModelReply()
        return result
