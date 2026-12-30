# Образ Donseller: FastAPI + uvicorn в одном процессе.
# Собирает GitHub Actions (.github/workflows/ci-cd.yml); запасной путь —
# сборка на сервере из архива коммита.

# Python 3.13, как в разработке, на Debian 13 (trixie), вариант slim.
# Минорная версия Python и релиз Debian закреплены. Исправления безопасности
# базового образа приходят при сборке с --pull (в CI — pull: true).
FROM python:3.13-slim-trixie

# Без .pyc на диске (в контейнере файловая система только для чтения),
# вывод сразу в лог, pip без кэша и без лишних предупреждений
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# Зависимости — отдельным слоем до кода: пока requirements.txt не меняется,
# Docker берёт этот слой из кэша и не ставит пакеты заново
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt

# У сайта и воркера один образ. В обычной сборке облачные клиенты не нужны.
# Тестовые и разрешённые для ИИ сборки подключают их без передачи ключа в образ.
ARG WITH_PRODUCT_AI=0
COPY backend/requirements-description.txt ./
RUN if [ "$WITH_PRODUCT_AI" = "1" ]; then pip install -r requirements.txt -r requirements-description.txt; fi

# Непривилегированный пользователь с фиксированным uid/gid 10001.
# Этот же uid должен быть владельцем папки data/, если она понадобится
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

# Скрипт запуска. Бит исполнения ставим здесь: при коммите с Windows он теряется
COPY --chmod=0755 entrypoint.prod.sh /usr/local/bin/entrypoint.prod.sh

# Код и миграции. Владелец — root: приложение не может их изменить
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app

USER 10001:10001

EXPOSE 8000

# Перед стартом entrypoint ждёт базу и применяет миграции, затем запускает CMD.
# Один воркер: всё состояние приложения (лимиты попыток) живёт в одном процессе.
# --proxy-headers: реальный IP посетителя и https — из заголовков nginx.
# --forwarded-allow-ips: доверяем заголовкам только от внутренних адресов
# (шлюз Docker-сети, сам сервер); точный адрес шлюза заранее неизвестен,
# поэтому диапазоны. uvicorn читает X-Forwarded-For справа налево и берёт
# первый внешний адрес — тот, что записал наш nginx. Подделать IP нельзя,
# даже если nginx будет дописывать заголовок, а не перезаписывать.
# Посетителей из интернета с внутренними адресами не бывает.
ENTRYPOINT ["/usr/local/bin/entrypoint.prod.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"]
