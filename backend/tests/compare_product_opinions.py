"""Из backend запустить python -m tests.compare_product_opinions.

Синтетические заявки и виртуальные миллисекунды. Без клиента ИИ, БД и файлов.
Одна условная единица за начатое задание, включая потерю ответа.
"""

import json
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from math import ceil
from statistics import mean

from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationVerdict
from app.modules.catalog.domain.product_reviewer import (
    RULES_VERSION,
    Opinion,
    Recommendation,
    ReviewRequest,
    ReviewSignal,
    SignalReason,
    validate_opinion,
)

RESPONSE_MS = 200
BATCH_SIZE = 4
WAIT_LIMITS_MS = (350, 500)


@dataclass(frozen=True)
class Case:
    """Запрос второго мнения в момент подачи. Время ухода из очереди известно из сценария.

    verdict=None означает снятие редакции без решения, например при правке.
    answer=None означает неизвестный исход уже начатого запроса.
    Буквы вместо файлов обозначают неизменяемые большие копии.
    """

    product: int
    submitted_ms: int
    seller: int
    name: str
    photos: tuple[bytes, ...]
    answer: Recommendation | None
    verdict: ModerationVerdict | None
    pending_ms: int = 2000
    rules: int = RULES_VERSION

    @property
    def key(self) -> tuple[ModeratedItemKind, int, int, int]:
        return ModeratedItemKind.PRODUCT, self.product, self.submitted_ms, self.rules

    def pending(self, at_ms: int) -> bool:
        return self.submitted_ms <= at_ms < self.submitted_ms + self.pending_ms

    def request(self) -> ReviewRequest:
        return ReviewRequest({"name": self.name}, self.photos)


def sample(interval_ms: int) -> tuple[Case, ...]:
    """Два повтора доставки, включая неизвестный исход. У трёх редакций есть общее фото."""
    approved, rejected = ModerationVerdict.APPROVED, ModerationVerdict.REJECTED
    clear, risk = Recommendation.CLEAR, Recommendation.RISK
    cases = (
        Case(1, 0, 1, "Стол", (b"A", b"B"), clear, approved),
        Case(2, interval_ms, 2, "Кресло", (b"C",), risk, rejected),
        Case(3, 2 * interval_ms, 3, "Лампа", (b"D",), Recommendation.UNCERTAIN, rejected),
        Case(4, 3 * interval_ms, 4, "Подставка", (b"E",), clear, rejected),
        Case(5, 4 * interval_ms, 1, "Стол с тумбой", (b"A", b"F"), clear, approved),
        Case(6, 5 * interval_ms, 2, "Стул", (b"G",), risk, approved),
        Case(7, 6 * interval_ms, 3, "Коврик", (b"H",), None, approved),
        Case(8, 7 * interval_ms, 4, "Поднос", (b"I",), clear, approved),
        Case(9, 8 * interval_ms, 1, "Стол с полкой", (b"J", b"A"), clear, approved, pending_ms=600),
        Case(10, 9 * interval_ms, 2, "Шкаф", (b"K",), clear, approved),
    )
    return *cases, cases[0], cases[6]


def unique_cases(events: tuple[Case, ...]) -> tuple[Case, ...]:
    """Как в пилоте, повтор доставки для той же версии не открывает ещё одну попытку."""
    unique = {}
    for case in events:
        unique.setdefault(case.key, case)
    return tuple(sorted(unique.values(), key=lambda case: case.submitted_ms))


def dispatches(
    cases: tuple[Case, ...], size: int, max_wait_ms: int,
) -> Iterator[tuple[int, tuple[Case, ...]]]:
    """Отправить при заполнении или по таймеру первого задания, даже при тишине в очереди."""
    if size < 1 or max_wait_ms < 0:
        raise ValueError("Нужны положительный размер и неотрицательное ожидание")
    waiting: list[Case] = []

    def flush() -> Iterator[tuple[int, tuple[Case, ...]]]:
        deadline = waiting[0].submitted_ms + max_wait_ms
        active = tuple(item for item in waiting if item.pending(deadline))
        if active:
            yield deadline, active

    for case in cases:
        now = case.submitted_ms
        if waiting and waiting[0].submitted_ms + max_wait_ms <= now:
            yield from flush()
            waiting.clear()
        waiting = [item for item in waiting if item.pending(now)]
        if case.pending(now):
            waiting.append(case)
        if len(waiting) == size:
            yield now, tuple(waiting)
            waiting.clear()
    if waiting:
        yield from flush()


def answer_for(request: ReviewRequest, result: Recommendation) -> Opinion:
    signals = (ReviewSignal(SignalReason.POOR_PHOTO, "photo", 1),) if result == Recommendation.RISK else ()
    return Opinion(result, signals, tuple(request.fields), tuple(range(1, len(request.photos) + 1)))


def validated_answers(
    requests: dict[int, ReviewRequest], replies: Iterable[tuple[int, Opinion]],
) -> dict[int, Recommendation]:
    """Корреляция по номеру задания. Неоднозначный ответ не влияет на соседние задания."""
    rows = list(replies)
    occurrences = Counter(token for token, _ in rows if type(token) is int)
    accepted = {}
    for token, opinion in rows:
        if type(token) is not int or token not in requests or occurrences[token] != 1:
            continue
        try:
            validate_opinion(opinion, requests[token])
        except ValueError:
            continue
        accepted[token] = opinion.recommendation
    return accepted


@dataclass(frozen=True)
class Attempt:
    case: Case
    sent_ms: int
    recommendation: Recommendation | None

    @property
    def wait_ms(self) -> int:
        return self.sent_ms - self.case.submitted_ms


def simulate(cases: tuple[Case, ...], size: int, max_wait_ms: int) -> tuple[int, list[Attempt]]:
    """У каждого задания собственный запрос. Имитатор отвечает с конца, пропуская потерянные."""
    attempts = []
    envelopes = 0
    for sent_ms, group in dispatches(cases, size, max_wait_ms):
        envelopes += 1
        jobs = dict(enumerate(group, start=len(attempts) + 1))
        requests = {token: case.request() for token, case in jobs.items()}
        answers = validated_answers(requests, (
            (token, answer_for(requests[token], case.answer))
            for token, case in reversed(jobs.items()) if case.answer is not None
        ))
        for token, case in jobs.items():
            advice = answers.get(token) if case.pending(sent_ms + RESPONSE_MS) else None
            attempts.append(Attempt(case, sent_ms, advice))
    return envelopes, attempts


def ratio(total: int, count: int) -> float | None:
    return round(total / count, 3) if count else None


def measure(events: tuple[Case, ...], size: int, max_wait_ms: int) -> dict:
    cases = unique_cases(events)
    envelopes, attempts = simulate(cases, size, max_wait_ms)
    decisions = [case for case in cases if case.verdict is not None]
    approvals = [case.pending_ms for case in decisions if case.verdict == ModerationVerdict.APPROVED]
    paired = [item for item in attempts if item.recommendation is not None and item.case.verdict is not None]
    uncertain = sum(item.recommendation == Recommendation.UNCERTAIN for item in paired)
    waits = sorted(item.wait_ms for item in attempts)
    return {
        "repeated_events": len(events) - len(cases),
        "envelopes": envelopes,
        "started": len(attempts),
        "manual_decisions": len(decisions),
        "paired": len(paired),
        "without_opinion": len(decisions) - len(paired),
        "units_per_decision": ratio(len(attempts), len(decisions)),
        "units_per_paired": ratio(len(attempts), len(paired)),
        "units_per_conclusive": ratio(len(attempts), len(paired) - uncertain),
        "wait_mean_ms": mean(waits) if waits else None,
        "wait_p95_ms": waits[ceil(len(waits) * 0.95) - 1] if waits else None,
        "opinion_mean_ms": mean(item.wait_ms + RESPONSE_MS for item in paired) if paired else None,
        "approval_mean_ms": mean(approvals) if approvals else None,
        "uncertain": uncertain,
        "missed": sum(
            item.recommendation == Recommendation.CLEAR and item.case.verdict == ModerationVerdict.REJECTED
            for item in paired
        ),
        "false_alarms": sum(
            item.recommendation == Recommendation.RISK and item.case.verdict == ModerationVerdict.APPROVED
            for item in paired
        ),
    }


def measure_reuse(events: tuple[Case, ...]) -> dict:
    """Верхняя граница совпадений при одном профиле и без истечения срока.

    Проверяем гипотезу отдельно от пакетов. Что потеряем, если убрать из запроса
    фото, для которого раньше уже был общий clear? Независимых выводов по фото
    в контракте нет. Нельзя дописывать пропущенные номера за исполнителя.
    """
    _, attempts = simulate(unique_cases(events), size=1, max_wait_ms=0)
    first_clear_ms = {}
    total = overlaps = shortened = incomplete = 0
    for attempt in attempts:
        case = attempt.case
        request = case.request()
        total += len(request.photos)
        remaining = []
        for photo in request.photos:
            key = case.seller, photo, case.rules
            if key in first_clear_ms and first_clear_ms[key] <= attempt.sent_ms:
                overlaps += 1
            else:
                remaining.append(photo)
            if attempt.recommendation == Recommendation.CLEAR:
                first_clear_ms.setdefault(key, attempt.sent_ms + RESPONSE_MS)
        if len(remaining) < len(request.photos):
            shortened += 1
            partial = ReviewRequest(request.fields, tuple(remaining))
            try:
                validate_opinion(answer_for(partial, Recommendation.CLEAR), request)
            except ValueError:
                incomplete += 1
    return {
        "full_requests": len(attempts),
        "photos": total,
        "seen_after_clear": overlaps,
        "shortened_requests": shortened,
        "incomplete_opinions": incomplete,
    }


if __name__ == "__main__":
    comparisons = []
    for interval in (100, 1000):
        events = sample(interval)
        comparisons.append({
            "interval_ms": interval,
            "single": measure(events, 1, 0),
            "batches": {limit: measure(events, BATCH_SIZE, limit) for limit in WAIT_LIMITS_MS},
            "reuse": measure_reuse(events),
        })
    print(json.dumps({"response_ms": RESPONSE_MS, "batch_size": BATCH_SIZE, "comparisons": comparisons}, indent=2))
