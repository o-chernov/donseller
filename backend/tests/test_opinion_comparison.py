"""Проверки офлайн-сравнения. Выполняются с pytest --noconftest."""

from dataclasses import replace

import pytest
from compare_product_opinions import (
    BATCH_SIZE,
    RESPONSE_MS,
    answer_for,
    dispatches,
    measure,
    measure_reuse,
    sample,
    simulate,
    unique_cases,
    validated_answers,
)

from app.modules.catalog.domain.product_reviewer import Recommendation, ReviewRequest


def test_full_groups_and_tail_flush_without_another_arrival():
    cases = unique_cases(sample(100))
    groups = list(dispatches(cases, BATCH_SIZE, 500))
    assert [(sent, len(group)) for sent, group in groups] == [(300, 4), (700, 4), (1300, 2)]
    assert tuple(item for _, group in groups for item in group) == cases
    assert all(0 <= sent - item.submitted_ms <= 500 for sent, group in groups for item in group)


def test_partial_group_does_not_wait_for_next_arrival():
    cases = unique_cases(sample(1000))
    assert list(dispatches(cases, 4, 500)) == [(case.submitted_ms + 500, (case,)) for case in cases]
    assert list(dispatches(cases, 4, 0)) == [(case.submitted_ms, (case,)) for case in cases]


def test_edit_while_waiting_or_in_flight_only_new_set_can_be_used():
    first = replace(sample(100)[0], pending_ms=100, verdict=None)
    edited = replace(first, submitted_ms=100, name="Стол с полкой", photos=(b"B", b"F"), pending_ms=2000)
    cases = unique_cases((first, edited, first))
    assert len(cases) == 2
    count, grouped = simulate(cases, 4, 500)
    assert count == len(grouped) == 1
    assert grouped[0].case.request() == ReviewRequest({"name": "Стол с полкой"}, (b"B", b"F"))
    assert grouped[0].recommendation == Recommendation.CLEAR
    _, separate = simulate(cases, 1, 0)
    assert [item.recommendation for item in separate] == [None, Recommendation.CLEAR]


def test_manual_decision_wins_at_send_time_and_at_response_time():
    first = sample(100)[0]
    before_send = measure((replace(first, pending_ms=500),), 4, 500)
    assert before_send["envelopes"] == before_send["started"] == 0
    assert before_send["manual_decisions"] == before_send["without_opinion"] == 1
    assert before_send["units_per_paired"] is None
    during = measure((replace(first, pending_ms=500 + RESPONSE_MS),), 4, 500)
    assert during["started"] == during["without_opinion"] == 1
    assert during["paired"] == 0


def test_independent_requests_out_of_order_missing_duplicate_unknown_and_incomplete_replies():
    cases = sample(100)[:6]
    requests = {token: case.request() for token, case in enumerate(cases, start=1)}
    assert cases[0].seller != cases[1].seller
    assert requests[1] == ReviewRequest({"name": "Стол"}, (b"A", b"B"))
    assert requests[2] == ReviewRequest({"name": "Кресло"}, (b"C",))
    clear = answer_for(requests[1], Recommendation.CLEAR)
    risk = answer_for(requests[2], Recommendation.RISK)
    answers = validated_answers(requests, [
        (6, risk), (99, risk), (True, risk), (5, replace(clear, checked_photos=(1,))),
        (4, risk), (4, answer_for(requests[4], Recommendation.CLEAR)), (2, risk), (1, clear),
    ])
    assert answers == {1: Recommendation.CLEAR, 2: Recommendation.RISK, 6: Recommendation.RISK}


@pytest.mark.parametrize(("interval", "envelopes", "wait"), [(100, 3, 210), (1000, 10, 500)])
def test_comparison_counts_started_jobs_even_when_a_reply_is_lost(interval, envelopes, wait):
    events = sample(interval)
    single = measure(events, 1, 0)
    batch = measure(events, BATCH_SIZE, 500)
    faster = measure(events, BATCH_SIZE, 350)
    assert single["envelopes"] == 10 and batch["envelopes"] == envelopes
    assert single["wait_mean_ms"] == 0 and batch["wait_mean_ms"] == wait
    assert single["paired"] == 9 and batch["paired"] == 8
    assert faster["paired"] == 9 and faster["envelopes"] == envelopes
    assert faster["units_per_conclusive"] == single["units_per_conclusive"] == 1.25
    # Среди успевших ответов выборки разные. Сравниваем ожидание всех отправленных.
    assert single["wait_mean_ms"] < faster["wait_mean_ms"] < batch["wait_mean_ms"]
    assert faster["wait_p95_ms"] == 350 and batch["wait_p95_ms"] == 500
    for report in (single, faster, batch):
        assert report["repeated_events"] == 2
        assert report["started"] == report["manual_decisions"] == 10
        assert report["units_per_decision"] == 1
        assert report["approval_mean_ms"] == 1800
        assert report["missed"] == report["false_alarms"] == report["uncertain"] == 1
    assert batch["units_per_paired"] > single["units_per_paired"]


def test_mean_among_delivered_opinions_excludes_the_late_result():
    cases = unique_cases(sample(100))
    _, faster = simulate(cases, BATCH_SIZE, 350)
    _, slower = simulate(cases, BATCH_SIZE, 500)
    for early, late in zip(faster, slower, strict=True):
        assert early.case.key == late.case.key
        assert early.wait_ms <= late.wait_ms
    assert faster[8].recommendation == Recommendation.CLEAR and slower[8].recommendation is None
    assert measure(cases, BATCH_SIZE, 350)["opinion_mean_ms"] == pytest.approx(388.889, abs=0.001)
    assert measure(cases, BATCH_SIZE, 500)["opinion_mean_ms"] == 387.5


def test_shared_photo_is_still_required_for_the_final_set():
    assert measure_reuse(sample(100)) == {
        "full_requests": 10, "photos": 13, "seen_after_clear": 2,
        "shortened_requests": 2, "incomplete_opinions": 2,
    }


def test_only_count_prior_clear_for_same_owner_copy_and_rules():
    first = sample(100)[0]
    later = replace(first, submitted_ms=3000, photos=(b"A",), name="Другой товар")
    assert measure_reuse((first, later))["seen_after_clear"] == 1
    for changed in (
        replace(later, seller=2), replace(later, photos=(b"new",)),
        replace(later, rules=first.rules + 1), replace(later, submitted_ms=100),
    ):
        assert measure_reuse((first, changed))["seen_after_clear"] == 0
    for answer in (None, Recommendation.RISK, Recommendation.UNCERTAIN):
        assert measure_reuse((replace(first, answer=answer), later))["seen_after_clear"] == 0
    assert len(unique_cases((first, replace(first, rules=first.rules + 1)))) == 2
