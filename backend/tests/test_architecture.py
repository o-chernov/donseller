import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

# Интерфейсы пользователя (страницы, позже API и бот) — деталь: ядро о них
# не знает. Ядро — домен, сервисы срезов, подписчики событий и воркер.
# Модули ядра импортируем в отдельном процессе и смотрим, какие пакеты
# загрузились: так видны и косвенные зависимости (сервис → модуль core →
# FastAPI), которых не видно по импортам самого файла

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"

# Веб-фреймворк — только во входах интерфейсов, их помощниках и main.py
WEB_FRAMEWORK_PACKAGES = frozenset({"fastapi", "starlette"})
# Шаблоны — дело страниц и писем, а не сценариев и правил
TEMPLATE_PACKAGES = frozenset({"jinja2"})

# Импортирует модули из аргументов и печатает имена всех загруженных пакетов
_PRINT_LOADED_PACKAGES = (
    "import importlib, sys\n"
    "for module_name in sys.argv[1:]:\n"
    "    importlib.import_module(module_name)\n"
    "print('\\n'.join(sorted({name.partition('.')[0] for name in sys.modules})))\n"
)


def _module_names(paths: Iterable[Path]) -> list[str]:
    return sorted(
        ".".join(path.relative_to(BACKEND_DIR).with_suffix("").parts)
        for path in paths
        if path.name != "__init__.py"
    )


# Сущности и правила, сервисы срезов
DOMAIN_AND_SERVICE_MODULES = _module_names(
    [*APP_DIR.glob("modules/*/domain/*.py"), *APP_DIR.glob("modules/*/features/*/service.py")]
)
# Подписчики событий и точка сборки воркера
WORKER_MODULES = _module_names(
    [*APP_DIR.glob("modules/*/subscribers/*.py"), APP_DIR / "worker.py"]
)


# Пакеты, которые загрузились при импорте модулей, — в чистом процессе.
# Окружение и .env у него те же, что у прогона тестов
def _packages_loaded_by(module_names: list[str]) -> set[str]:
    assert module_names, "не нашлось ни одного модуля: поменялась структура папок?"
    result = subprocess.run(
        [sys.executable, "-c", _PRINT_LOADED_PACKAGES, *module_names],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        errors="replace",
    )
    assert result.returncode == 0, result.stderr
    return set(result.stdout.split())


# Проверка самой проверки: в точке сборки сайта FastAPI должен найтись
def test_check_sees_web_framework() -> None:
    assert "fastapi" in _packages_loaded_by(["app.main"])


def test_domain_and_services_do_not_load_web_or_templates() -> None:
    loaded = _packages_loaded_by(DOMAIN_AND_SERVICE_MODULES)

    assert loaded & (WEB_FRAMEWORK_PACKAGES | TEMPLATE_PACKAGES) == set()


# Воркер собирает письма шаблонами Jinja2, но веб ему не нужен
def test_worker_does_not_load_web_framework() -> None:
    loaded = _packages_loaded_by(WORKER_MODULES)

    assert loaded & WEB_FRAMEWORK_PACKAGES == set()
