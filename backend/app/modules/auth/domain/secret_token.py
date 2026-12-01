import hashlib
import secrets


# Случайный ключ для cookie сессии и ссылок в письмах: 32 байта (256 бит),
# перебором не подобрать
def new_secret_token() -> str:
    return secrets.token_urlsafe(32)


# В базе хранится только sha256 ключа: утечка базы не даёт ни войти,
# ни сбросить чужой пароль
def hash_secret_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
