from abc import ABC, abstractmethod
from functools import cache
from pathlib import Path

from app.core.settings import settings

# Хранилище файлов: что от него нужно и какое работает сейчас. Сервисы знают
# только FileStorage, а где лежат файлы, решает
# настройка FILE_STORAGE. Другое хранилище — новый класс и строка
# в get_file_storage

# У старых и новых ключей разные права даже в одном бакете. Переключение
# способа выдачи не должно менять место хранения уже записанного файла.
PUBLIC_FILE_PREFIX = "published/"


def direct_file_url(key: str) -> str | None:
    """Адрес только для серверного ключа из области проверенных файлов."""
    if settings.PUBLIC_MEDIA_URL and key.startswith(PUBLIC_FILE_PREFIX):
        return f"{settings.PUBLIC_MEDIA_URL}/{key}"
    return None


# Хранилище не ответило или отказало. Действие одно — повторить позже
class FileStorageError(Exception):
    pass


class StoredFileNotFound(FileStorageError):
    """Хранилище подтвердило отсутствие ключа. Ошибку сети так трактовать нельзя."""


# Методы синхронные: в запросе их вызывают через asyncio.to_thread,
# в фоновой задаче — напрямую. key — путь файла внутри хранилища,
# например photos/<id>/small.webp
class FileStorage(ABC):
    @abstractmethod
    def read(self, key: str, max_bytes: int) -> bytes:
        """Прочитать файл по серверному ключу целиком или отказать при превышении."""
        ...

    @abstractmethod
    def save(self, key: str, content: bytes, content_type: str) -> None: ...

    # Удалить файл. Файла уже нет — не ошибка: удаление можно повторять
    @abstractmethod
    def delete(self, key: str) -> None: ...

    def delete_and_verify(self, key: str) -> None:
        """Для изъятия нужен подтверждённый ответ об отсутствии объекта."""
        self.delete(key)
        try:
            self.read(key, 1)
        except StoredFileNotFound:
            return
        raise FileStorageError("После удаления файл ещё доступен")


# Папка на диске — для разработки и тестов
class LocalFileStorage(FileStorage):
    def __init__(self, root: Path) -> None:
        self.root = root

    def read(self, key: str, max_bytes: int) -> bytes:
        if max_bytes <= 0:
            raise ValueError("Нужен положительный предел чтения")
        try:
            with (self.root / key).open("rb") as source:
                content = source.read(max_bytes + 1)
        except FileNotFoundError as error:
            raise StoredFileNotFound("файл отсутствует") from error
        except OSError as error:
            raise FileStorageError("файл не прочитан") from error
        if len(content) > max_bytes:
            raise FileStorageError("файл слишком большой")
        return content

    def save(self, key: str, content: bytes, content_type: str) -> None:
        path = self.root / key
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        except OSError as error:
            raise FileStorageError(f"файл {key} не записан") from error

    def delete(self, key: str) -> None:
        try:
            (self.root / key).unlink(missing_ok=True)
        except OSError as error:
            raise FileStorageError(f"файл {key} не удалён") from error


# Хранилище из настроек, одно на процесс. Клиент S3 импортируется только
# здесь и только когда понадобился: он занимает десятки мегабайт памяти,
# а расписанию (beat) и разработке на ПК не нужен
@cache
def get_file_storage() -> FileStorage:
    if settings.FILE_STORAGE == "s3":
        from app.core.s3_file_storage import S3FileStorage

        return S3FileStorage()
    assert settings.LOCAL_MEDIA_DIR is not None
    return LocalFileStorage(settings.LOCAL_MEDIA_DIR)
