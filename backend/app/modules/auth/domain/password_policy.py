import unicodedata
from functools import cache
from pathlib import Path

from app.modules.auth.domain.errors import (
    PasswordContainsEmail,
    PasswordTooCommon,
    PasswordTooLong,
    PasswordTooShort,
)

# Длина пароля по OWASP ASVS: от 8 до 128 символов, состав не требуем
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
# Часть email до @ ищем в пароле, только если в ней больше трёх символов:
# короткие (ann, max) совпадают случайно слишком часто
EMAIL_LOCAL_PART_MIN_LENGTH_TO_CHECK = 4

# 100 тысяч самых частых паролей из утечек. Список собрал NCSC (Великобритания),
# файл взят из SecLists (лицензия MIT):
# Passwords/Common-Credentials/100k-most-used-passwords-NCSC.txt
COMMON_PASSWORDS_FILE = Path(__file__).parent / "common_passwords.txt"


# NFC: одинаковые на вид символы, набранные по-разному (й одной буквой
# или «и» с отдельной краткой), дают один и тот же пароль
def normalize_password(raw_password: str) -> str:
    return unicodedata.normalize("NFC", raw_password)


# Требования к новому паролю (уже в NFC): длина, без email, не из списка
# популярных. Первая проверка грузит список, поэтому сервисы вызывают её
# через asyncio.to_thread
def check_new_password(password: str, email: str | None) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordTooShort(min_length=PASSWORD_MIN_LENGTH)
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordTooLong(max_length=PASSWORD_MAX_LENGTH)

    folded_password = password.casefold()
    if email is not None and _contains_email(folded_password, email):
        raise PasswordContainsEmail()
    if folded_password in _common_passwords():
        raise PasswordTooCommon()


def _contains_email(folded_password: str, email: str) -> bool:
    folded_email = email.casefold()
    local_part = folded_email.partition("@")[0]
    if folded_email in folded_password:
        return True
    return len(local_part) >= EMAIL_LOCAL_PART_MIN_LENGTH_TO_CHECK and local_part in folded_password


# Список грузится при первой проверке. В память — только строки от 8 символов:
# более короткий пароль и так не пройдёт
@cache
def _common_passwords() -> frozenset[str]:
    with COMMON_PASSWORDS_FILE.open(encoding="utf-8") as file:
        return frozenset(
            line.strip().casefold()
            for line in file
            if len(line.strip()) >= PASSWORD_MIN_LENGTH
        )
