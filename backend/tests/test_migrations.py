import pytest
from alembic import command
from alembic.config import Config

from app.core import migrations
from conftest import query

# Миграции при запуске контейнера: новые применяются, а после отката, когда
# база новее кода, запуск не падает

# Отметка миграции, которой нет в коде, — так база выглядит для прежней версии
UNKNOWN_REVISION = "ffffffffffff"


def _current_revision() -> str:
    return query("SELECT version_num FROM alembic_version")[0]["version_num"]


# База тестов уже создана миграциями: повторный запуск ничего не меняет
def test_up_to_date_database_is_left_as_is() -> None:
    before = _current_revision()

    assert migrations.apply_migrations() is True

    assert _current_revision() == before


def test_newer_database_skips_migrations(capsys: pytest.CaptureFixture[str]) -> None:
    before = _current_revision()
    query("UPDATE alembic_version SET version_num = :revision", revision=UNKNOWN_REVISION)
    try:
        # Проверка самой проверки: обычный запуск alembic на такой базе падает
        with pytest.raises(Exception, match="Can't locate revision"):
            command.upgrade(Config(migrations.ALEMBIC_CONFIG_FILE), "head")

        assert migrations.apply_migrations() is False

        assert _current_revision() == UNKNOWN_REVISION
        assert "миграции пропущены" in capsys.readouterr().err
    finally:
        query("UPDATE alembic_version SET version_num = :revision", revision=before)
