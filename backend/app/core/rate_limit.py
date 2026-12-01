import math
import time

from starlette.requests import Request

# Сколько ключей держать, прежде чем выбросить закончившиеся окна
_MAX_TRACKED_KEYS = 10_000


# Лимит попыток по ключу (IP, email, id пользователя) в памяти процесса:
# не больше max_attempts за окно window_seconds. Приложение работает одной
# копией (uvicorn --workers 1), поэтому счётчики общие для всех запросов.
# После перезапуска они обнуляются — для защиты от перебора этого достаточно
class InMemoryRateLimiter:
    def __init__(self, max_attempts: int, window_seconds: int) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._windows: dict[str, tuple[float, int]] = {}

    # Учесть попытку. Возвращает, через сколько секунд можно снова,
    # или None, если лимит не превышен
    def hit(self, key: str) -> int | None:
        now = time.monotonic()
        if len(self._windows) >= _MAX_TRACKED_KEYS:
            self._forget_finished_windows(now)

        window_started_at, attempts = self._windows.get(key, (now, 0))
        if now - window_started_at >= self.window_seconds:
            window_started_at, attempts = now, 0
        attempts += 1
        self._windows[key] = (window_started_at, attempts)

        if attempts > self.max_attempts:
            return max(1, math.ceil(window_started_at + self.window_seconds - now))
        return None

    def reset(self) -> None:
        self._windows.clear()

    def _forget_finished_windows(self, now: float) -> None:
        self._windows = {
            key: window
            for key, window in self._windows.items()
            if now - window[0] < self.window_seconds
        }


# IP посетителя. За nginx его подставляет uvicorn из X-Forwarded-For, и только
# для запросов от доверенных адресов (--forwarded-allow-ips в Dockerfile)
def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
