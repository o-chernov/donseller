import asyncio
import secrets

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

# Argon2id с параметрами OWASP: 19 МиБ памяти, 2 прохода, 1 поток.
# По умолчанию (RFC 9106) Argon2 берёт 64 МиБ на каждый хеш: при лимите
# контейнера 512 МБ несколько одновременных входов исчерпали бы память
_password_hash = PasswordHash(
    (Argon2Hasher(time_cost=2, memory_cost=19 * 1024, parallelism=1),)
)

# Хеш случайного пароля: с ним сверяем пароль, когда пользователя с таким
# email нет, — по времени ответа нельзя понять, есть ли такой email.
# Считается один раз при запуске
_DUMMY_PASSWORD_HASH = _password_hash.hash(secrets.token_urlsafe(16))


# Хеш — тяжёлая для процессора работа, поэтому он считается через
# asyncio.to_thread и не блокирует основной поток. Сколько хешей идёт
# одновременно, решает стандартный пул потоков: min(32, ядра + 4) —
# на сервере мощнее он сам станет больше
async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_password_hash.hash, password)


# Проверка пароля. Второе значение — новый хеш, если параметры хеширования
# с тех пор поменялись: его нужно сохранить вместо старого
async def verify_password(password: str, password_hash: str) -> tuple[bool, str | None]:
    return await asyncio.to_thread(_password_hash.verify_and_update, password, password_hash)


# Проверка пароля «вхолостую» — столько же времени, сколько настоящая
async def imitate_password_check(password: str) -> None:
    await asyncio.to_thread(_password_hash.verify, password, _DUMMY_PASSWORD_HASH)
