import asyncio
import uuid

from app.core.database import worker_session
from app.modules.auth.domain.user import User


# Пользователь для письма. Задачи Celery синхронные, поэтому async-запрос
# к базе — через asyncio.run, с отдельным подключением на запуск
def load_user(user_id: str) -> User | None:
    return asyncio.run(_load_user(uuid.UUID(user_id)))


async def _load_user(user_id: uuid.UUID) -> User | None:
    async with worker_session() as session:
        return await session.get(User, user_id)
