# -*- coding: utf-8 -*-
"""Замкнутый контур самокоррекции.

Здесь проверяется не «правит ли веса» — правит любая система. Проверяется то,
из-за чего самокорректирующиеся системы портятся незаметно:

* правка по одному промаху. Прогноз не обязан совпадать каждый раз; подвинув
  коэффициент под последнюю ошибку, портим следующий прогноз;
* сверка с пересмотренной задним числом цифрой. Даёт точность выше настоящей
  и не вызывает ни одной ошибки;
* правка задним числом самого прогноза. Достаточно «уточнить» границы — и
  точность прекрасна навсегда;
* объяснение модели, двигающее веса. Правдоподобная выдумка закрепляется в
  коэффициентах, и следующий прогноз хуже, а причина записана красиво.
"""

from __future__ import annotations

import time

import pytest

from iki import selfcorrect as sc
from iki.selfcorrect import correct, explain, loop, snapshot, verify

DAY = 86400.0
T0 = 1_700_000_000.0


def _snap(point=0.05, low=0.0, high=0.10, made=T0, horizon=T0 + 30 * DAY,
          inputs=None, kind=snapshot.KIND_PRICE, subject="прокат"):
    s = snapshot.Snapshot(kind=kind, subject=subject, made_at=made,
                          horizon_at=horizon, point=point, low=low, high=high,
                          stated_probability=0.8, seed=1,
                          model_version="test",
                          inputs=dict(inputs or {"перенос": 0.5}))
    s.snapshot_id = s.fingerprint()
    return s


def _fact(value, occurred=None, known=None, subject="прокат"):
    occurred = T0 + 30 * DAY if occurred is None else occurred
    known = occurred + DAY if known is None else known
    return verify.Fact(subject=subject, value=value, occurred_at=occurred,
                       known_at=known, source_ref="тест:факт")


# ─────────────────────────────── 1. фиксация среза
def test_a_snapshot_keeps_what_is_needed_to_repeat_the_run():
    """Без коэффициентов ошибка есть, а чинить нечего."""
    s = _snap()
    d = s.to_dict()
    assert d["прогноз"] == 0.05 and d["нижняя"] == 0.0
    assert d["зерно"] == 1 and d["версия"] == "test"
    assert d["входы"] == {"перенос": 0.5}
    assert d["горизонт"] > d["сделан"]


def test_a_snapshot_survives_a_round_trip():
    s = _snap()
    back = snapshot.Snapshot.from_dict(s.to_dict())
    assert back.fingerprint() == s.fingerprint()
    assert not back.tampered


def test_editing_a_snapshot_afterwards_is_visible():
    """Достаточно «уточнить» границы — и точность прекрасна навсегда."""
    s = _snap()
    s.high = 99.0
    assert s.tampered


def test_a_tampered_snapshot_is_not_verified():
    s = _snap()
    s.point = 0.12
    v = verify.verify(s, _fact(0.12))
    assert v.outcome == "сверить нечем"
    assert "правился" in v.note


def test_snapshots_are_taken_from_a_cone():
    """Цена и вероятность кризиса пишутся ОТДЕЛЬНО: они проверяются
    по-разному — величиной и частотой."""
    from iki import ensemble

    cone = ensemble.forecast(steps=6, seed=2, n_consumers=60, tolerance=0.05)
    got = snapshot.from_cone(cone, "рынок", T0 + 30 * DAY, made_at=T0, seed=2)
    kinds = {s.kind for s in got}
    assert snapshot.KIND_PRICE in kinds
    assert snapshot.KIND_CRISIS in kinds
    assert all(s.snapshot_id for s in got)


# ─────────────────────────────── 2. сверка с фактом
def test_a_hit_inside_the_interval_is_a_hit():
    v = verify.verify(_snap(), _fact(0.08))
    assert v.outcome == "попал" and v.in_interval


def test_a_miss_is_a_miss_even_with_a_small_error():
    v = verify.verify(_snap(point=0.05, low=0.04, high=0.06), _fact(0.065))
    assert v.outcome == "мимо" and not v.in_interval


def test_a_fact_from_the_future_is_refused():
    """Сверка знанием, которого на момент проверки не существовало."""
    s = _snap()
    f = _fact(0.08, known=T0 + 60 * DAY)
    with pytest.raises(verify.FactFromTheFuture):
        verify.verify(s, f, at=T0 + 31 * DAY)


def test_a_fact_from_another_period_is_refused():
    s = _snap()
    v = verify.verify(s, _fact(0.08, occurred=T0 + 5 * DAY,
                               known=T0 + 6 * DAY))
    assert v.outcome == "сверить нечем"
    assert "другой период" in v.note


def test_a_fact_without_a_source_is_refused():
    with pytest.raises(ValueError):
        verify.Fact(subject="x", value=1.0, occurred_at=T0, known_at=T0,
                    source_ref="")


def test_calibration_measures_honesty_not_just_error():
    """Модель, попадающая в свой интервал ровно как обещала, честна —
    даже если точка всегда чуть мимо."""
    snaps = [_snap(point=0.05, low=0.0, high=0.10) for _ in range(10)]
    verdicts = [verify.verify(s, _fact(0.06 + i * 0.001))
                for i, s in enumerate(snaps)]
    c = verify.calibration(verdicts, snaps)
    assert c.n == 10 and c.hits == 10
    assert c.observed == 1.0
    assert c.stated == pytest.approx(0.8)
    assert not c.overconfident


def test_overconfidence_is_named():
    """Обещали попадать чаще, чем попадаем."""
    snaps = [_snap(point=0.05, low=0.049, high=0.051) for _ in range(10)]
    verdicts = [verify.verify(s, _fact(0.09)) for s in snaps]
    c = verify.calibration(verdicts, snaps)
    assert c.observed == 0.0 and c.overconfident


# ─────────────────────────────── 4. правка только систематического
def test_a_single_miss_changes_nothing():
    """Прогноз не обязан совпадать каждый раз."""
    snaps = [_snap()]
    verdicts = [verify.verify(snaps[0], _fact(0.09))]
    ok, why = correct.is_systematic(verdicts)
    assert not ok and "минимуме" in why
    rep = correct.propose(verdicts, {"перенос": 0.5})
    assert rep.applied == [] and rep.skipped


def test_scattered_errors_change_nothing():
    """Ошибки в разные стороны означают, что модель права, а шумит мир."""
    snaps = [_snap() for _ in range(10)]
    facts = [0.09, 0.01, 0.08, 0.02, 0.07, 0.03, 0.09, 0.01, 0.06, 0.04]
    verdicts = [verify.verify(s, _fact(f)) for s, f in zip(snaps, facts)]
    ok, why = correct.is_systematic(verdicts)
    assert not ok and "разные стороны" in why


def test_a_systematic_bias_is_corrected():
    """Все ошибки в одну сторону — дело в модели, а не в разбросе."""
    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]
    ok, why = correct.is_systematic(verdicts)
    assert ok and "занижаем" in why
    rep = correct.propose(verdicts, {"перенос": 0.5})
    assert rep.applied
    a = rep.applied[0]
    assert a.after > a.before, "занижали — коэффициент обязан вырасти"


def test_a_correction_is_bounded():
    """Модель, переставляющая себя вдвое по одной пачке данных, так же легко
    переставится обратно на следующей."""
    snaps = [_snap(point=0.01) for _ in range(12)]
    verdicts = [verify.verify(s, _fact(5.0)) for s in snaps]
    rep = correct.propose(verdicts, {"перенос": 0.5})
    a = rep.applied[0]
    assert abs(a.moved / a.before) <= correct.MAX_STEP + 1e-9


def test_only_half_the_measured_bias_is_closed():
    """Полная компенсация по конечной выборке — подгонка под неё."""
    assert 0.0 < correct.DAMPING < 1.0


def test_corrections_are_reversible_and_journalled():
    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]
    rep = correct.propose(verdicts, {"перенос": 0.5})
    d = rep.to_dict()
    assert d["поправлено"][0]["было"] == 0.5
    assert d["поправлено"][0]["наблюдений"] == 12
    assert d["поправлено"][0]["почему"]
    new = correct.apply({"перенос": 0.5}, rep)
    assert new["перенос"] != 0.5
    assert new is not None


def test_apply_does_not_mutate_the_old_values():
    """Старые значения нужны, чтобы правку можно было откатить."""
    old = {"перенос": 0.5}
    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]
    correct.apply(old, correct.propose(verdicts, old))
    assert old == {"перенос": 0.5}


def test_the_rule_is_stated_in_the_report():
    rep = correct.propose([], {"перенос": 0.5})
    assert "систематический" in rep.to_dict()["правило"]


# ─────────────────────────────── 3. модель объясняет, но не правит
class _Answer:
    ok = True
    data = {"цепочка": ["подорожало сырьё", "подорожал прокат",
                        "перенос был занижен"],
            "можно было учесть": ["рост цен на сырьё был в новостях"],
            "нельзя было предвидеть": ["авария на заводе"],
            "уверенность": "средняя"}


class _Session:
    available = True

    def ask_json(self, *a, **k):
        return _Answer()


def test_the_model_builds_a_causal_chain(monkeypatch):
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]
    cal = verify.calibration(verdicts, snaps)
    e = explain.explain(verdicts, cal, events=["рост цен на сырьё"],
                        session=_Session())
    assert e.known and len(e.chain) == 3
    assert e.author == "локальная модель"
    assert "→" in e.text()


def test_the_explanation_never_moves_a_coefficient(monkeypatch):
    """Правдоподобная выдумка, двигающая веса, закрепляется навсегда.

    Один и тот же измеренный сдвиг обязан давать одну и ту же правку — с
    объяснением модели и без него.
    """
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]

    without = correct.propose(verdicts, {"перенос": 0.5})
    with_text = correct.propose(verdicts, {"перенос": 0.5},
                                explanation="что угодно, хоть выдумка")
    assert without.applied[0].after == with_text.applied[0].after
    assert with_text.applied[0].explanation


def test_the_explainer_never_sees_client_rows(monkeypatch):
    """Уходит сводка расхождения, а не выгрузка."""
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    seen = {}

    class _Spy:
        available = True

        def ask_json(self, key, system, user, **k):
            seen["user"] = user
            return _Answer()

    snaps = [_snap() for _ in range(12)]
    verdicts = [verify.verify(s, _fact(0.11)) for s in snaps]
    explain.explain(verdicts, verify.calibration(verdicts, snaps),
                    session=_Spy())
    import json as _json
    payload = _json.loads(seen["user"])
    assert set(payload) == {"расхождение", "события периода"}
    assert "сверок" in payload["расхождение"]


def test_without_the_flag_there_is_no_explanation(monkeypatch):
    monkeypatch.delenv("IKI_HYPOTHESES", raising=False)

    class _Boom:
        available = True

        def ask_json(self, *a, **k):
            raise AssertionError("модель не должна спрашиваться")

    e = explain.explain([verify.Verdict(snapshot_id="x", kind="цена",
                                        subject="s", predicted=1.0,
                                        actual=1.0, outcome="попал")],
                        verify.Calibration(), session=_Boom())
    assert not e.known and "выключена флагом" in e.note


# ─────────────────────────────── замкнутый круг
def test_the_full_round_closes(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    j = loop.Journal(root=tmp_path)
    snaps = [_snap() for _ in range(12)]
    for s in snaps:
        j.save_snapshot(s)
    facts = {s.snapshot_id: _fact(0.11) for s in snaps}

    r = loop.run(snaps, facts, events=["рост цен"], session=_Session(),
                 journal=j)
    assert len(r.verified) == 12
    assert r.calibration and r.calibration.n == 12
    assert r.correction and r.correction.applied
    assert r.new_inputs["перенос"] > 0.5
    assert "Сверено прогнозов: 12" in r.text()
    assert j.verdicts() and j.corrections()


def test_accuracy_says_unknown_when_nothing_is_verified(tmp_path):
    """Пока журнал пуст, честный ответ — «не знаем», а не ноль."""
    got = loop.accuracy(loop.Journal(root=tmp_path))
    assert got["сверок"] == 0
    assert "неизвестна" in got["ответ"]
    assert got["калибровка"] is None


def test_accuracy_is_computed_once_the_journal_fills(tmp_path):
    j = loop.Journal(root=tmp_path)
    snaps = [_snap() for _ in range(12)]
    loop.run(snaps, {s.snapshot_id: _fact(0.08) for s in snaps}, journal=j)
    got = loop.accuracy(j)
    assert got["сверок"] == 12 and got["доля попаданий"] == 1.0


def test_due_lists_only_matured_and_unverified(tmp_path):
    j = loop.Journal(root=tmp_path)
    ripe = _snap(horizon=T0 - DAY)
    green = _snap(horizon=T0 + 365 * DAY, point=0.07)
    j.save_snapshot(ripe)
    j.save_snapshot(green)
    due = j.due(at=T0)
    assert [s.snapshot_id for s in due] == [ripe.snapshot_id]


def test_a_verified_snapshot_is_not_offered_again(tmp_path):
    j = loop.Journal(root=tmp_path)
    s = _snap(horizon=T0 - DAY)
    j.save_snapshot(s)
    loop.run([s], {s.snapshot_id: _fact(0.08, occurred=T0 - DAY,
                                        known=T0 - DAY)}, journal=j)
    assert j.due(at=T0) == []


def test_a_round_without_facts_says_so():
    r = loop.run([_snap()], {})
    assert not r.verified
    assert "честный ответ" in r.text()
