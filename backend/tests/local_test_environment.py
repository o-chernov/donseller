"""Изоляция тестовых настроек до создания движка БД и загрузки клиентов приложения."""

import os
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

# Тесты работают с отдельной базой donseller_test на том же сервере PostgreSQL,
# что и локальная база из .env. Адрес подменяем до импорта приложения:
# движок базы создаётся при импорте
TEST_DATABASE_NAME = "donseller_test"
LOCAL_DATABASE_URL = make_url(dotenv_values(".env")["DATABASE_URL"])
_test_database_url = LOCAL_DATABASE_URL.set(database=TEST_DATABASE_NAME)
os.environ["DATABASE_URL"] = _test_database_url.render_as_string(hide_password=False)

# Для тестовой БД никогда не наследуем допуск к внешней обработке.
os.environ["PRODUCT_AI_READY"] = "false"
os.environ["MODERATION_AI_READY"] = "false"
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["PRODUCT_AI_ALLOWED_PROVIDERS"] = '["deepseek"]'
os.environ["YANDEX_AI_API_KEY"] = ""
os.environ["YANDEX_AI_FOLDER_ID"] = ""
os.environ["OPENAI_DIRECT_API_KEY"] = ""

# Фото тестов — в своей временной папке, а не там, где фото разработчика.
# Папка исчезнет вместе с процессом
_media_directory = tempfile.TemporaryDirectory(
    prefix="donseller-test-media-", ignore_cleanup_errors=True
)
MEDIA_DIR = Path(_media_directory.name)
os.environ["FILE_STORAGE"] = "local"
os.environ["PUBLIC_MEDIA_URL"] = ""
os.environ["TEMPORARY_PHOTO_LIMIT_MIB"] = "1024"
os.environ["LOCAL_MEDIA_DIR"] = str(MEDIA_DIR)
