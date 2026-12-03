import ast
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
BASE_MODULES = frozenset({"auth", "catalog", "tariffs"})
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
