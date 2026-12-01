from datetime import datetime, timedelta

from sqlalchemy import String, case, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.auth.domain.user import EMAIL_MAX_LENGTH

# Не больше 10 неудачных попыток входа на один email за 15 минут
MAX_FAILED_LOGIN_ATTEMPTS = 10
LOGIN_ATTEMPTS_WINDOW = timedelta(minutes=15)


# Счётчик попыток входа по email, а не по пользователю: так же ограничиваются
# и несуществующие аккаунты, и по ответу нельзя понять, есть ли такой email
class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), primary_key=True)
    failed_count: Mapped[int]
    window_started_at: Mapped[datetime]


# Учесть попытку до проверки пароля: одним запросом увеличить счётчик
# или начать новое окно, если прошлое закончилось. Атомарно, без гонок между
# параллельными попытками. Возвращает (номер попытки в окне, начало окна).
# Не коммитит: сервис коммитит счётчик сразу, до проверки пароля
async def count_login_attempt(
    session: AsyncSession, email: str, now: datetime
) -> tuple[int, datetime]:
    window_is_over = LoginAttempt.window_started_at <= now - LOGIN_ATTEMPTS_WINDOW
    statement = (
        insert(LoginAttempt)
        .values(email=email, failed_count=1, window_started_at=now)
        .on_conflict_do_update(
            index_elements=[LoginAttempt.email],
            set_={
                "failed_count": case(
                    (window_is_over, 1), else_=LoginAttempt.failed_count + 1
                ),
                "window_started_at": case(
                    (window_is_over, now), else_=LoginAttempt.window_started_at
                ),
            },
        )
        .returning(LoginAttempt.failed_count, LoginAttempt.window_started_at)
    )
    row = (await session.execute(statement)).one()
    return row.failed_count, row.window_started_at


# Успешный вход сбрасывает счётчик. Не коммитит
async def forget_login_attempts(session: AsyncSession, email: str) -> None:
    await session.execute(delete(LoginAttempt).where(LoginAttempt.email == email))
