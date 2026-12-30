import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

# Модели всех модулей — для автогенерации миграций. Новая таблица —
# новый импорт здесь
import app.core.outbox
import app.modules.auth.domain.login_attempt
import app.modules.auth.domain.password_change_request
import app.modules.auth.domain.password_reset_token
import app.modules.auth.domain.personal_data_consent
import app.modules.auth.domain.user
import app.modules.auth.domain.user_session
import app.modules.catalog.domain.moderation_decision
import app.modules.catalog.domain.opinion_settings
import app.modules.catalog.domain.phone_reveal_action
import app.modules.catalog.domain.phone_reveal_count
import app.modules.catalog.domain.photo_publication
import app.modules.catalog.domain.product
import app.modules.catalog.domain.product_category
import app.modules.catalog.domain.product_opinion
import app.modules.catalog.domain.product_photo
import app.modules.catalog.domain.storefront_banner
import app.modules.catalog.domain.trade_point
import app.modules.catalog.domain.trade_point_phone
import app.modules.catalog.domain.trade_point_photo
import app.modules.cities.domain.city
import app.modules.management_app.domain.user_block
import app.modules.photos.domain.photo
import app.modules.photos.domain.temporary_photo_file
import app.modules.product_by_photo.domain.availability
import app.modules.product_by_photo.domain.job
import app.modules.product_by_photo.domain.job_photo
import app.modules.product_by_photo.domain.job_recording
import app.modules.product_by_photo.domain.settings
import app.modules.product_by_photo.domain.tariff_policy
import app.modules.product_by_photo.domain.usage
import app.modules.seller_campaigns.domain.campaign
import app.modules.seller_campaigns.domain.campaign_award
import app.modules.seller_campaigns.domain.campaign_run  # noqa: F401 — регистрация таблиц в Base.metadata
from alembic import context
from app.core.database import Base
from app.core.settings import settings

config = context.config

# Логи приложения не выключаем: в тестах миграции идут в том же процессе
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.SQLALCHEMY_DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(
        settings.SQLALCHEMY_DATABASE_URL, poolclass=pool.NullPool
    )
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
