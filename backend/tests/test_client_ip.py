import asyncio
import re
from pathlib import Path

import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

# IP посетителя за nginx. Настройка --forwarded-allow-ips берётся прямо из
# Dockerfile, поэтому тест проверяет то, что поедет на сервер

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"
NGINX_VIA_DOCKER_GATEWAY = ("172.18.0.1", 51000)
REAL_VISITOR = "203.0.113.5"


def _trusted_proxy_addresses() -> str:
    match = re.search(r'"--forwarded-allow-ips", "([^"]+)"', DOCKERFILE.read_text(encoding="utf-8"))
    assert match, "в Dockerfile нет --forwarded-allow-ips"
    return match.group(1)


def _client_seen_by_app(peer: tuple[str, int], x_forwarded_for: str) -> str:
    seen: dict[str, tuple[str, int]] = {}

    async def application(scope, receive, send) -> None:
        seen["client"] = scope["client"]

    middleware = ProxyHeadersMiddleware(application, trusted_hosts=_trusted_proxy_addresses())
    scope = {
        "type": "http",
        "client": peer,
        "headers": [(b"x-forwarded-for", x_forwarded_for.encode())],
    }
    asyncio.run(middleware(scope, None, None))
    return seen["client"][0]


@pytest.mark.parametrize(
    "x_forwarded_for",
    [
        # nginx перезаписывает заголовок — так сейчас
        REAL_VISITOR,
        # nginx дописывает к присланному посетителем выдуманному адресу
        f"198.51.100.7, {REAL_VISITOR}",
        # выдуманный внутренний адрес тоже не помогает
        f"10.0.0.5, {REAL_VISITOR}",
    ],
)
def test_real_visitor_address_cannot_be_spoofed(x_forwarded_for: str) -> None:
    assert _client_seen_by_app(NGINX_VIA_DOCKER_GATEWAY, x_forwarded_for) == REAL_VISITOR


def test_header_from_untrusted_peer_is_ignored() -> None:
    assert _client_seen_by_app(("198.51.100.20", 40000), "1.2.3.4") == "198.51.100.20"
