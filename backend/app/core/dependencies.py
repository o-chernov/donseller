from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db

# Зависимости FastAPI из core — для входов интерфейсов (страниц, позже API).
# Отдельно от database.py: от него зависят все таблицы домена и воркер,
# а им FastAPI знать не нужно

# Сессия базы на один запрос
SessionDep = Annotated[AsyncSession, Depends(get_db)]
