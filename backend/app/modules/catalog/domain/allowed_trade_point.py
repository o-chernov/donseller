from sqlalchemy import ColumnElement, and_, not_, select

from app.modules.auth.domain.user import User, not_blocked_condition
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.cities.domain.city import City, connected_city_condition

# Допущена ли точка на сайт: продавец не заблокирован и город подключён.
# Одно правило для очереди проверки, порога и мест в акциях, потом —
# для каталога и страницы точки. Появится блокировка самой точки — её
# условие добавится сюда, остальной код не изменится.
# Условия — подзапросы EXISTS, привязанные к строке точки (correlate): так
# правило работает и в запросах, где продавец уже присоединён ради email


def _seller_not_blocked() -> ColumnElement[bool]:
    return (
        select(User.id)
        .where(User.id == TradePoint.seller_id, not_blocked_condition())
        .correlate(TradePoint)
        .exists()
    )


def _city_connected() -> ColumnElement[bool]:
    return (
        select(City.id)
        .where(City.id == TradePoint.city_id, connected_city_condition())
        .correlate(TradePoint)
        .exists()
    )


def allowed_trade_point_condition() -> ColumnElement[bool]:
    return and_(_seller_not_blocked(), _city_connected())


# Точки, которые ждут подключения своего города. Заблокированных не считаем:
# их не покажут и после подключения
def waiting_for_city_condition() -> ColumnElement[bool]:
    return and_(_seller_not_blocked(), not_(_city_connected()))
