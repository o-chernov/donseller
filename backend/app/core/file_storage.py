from abc import ABC, abstractmethod
from functools import cache
from pathlib import Path

from app.core.settings import settings

# Хранилище файлов: что от него нужно и какое работает сейчас. Сервисы знают
# только FileStorage — сохранить и удалить, — а где лежат файлы, решает
# настройка FILE_STORAGE. Другое хранилище — новый класс и строка
# в get_file_storage


# Хранилище не ответило или отказало. Действие одно — повторить позже
class FileStorageError(Exception):
    pass


# Методы синхронные: в запросе их вызывают через asyncio.to_thread,
# в фоновой задаче — напрямую. key — путь файла внутри хранилища,
# например photos/<id>/small.webp
class FileStorage(ABC):
    @abstractmethod
    def save(self, key: str, content: bytes, content_type: str) -> None: ...

    # Удалить файл. Файла уже нет — не ошибка: удаление можно повторять
    @abstractmethod
    def delete(self, key: str) -> None: ...


# Папка на диске — для разработки и тестов
class LocalFileStorage(FileStorage):
    def __init__(self, root: Path) -> None:
        self.root = root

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


# Адрес файла для браузера
def file_url(key: str) -> str:
    return f"{settings.MEDIA_URL}/{key}"
