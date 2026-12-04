from enum import StrEnum

from app.core.inn import is_valid_inn
from app.modules.catalog.domain.errors import InnInvalid, LegalStatusRequired

# Статус продавца точки и его ИНН. Частных лиц без регистрации нет: регулярно
# продавать новые товары может ИП, организация или самозанятый. Самозанятые
# продают только товары своего изготовления (422-ФЗ, ст. 4) — подсказка
# об этом в форме. ИНН проверяющий сверяет с ФНС, позже его увидят
# покупатели на странице точки


class LegalStatus(StrEnum):
    INDIVIDUAL_ENTREPRENEUR = "individual_entrepreneur"
    ORGANIZATION = "organization"
    SELF_EMPLOYED = "self_employed"


# Сколько цифр в ИНН: у организации 10, у ИП и самозанятого (физлица) — 12
INN_LENGTH_BY_STATUS = {
    LegalStatus.INDIVIDUAL_ENTREPRENEUR: 12,
    LegalStatus.ORGANIZATION: 10,
    LegalStatus.SELF_EMPLOYED: 12,
}
INN_MAX_LENGTH = max(INN_LENGTH_BY_STATUS.values())

# Пробелы между группами цифр («7707 083893») убираются, в том числе
# неразрывные — их вставляют из документов
_SPACES_IN_NUMBER = str.maketrans("", "", "   \t")


def parse_legal_status(raw_status: str) -> LegalStatus:
    try:
        return LegalStatus(raw_status)
    except ValueError:
        raise LegalStatusRequired() from None


# ИНН из формы: только цифры, контрольные цифры верны, длина — по статусу.
# Статус не выбран (его ошибка уже есть) — проверяется только сам ИНН
def parse_inn(raw_inn: str, legal_status: LegalStatus | None) -> str:
    inn = raw_inn.translate(_SPACES_IN_NUMBER)
    expected_length = None if legal_status is None else INN_LENGTH_BY_STATUS[legal_status]
    if not is_valid_inn(inn) or (expected_length is not None and len(inn) != expected_length):
        raise InnInvalid(length=expected_length)
    return inn
