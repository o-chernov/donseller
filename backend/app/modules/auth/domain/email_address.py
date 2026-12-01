from email_validator import EmailNotValidError, validate_email

from app.modules.auth.domain.errors import EmailInvalid


# Email: проверка формата (без запросов в DNS) и нижний регистр.
# Ivan@Mail.ru и ivan@mail.ru — один человек, поэтому email храним и ищем
# только в нижнем регистре
def normalize_email(raw_email: str) -> str:
    try:
        validated = validate_email(raw_email.strip(), check_deliverability=False)
    except EmailNotValidError:
        raise EmailInvalid() from None
    return validated.normalized.lower()
