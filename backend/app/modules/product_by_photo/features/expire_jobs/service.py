"""Периодическая сверка просроченных заданий и их временных материалов."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product_by_photo.domain.job import SuggestionJob, expire_job

BATCH_SIZE = 100


async def expire_jobs(session: AsyncSession, now: datetime) -> int:
    """Закрыть просроченные попытки и вернуть число обработанных заданий.

    Время UTC. Соблюдать порядок блокировок расчёта квот. Сверять захват,
    освободить неиспользованные резервы, учесть начатые вызовы. Удалять
    записи, связи со снимками и истёкшие результаты, сохраняя исходные фото,
    действующие ключи повтора и суточный расход. Самостоятельно завершить
    транзакцию. Повторная сверка не списывает и не возвращает квоту дважды.
    """
    # Не держать блокировки разных продавцов в одной транзакции.
    ids = list(await session.scalars(
        select(SuggestionJob.id)
        .where(SuggestionJob.expires_at <= now)
        .order_by(SuggestionJob.expires_at, SuggestionJob.id)
        .limit(BATCH_SIZE)
    ))
    await session.commit()
    processed = 0
    for job_id in ids:
        if await expire_job(session, job_id, now):
            processed += 1
        await session.commit()
    return processed
