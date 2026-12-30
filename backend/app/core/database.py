import enum
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import ClassVar

from sqlalchemy import DateTime, Enum, MetaData
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.settings import settings


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map: ClassVar[dict] = {
        datetime: DateTime(timezone=True),
        enum.Enum: Enum(
            enum.Enum,
            native_enum=False,
            length=None,
            validate_strings=True,
            values_callable=lambda members: [
                member.value for member in members],
        ),
    }
    __mapper_args__: ClassVar[dict[str, bool]] = {"eager_defaults": True}


# Небольшой пул: не больше 10 подключений (5 постоянных + 5 временных),
# у роли базы на сервере лимит 40. pool_pre_ping проверяет подключение
# перед выдачей: база перезапускается при еженедельном обновлении.
engine = create_async_engine(
    settings.SQLALCHEMY_DATABASE_URL,
    # В параметрах запроса могут быть закрытые материалы, в том числе байты записи.
    hide_parameters=True,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
)
session_factory = async_sessionmaker(engine, expire_on_commit=False)


# Сессия базы на один запрос. Зависимость FastAPI из неё (SessionDep) —
# в core/dependencies.py: от этого файла зависят все таблицы домена
# и воркер, а им FastAPI не нужен
async def get_db() -> AsyncGenerator[AsyncSession]:
    async with session_factory() as session:
        yield session


# Сессия базы для фоновых задач воркера. Celery синхронный: задача запускает
# async-код через asyncio.run, и у каждого запуска свой цикл событий. Поэтому
# и движок свой, без пула (NullPool), и закрывается в конце запуска
@asynccontextmanager
async def worker_session() -> AsyncGenerator[AsyncSession]:
    worker_engine = create_async_engine(
        settings.SQLALCHEMY_DATABASE_URL, poolclass=NullPool, hide_parameters=True
    )
    try:
        async with async_sessionmaker(worker_engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await worker_engine.dispose()
