import asyncio
import sys

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.settings import settings

# Миграции при запуске контейнера (entrypoint.prod.sh): применяются только
# новые, повторный запуск безопасен. Особый случай — откат: прежняя версия
# видит в базе отметку миграции, которой у неё нет, и alembic остановил бы
# запуск («Can't locate revision»), а сайт лежал бы. Тогда миграции
# пропускаем: таблицы уже на месте, а наши миграции только добавляют.
# Поэтому применённую миграцию нельзя переименовать или удалить: новая
# версия приняла бы базу за «более новую» и молча пропустила свои миграции.
# Запуск из папки с alembic.ini: python -m app.core.migrations

ALEMBIC_CONFIG_FILE = "alembic.ini"


# Отметки миграций в базе. В пустой базе их нет
async def _applied_revisions() -> set[str]:
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            heads = await connection.run_sync(
                lambda sync_connection: MigrationContext.configure(
                    sync_connection
                ).get_current_heads()
            )
    finally:
        await engine.dispose()
    return set(heads)


# Миграции, которые знает этот код
def _known_revisions(config: Config) -> set[str]:
    return {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}


# Применить новые миграции. Возвращает, применялись ли они: False — база
# новее кода, миграции пропущены
def apply_migrations() -> bool:
    config = Config(ALEMBIC_CONFIG_FILE)
    unknown = asyncio.run(_applied_revisions()) - _known_revisions(config)
    if unknown:
        print(
            f"migrations: в базе миграция {', '.join(sorted(unknown))}, которой нет в этой "
            "версии кода (откат) — миграции пропущены",
            file=sys.stderr,
        )
        return False
    command.upgrade(config, "head")
    return True


if __name__ == "__main__":
    apply_migrations()
