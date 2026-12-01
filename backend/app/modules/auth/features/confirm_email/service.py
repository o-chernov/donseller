from sqlalchemy.ext.asyncio import AsyncSession

from app.core.outbox import add_event
from app.modules.auth.domain.email_confirmation import read_email_confirmation_token
from app.modules.auth.domain.errors import ConfirmationLinkInvalid
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.domain.user import User


# Подтвердить email по ссылке из письма. Ссылка действует, только если email
# у пользователя тот же, что в ссылке. Повторное подтверждение ничего не меняет
async def confirm_email(session: AsyncSession, token: str) -> None:
    user_id, email = read_email_confirmation_token(token)
    user = await session.get(User, user_id)
    if user is None or user.email != email:
        raise ConfirmationLinkInvalid()
    if not user.is_email_verified:
        user.is_email_verified = True
        await session.commit()


# Отправить письмо с подтверждением ещё раз. Письмо отправит воркер
# по событию; подтверждённому email письмо не нужно
async def request_email_confirmation(session: AsyncSession, user: User) -> None:
    if user.is_email_verified:
        return
    add_event(session, AuthEvent.EMAIL_CONFIRMATION_REQUESTED, {"user_id": str(user.id)})
    await session.commit()
