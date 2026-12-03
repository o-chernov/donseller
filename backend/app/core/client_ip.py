from starlette.requests import Request


# IP посетителя — для лимитов по IP во входах интерфейсов. За nginx его
# подставляет uvicorn из X-Forwarded-For, и только для запросов
# от доверенных адресов (--forwarded-allow-ips в Dockerfile).
# Отдельно от счётчиков (rate_limit.py): они нужны и сервисам,
# а HTTP-запрос — только входам
def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
