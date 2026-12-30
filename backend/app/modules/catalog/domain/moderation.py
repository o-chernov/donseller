import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_multiline
from app.modules.catalog.domain.errors import (
    ModerationItemChanged,
    RejectionCommentRequired,
    RejectionCommentTooLong,
    RejectionReasonRequired,
)

# Проверка точек и товаров перед публикацией. Всё созданное и изменённое ждёт
# проверки. Решает админ, позже ИИ — одним правилом (moderation_decision.py).
# Здесь — статусы, причины отказа и условие, при котором решение применяется


class ModerationStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


# Решение проверяющего
class ModerationVerdict(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


# Статус записи после решения
STATUS_BY_VERDICT = {
    ModerationVerdict.APPROVED: ModerationStatus.APPROVED,
    ModerationVerdict.REJECTED: ModerationStatus.REJECTED,
}


# Что проверяют
class ModeratedItemKind(StrEnum):
    TRADE_POINT = "trade_point"
    PRODUCT = "product"
    STOREFRONT_BANNER = "storefront_banner"


# Кто принял решение. Проверка ИИ добавится новым значением: в базе VARCHAR
# без CHECK, миграция не понадобится
class ModeratorKind(StrEnum):
    ADMIN = "admin"


@dataclass(frozen=True)
class Moderator:
    kind: ModeratorKind
    # Админ, принявший решение; у ИИ его не будет
    admin_id: uuid.UUID | None


# Причина отказа. Названия и подсказки для людей — в шаблоне
# catalog/templates/rejection_reasons.html. Список меняется выпуском
class RejectionReason(StrEnum):
    # Точка торгует тем, за чем не едут посмотреть лично: например,
    # канцелярской мелочью, которую удобнее купить на маркетплейсе
    NOT_IN_PROFILE = "not_in_profile"
    PROHIBITED_GOODS = "prohibited_goods"
    MISLEADING_INFO = "misleading_info"
    UNCLEAR_TEXT = "unclear_text"
    CONTACTS_IN_TEXT = "contacts_in_text"
    OFFENSIVE_TEXT = "offensive_text"
    POOR_PHOTO = "poor_photo"
    PHOTO_MISMATCH = "photo_mismatch"
    CONTACTS_ON_PHOTO = "contacts_on_photo"
    SOMEONE_ELSES_PHOTO = "someone_elses_photo"
    OTHER = "other"


# Причины, которые подходят и точке, и товару, — в порядке списка выбора
_COMMON_REJECTION_REASONS = (
    RejectionReason.PROHIBITED_GOODS,
    RejectionReason.MISLEADING_INFO,
    RejectionReason.UNCLEAR_TEXT,
    RejectionReason.CONTACTS_IN_TEXT,
    RejectionReason.OFFENSIVE_TEXT,
    RejectionReason.POOR_PHOTO,
    RejectionReason.PHOTO_MISMATCH,
    RejectionReason.CONTACTS_ON_PHOTO,
    RejectionReason.SOMEONE_ELSES_PHOTO,
    RejectionReason.OTHER,
)
# Причины для каждого вида записи. «Не по профилю» — только у точки:
# профиль — про то, кто продаёт, а мелочь в подходящем магазине допустима
REJECTION_REASONS: dict[ModeratedItemKind, tuple[RejectionReason, ...]] = {
    ModeratedItemKind.TRADE_POINT: (RejectionReason.NOT_IN_PROFILE, *_COMMON_REJECTION_REASONS),
    ModeratedItemKind.PRODUCT: _COMMON_REJECTION_REASONS,
    ModeratedItemKind.STOREFRONT_BANNER: _COMMON_REJECTION_REASONS,
}

# Комментарий проверяющего к отказу — не длиннее 500 символов
REJECTION_COMMENT_MAX_LENGTH = 500


# Отказ: причина из списка и комментарий. Собирает parse_rejection
@dataclass(frozen=True)
class Rejection:
    reason: RejectionReason
    comment: str | None


# Запись, которую проверяют: торговая точка или товар
class Moderated(Protocol):
    moderation_status: ModerationStatus
    moderation_requested_at: datetime


# Что проверяют у записи: тексты, id фото и id аватарки. Значения — в том
# виде, в каком их копия уходит в журнал решений (JSON)
type ModeratedContent = dict[str, str | list[str] | None]

# Под этими ключами — id фото, под остальными — текст. Ключи записаны
# в журнале решений: переименовать их нельзя
PHOTOS_CONTENT_KEY = "photos"
AVATAR_CONTENT_KEY = "avatar"


# Запись для решения: вид, сама запись, продавец и проверяемое — его копия
# уходит в журнал. Собирают trade_point.py и product.py
@dataclass(frozen=True)
class ModerationSubject:
    kind: ModeratedItemKind
    item_id: uuid.UUID
    item: Moderated
    seller_id: uuid.UUID
    content: ModeratedContent


# Отправить на проверку — при создании и после правки проверяемого. Одна
# функция на все пути. Записи «на проверке» по времени отправки — очередь
# проверки, а само время — метка версии: решение по старой версии
# не применится к новой. Транзакцию закрывает вызвавший сервис
def send_to_moderation(item: Moderated, now: datetime) -> None:
    item.moderation_status = ModerationStatus.PENDING
    item.moderation_requested_at = now


def _texts(content: ModeratedContent) -> ModeratedContent:
    return {
        key: value
        for key, value in content.items()
        if key not in (PHOTOS_CONTENT_KEY, AVATAR_CONTENT_KEY)
    }


def checked_photo_ids(content: ModeratedContent) -> frozenset[str]:
    avatar_id = content.get(AVATAR_CONTENT_KEY)
    return frozenset([*(content.get(PHOTOS_CONTENT_KEY) or ()), *([avatar_id] if avatar_id else ())])


# Фото и аватарка, которых не было в прежней версии, — только их и нужно
# смотреть. По этой функции правка решает, нужна ли проверка, «Проверка»
# ставит метку «Новое», а ИИ потом выберет, что отправить на разбор
def find_new_photo_ids(before: ModeratedContent, after: ModeratedContent) -> frozenset[str]:
    return checked_photo_ids(after) - checked_photo_ids(before)


# Нужна ли проверка после правки. before и after — проверяемое до и после неё.
# - Отклонённая запись: сохранение и есть повторная отправка.
# - Запись на проверке: любое изменение — новая версия. Иначе продавец убрал
#   бы фото с телефоном, а проверяющий отклонил бы запись за него: в журнале
#   остался бы отказ без самого фото.
# - Одобренная: новый текст или новое фото. Убрать проверенное фото,
#   переставить или сменить главное можно без проверки
def needs_moderation_after_edit(
    item: Moderated, before: ModeratedContent, after: ModeratedContent
) -> bool:
    if item.moderation_status == ModerationStatus.APPROVED:
        return _texts(after) != _texts(before) or bool(find_new_photo_ids(before, after))
    return item.moderation_status == ModerationStatus.REJECTED or after != before


def is_approved(item: Moderated) -> bool:
    return item.moderation_status == ModerationStatus.APPROVED


def _reason_or_none(raw_reason: str) -> RejectionReason | None:
    try:
        return RejectionReason(raw_reason)
    except ValueError:
        return None


# Отказ из формы: причина — из списка своего вида записи, комментарий —
# до 500 символов, для «Другого» обязателен. Управляющие символы комментария
# становятся пробелами: NUL база не примет. Ответ ИИ пройдёт через эту же
# функцию — правило одно
def parse_rejection(kind: ModeratedItemKind, raw_reason: str, raw_comment: str) -> Rejection:
    errors: list[AppError] = []
    reason = _reason_or_none(raw_reason)
    if reason not in REJECTION_REASONS[kind]:
        reason = None
        errors.append(RejectionReasonRequired())

    comment = clean_multiline(raw_comment) or None
    if comment is not None and len(comment) > REJECTION_COMMENT_MAX_LENGTH:
        errors.append(RejectionCommentTooLong(max_length=REJECTION_COMMENT_MAX_LENGTH))
    if reason == RejectionReason.OTHER and comment is None:
        errors.append(RejectionCommentRequired())

    if errors or reason is None:
        raise ValidationFailed(errors)
    return Rejection(reason=reason, comment=comment)


# Применяется ли решение. Оно — о версии, которую видел проверяющий: если
# продавец с тех пор поправил текст или фото, время отправки другое и решение
# не применяется — одобрить невиденное нельзя. Повтор того же решения
# (двойной клик) ничего не меняет. Решают только запись «на проверке».
# Менять принятое решение позже разрешит условие здесь — в одном месте
def should_apply_verdict(
    item: Moderated, verdict: ModerationVerdict, checked_requested_at: datetime
) -> bool:
    if item.moderation_requested_at != checked_requested_at:
        raise ModerationItemChanged()
    if item.moderation_status == STATUS_BY_VERDICT[verdict]:
        return False
    if item.moderation_status != ModerationStatus.PENDING:
        raise ModerationItemChanged()
    return True
