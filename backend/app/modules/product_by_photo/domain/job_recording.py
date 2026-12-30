"""Запись доступна только во время выполнения задания с голосом."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import ForeignKey, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.product_by_photo.domain.speech_transcriber import VoiceRecording


@dataclass(frozen=True)
class JobRecording:
    """Закрытая запись по id задания, вне обычной выборки статуса и галереи.

    Срок не превышает срок выполнения задания. Строку удалить сразу после
    распознавания, при отказе или истечении. Расшифровку здесь не хранить.
    """

    job_id: uuid.UUID
    recording: VoiceRecording = field(repr=False)


class JobRecordingRow(Base):
    """Звук не загружается с заданием и недоступен через каталог фотографий."""

    __tablename__ = "product_assistance_job_recordings"

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_assistance_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[bytes]
    duration_ms: Mapped[int]


def store_recording(session: AsyncSession, item: JobRecording) -> None:
    """Записать проверенный WAV в той же транзакции, что и резерв."""
    session.add(JobRecordingRow(
        job_id=item.job_id, content=item.recording.content, duration_ms=item.recording.duration_ms
    ))


async def read_recording(session: AsyncSession, job_id: uuid.UUID) -> VoiceRecording | None:
    """Вызывать только после успешного захвата задания."""
    row = await session.get(JobRecordingRow, job_id)
    return VoiceRecording(row.content, row.duration_ms) if row is not None else None


async def delete_recording(session: AsyncSession, job_id: uuid.UUID) -> None:
    """Прямое удаление без загрузки байтов при отказе или истечении."""
    await session.execute(delete(JobRecordingRow).where(JobRecordingRow.job_id == job_id))
