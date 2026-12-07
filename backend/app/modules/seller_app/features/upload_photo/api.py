import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect

from app.core.csrf import CSRF_HEADER_NAME, CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.modules.auth.dependencies import SellerDep
from app.modules.seller_app.features.upload_photo.service import upload_photo

# Загрузка фото — вход JSON API. Первый клиент — формы точки и товара
# на сайте (static/js/photo-files.js), следующие — мини-приложения: им
# останется добавить вход по токену. Ошибки — core/api_errors.py

router = APIRouter(prefix="/api")

# Имя поля с файлом в запросе multipart/form-data
FILE_FIELD = "file"


class UploadedPhoto(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    small_url: str
    medium_url: str
    large_url: str
    width: int
    height: int


# Файл из запроса. Поля нет или в нём не файл — пустое содержимое:
# дальше это «не картинка»
async def _read_file(request: Request) -> bytes:
    async with request.form(max_files=1, max_fields=1) as form:
        file = form.get(FILE_FIELD)
        return await file.read() if isinstance(file, UploadFile) else b""


# Тело запроса разбираем сами и только после проверок: если объявить файл
# параметром, FastAPI прочитал бы его раньше всего остального
@router.post("/photos", status_code=201, response_model=UploadedPhoto)
async def upload_photo_endpoint(
    request: Request, session: SessionDep, seller: SellerDep
) -> UploadedPhoto | Response:
    if not is_csrf_valid(request, request.headers.get(CSRF_HEADER_NAME, "")):
        raise CsrfTokenInvalid()
    try:
        photo = await upload_photo(
            session, seller.id, lambda: _read_file(request), datetime.now(UTC)
        )
    except ClientDisconnect:
        # Человек закрыл страницу посреди загрузки: отвечать некому,
        # и в логе это не ошибка
        return Response(status_code=400)
    return UploadedPhoto.model_validate(photo)
