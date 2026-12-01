from pathlib import Path

from fastapi.templating import Jinja2Templates

# Шаблоны страниц лежат в модулях рядом со своими роутерами. Ищем их от папки
# app/modules, поэтому имя шаблона — путь от неё: "auth/features/login/login.html".
# Автоэкранирование Jinja2Templates включает только для .html, .htm и .xml,
# поэтому все шаблоны — .html
TEMPLATES_ROOT_DIR = Path(__file__).parent.parent / "modules"

templates = Jinja2Templates(directory=TEMPLATES_ROOT_DIR)
