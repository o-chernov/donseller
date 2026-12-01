from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user_session import revoke_session


# Выход: отозвать сессию. Работает и без живой сессии, повторный выход
# ничего не меняет
async def log_out(session: AsyncSession, session_token: str | None, now: datetime) -> None:
    if session_token is None:
        return
    await revoke_session(session, session_token, now)
    await session.commit()
