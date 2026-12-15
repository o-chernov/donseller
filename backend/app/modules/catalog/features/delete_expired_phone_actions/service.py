"""Уборка использованных ключей, вызываемая воркером по расписанию UTC."""

from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.phone_reveal_action import UsedPhoneRevealAction


async def delete_expired_phone_actions(session: AsyncSession, now: datetime) -> int:
    """Удалить только истёкшие ключи, завершить транзакцию и вернуть их количество.

    Повторный запуск безопасен. Месячные итоги и действующие ключи не затрагивать.
    """
    result = await session.execute(
        delete(UsedPhoneRevealAction).where(UsedPhoneRevealAction.expires_at <= now)
    )
    await session.commit()
    return result.rowcount
