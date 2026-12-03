from pathlib import Path
from typing import Any

import jinja2

# Шаблоны писем. Свой движок Jinja2, без FastAPI и CSRF: письма собирает
# воркер, и от страниц сайта они не зависят — уйдут страницы с Jinja2,
# письма останутся. Шаблоны ищутся от папки app/modules, как и у страниц:
# "auth/emails/password_reset.html". Автоэкранирование то же, что у страниц
# (select_autoescape): только для .html, .htm и .xml, поэтому HTML-письма —
# .html, а тексты — .txt
EMAIL_TEMPLATES_ROOT_DIR = Path(__file__).parent.parent / "modules"

_email_templates = jinja2.Environment(
    loader=jinja2.FileSystemLoader(EMAIL_TEMPLATES_ROOT_DIR),
    autoescape=jinja2.select_autoescape(),
)


# Текст письма из шаблона .txt (без экранирования: это не HTML)
def render_text(template_name: str, **context: Any) -> str:
    return _email_templates.get_template(template_name).render(**context)


# HTML-письмо из шаблона .html: данные в нём экранируются автоматически
def render_html(template_name: str, **context: Any) -> str:
    return _email_templates.get_template(template_name).render(**context)
