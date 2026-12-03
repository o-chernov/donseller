from datetime import datetime
from enum import StrEnum
from typing import Protocol

# Проверка точек и товаров перед публикацией. Сейчас всё созданное и
# изменённое ждёт проверки; одобрять и отклонять будут админ и позже ИИ —
# одним правилом этого модуля


class ModerationStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


# Запись, которую проверяют: торговая точка или товар
class Moderated(Protocol):
    moderation_status: ModerationStatus
    moderation_requested_at: datetime


# Отправить на проверку — при создании и после правки текста. Одна функция
# на все пути. Записи «на проверке» по времени отправки — очередь для будущей
# проверки ИИ, а само время — метка версии: вердикт по старой версии не
# применится к новой. Транзакцию закрывает вызвавший сервис
def send_to_moderation(item: Moderated, now: datetime) -> None:
    item.moderation_status = ModerationStatus.PENDING
    item.moderation_requested_at = now


# Нужна ли проверка после правки: изменился проверяемый текст или запись была
# отклонена — сохранение отклонённой записи и есть повторная отправка
def needs_moderation_after_edit(item: Moderated, text_changed: bool) -> bool:
    return text_changed or item.moderation_status == ModerationStatus.REJECTED


def is_approved(item: Moderated) -> bool:
    return item.moderation_status == ModerationStatus.APPROVED
