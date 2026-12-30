"""Живой локальный сайт для явных проверок в браузере."""

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
import uvicorn

from app.core import csrf
from app.main import app


@asynccontextmanager
async def live_site(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """Запустить приложение на свободном локальном порту с настоящими страницами и БД."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        # Реальный Origin случайного локального порта. Проверка CSRF остаётся включённой.
        monkeypatch.setattr(csrf, "SITE_ORIGIN", origin)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("Тестовый сервер не запустился")
                    await asyncio.sleep(0.01)
            yield origin
        finally:
            server.should_exit = True
            await serving
