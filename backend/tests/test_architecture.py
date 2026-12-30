import ast
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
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
        check=False,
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


def test_product_by_photo_clients_are_loaded_only_on_demand() -> None:
    """Запуск сайта, воркера и импорт ядра не требуют клиентов описания и речи."""
    loaded = _packages_loaded_by([*DOMAIN_AND_SERVICE_MODULES, *WORKER_MODULES, "app.main"])

    assert loaded.isdisjoint({"openai", "httpx"})


# Граф импортов между модулями — правила principles.md, раздел «Импорты».
# Исходники app/core и app/modules читаются как дерево кода (ast), не
# запускаются: так видны и импорты внутри функций. Точки сборки (main.py,
# worker.py, alembic/env.py) и тесты не проверяются — им можно знать обо всех.
# Тест выше ловит косвенные зависимости от веба, этот — прямые связи
# «кто кого импортирует»

MODULES_DIR = APP_DIR / "modules"

# Группы модулей. Базовые устойчивы: от них зависят многие, сами они почти
# ни от кого. Продуктовые — сценарии и страницы. Новый модуль нужно отнести
# к одной из групп, иначе упадёт test_every_module_has_a_group
BASE_MODULES = frozenset(
    {"auth", "catalog", "cities", "photos", "product_by_photo", "seller_campaigns", "tariffs"}
)
PRODUCT_MODULES = frozenset({"management_app", "seller_app", "site"})

# Что из чужого модуля можно импортировать: продуктовому из базового —
# домен и зависимости FastAPI, базовому из базового — только домен
PARTS_OPEN_TO_PRODUCT_MODULES = frozenset({"domain", "dependencies"})
PARTS_OPEN_TO_BASE_MODULES = frozenset({"domain"})


# Импорт чужого модуля: кто импортирует ("core" или модуль), кого и какую
# часть (domain, dependencies, features, subscribers, …)
@dataclass(frozen=True)
class ModuleImport:
    file: str
    importer: str
    imported: str
    part: str
    name: str

    def __str__(self) -> str:
        return f"{self.file}: {self.name}"


def _owner(path: Path) -> str:
    parts = path.relative_to(APP_DIR).parts
    return parts[1] if parts[0] == "modules" else "core"


# Полное имя модуля в «from … import …». Относительный импорт (from . import x)
# переводится в полный: сейчас таких нет, но так тест их не пропустит
def _absolute_module(path: Path, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = path.relative_to(BACKEND_DIR).with_suffix("").parts[:-1]
    base = package[: len(package) - node.level + 1]
    return ".".join([*base, node.module] if node.module else base)


# Имена, которые импортирует файл. «from app.modules.catalog import domain» —
# импорт части модуля, поэтому к короткому имени добавляем импортируемое
def _imported_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _absolute_module(path, node)
            if module.count(".") >= 3:
                names.add(module)
            else:
                names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


@cache
def _module_imports() -> tuple[ModuleImport, ...]:
    found: set[ModuleImport] = set()
    for path in [*(APP_DIR / "core").rglob("*.py"), *MODULES_DIR.rglob("*.py")]:
        importer = _owner(path)
        for name in _imported_names(path):
            parts = name.split(".")
            if parts[:2] != ["app", "modules"] or len(parts) < 3 or parts[2] == importer:
                continue
            found.add(
                ModuleImport(
                    file=path.relative_to(BACKEND_DIR).as_posix(),
                    importer=importer,
                    imported=parts[2],
                    part=parts[3] if len(parts) > 3 else "",
                    name=name,
                )
            )
    return tuple(sorted(found, key=str))


def _report(violations: Iterable[ModuleImport]) -> str:
    return "\n".join(str(violation) for violation in violations)


# Циклы в графе «модуль → модули, которые он импортирует». Поиск в глубину:
# ребро назад, к модулю на текущем пути, и есть цикл
def _find_cycles(graph: Mapping[str, Iterable[str]]) -> list[list[str]]:
    cycles: list[list[str]] = []
    finished: set[str] = set()

    def visit(module: str, path: list[str]) -> None:
        for imported in sorted(graph.get(module, ())):
            if imported in path:
                cycles.append([*path[path.index(imported) :], imported])
            elif imported not in finished:
                visit(imported, [*path, imported])
        finished.add(module)

    for module in sorted(graph):
        if module not in finished:
            visit(module, [module])
    return cycles


def test_every_module_has_a_group() -> None:
    modules = {
        path.name
        for path in MODULES_DIR.iterdir()
        if path.is_dir() and not path.name.startswith("__")
    }

    assert BASE_MODULES.isdisjoint(PRODUCT_MODULES)
    assert modules == BASE_MODULES | PRODUCT_MODULES


# Проверка самой проверки: связь seller_app → catalog.domain есть в коде,
# и тест обязан её видеть. Иначе он сломан и остальные проверки пусты
def test_import_check_sees_imports() -> None:
    assert any(
        item.importer == "seller_app" and item.imported == "catalog" and item.part == "domain"
        for item in _module_imports()
    )


def test_core_does_not_import_modules() -> None:
    violations = [item for item in _module_imports() if item.importer == "core"]

    assert not violations, _report(violations)


# auth — самый нижний модуль: от него зависят все, сам он ни от кого
def test_auth_imports_no_other_module() -> None:
    violations = [item for item in _module_imports() if item.importer == "auth"]

    assert not violations, _report(violations)


def test_base_modules_do_not_import_product_modules() -> None:
    violations = [
        item
        for item in _module_imports()
        if item.importer in BASE_MODULES and item.imported in PRODUCT_MODULES
    ]

    assert not violations, _report(violations)


# Продуктовые модули связаны только событиями, без импортов
def test_product_modules_do_not_import_each_other() -> None:
    violations = [
        item
        for item in _module_imports()
        if item.importer in PRODUCT_MODULES and item.imported in PRODUCT_MODULES
    ]

    assert not violations, _report(violations)


# Из чужого модуля — только открытые части: features/, subscribers/
# и помощники вроде session_cookie.py — дело самого модуля
def test_other_modules_are_imported_only_through_open_parts() -> None:
    violations = [
        item
        for item in _module_imports()
        if item.imported in BASE_MODULES
        and (
            (item.importer in PRODUCT_MODULES and item.part not in PARTS_OPEN_TO_PRODUCT_MODULES)
            or (item.importer in BASE_MODULES and item.part not in PARTS_OPEN_TO_BASE_MODULES)
        )
    ]

    assert not violations, _report(violations)


def test_module_graph_has_no_cycles() -> None:
    graph: dict[str, set[str]] = defaultdict(set)
    for item in _module_imports():
        graph[item.importer].add(item.imported)

    assert _find_cycles(graph) == []


# В настоящем коде циклов нет — поиск проверяем на придуманном графе
def test_cycle_search_finds_cycles() -> None:
    assert _find_cycles({"a": ["b"], "b": ["c"], "c": ["a"]}) == [["a", "b", "c", "a"]]
    assert _find_cycles({"a": ["b"], "b": ["c"]}) == []


# Библиотеки за прокладками — principles.md, раздел «Библиотеки». Каждую знает
# один наш файл (у браузерных ещё и файл стилей), остальной код просит его
# своими словами. Уйти от библиотеки — переписать этот файл. Каркас проекта
# (FastAPI, SQLAlchemy, Celery, Jinja2) в прокладки не завёрнут

STATIC_DIR = MODULES_DIR / "site" / "static"
VENDOR_DIR = STATIC_DIR / "vendor"


# Пакеты Python и единственный файл, где их можно импортировать
PYTHON_LIBRARY_ADAPTERS = {
    "httpx": "app/modules/product_by_photo/features/process_job/deepseek_speech.py",
    "openai": "app/core/compatible_ai.py",
    "jwt": "app/core/signed_tokens.py",
    "segno": "app/core/qr_code.py",
    "reportlab": "app/core/pdf_sign.py",
    "PIL": "app/core/images.py",
    "boto3": "app/core/s3_file_storage.py",
    "botocore": "app/core/s3_file_storage.py",
}

# Браузерные библиотеки: по какому слову узнать их имена (классы, атрибуты,
# переменные) и в каких файлах сайта они могут встречаться
BROWSER_LIBRARY_ADAPTERS = {
    "sortable": {"js/photo-sorting.js"},
    "cropper": {"js/image-cropping.js", "css/photo-libraries.css"},
    "photoswipe|pswp": {"js/photo-viewing.js", "css/photo-libraries.css"},
}


def test_python_libraries_are_imported_only_by_their_adapters() -> None:
    importers: dict[str, set[str]] = defaultdict(set)
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                importers[module.partition(".")[0]].add(path.relative_to(BACKEND_DIR).as_posix())

    assert {name: importers[name] for name in PYTHON_LIBRARY_ADAPTERS} == {
        name: {adapter} for name, adapter in PYTHON_LIBRARY_ADAPTERS.items()
    }


# Имена библиотек не выходят из своих файлов: ни в шаблоны, ни в стили сайта,
# ни в другие скрипты, ни в Python
def test_browser_libraries_are_known_only_to_their_adapters() -> None:
    files = {
        path: path.read_text(encoding="utf-8")
        for pattern in ("*.py", "*.html", "*.txt", "*.css", "*.js")
        for path in MODULES_DIR.rglob(pattern)
        if VENDOR_DIR not in path.parents
    }

    for names, adapters in BROWSER_LIBRARY_ADAPTERS.items():
        mentioned_in = {
            path.relative_to(STATIC_DIR).as_posix()
            if STATIC_DIR in path.parents
            else path.relative_to(BACKEND_DIR).as_posix()
            for path, content in files.items()
            if re.search(names, content, re.IGNORECASE)
        }
        assert mentioned_in == adapters, names


# Файлы библиотек — у нас, с версией в имени папки и лицензией рядом.
# С чужих серверов страницы ничего не загружают
def test_browser_libraries_are_stored_with_version_and_license() -> None:
    folders = [path for path in VENDOR_DIR.iterdir()]

    assert {folder.name for folder in folders} == {
        "cropperjs-1.7.0",
        "photoswipe-5.4.4",
        "sortablejs-1.15.7",
    }
    for folder in folders:
        assert "MIT" in (folder / "LICENSE").read_text(encoding="utf-8"), folder.name


# Как страница, стиль или скрипт могут загрузить что-то с чужого сервера.
# Обычные ссылки (<a href>) сюда не относятся
EXTERNAL_LOADING = re.compile(
    r"""
    <(?:script|link|img)\b[^>]*\b(?:src|href)="(?:https?:)?//  # теги
    | @import\s                                                # стили из стилей
    | url\(["']?(?:https?:)?//                                 # картинки и шрифты стилей
    | \bimport\b[^;]*["']https?://                             # модули JavaScript
    """,
    re.VERBOSE,
)


def test_pages_load_nothing_from_other_servers() -> None:
    files = [*MODULES_DIR.rglob("*.html"), *STATIC_DIR.glob("*/*.css"), *STATIC_DIR.glob("*/*.js")]

    assert [
        path.name for path in files if EXTERNAL_LOADING.search(path.read_text(encoding="utf-8"))
    ] == []
    # Проверка самой проверки
    assert EXTERNAL_LOADING.search('<script src="https://cdn.example/x.js">')
    assert not EXTERNAL_LOADING.search('<a href="https://t.me/example">')


# Воркеру и расписанию картинки не нужны, а S3 — только когда есть что стирать:
# клиент S3 занял бы заметную часть их памяти
def test_worker_does_not_load_heavy_libraries_at_start() -> None:
    assert _packages_loaded_by(["app.worker"]) & {"PIL", "boto3", "botocore"} == set()
