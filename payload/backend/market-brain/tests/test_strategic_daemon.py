# -*- coding: utf-8 -*-
"""Фоновый контур: пустой проход, отказы сети, закрытие прогнозов."""
import time

import pytest

from iki.decision.store import DecisionStore
from iki.groundtruth.schema import ObservationStore
from iki.mandate.triggers import TriggerStore
from iki.strategic.daemon import StrategicCycle, StrategicDaemon, run_once

_PAGE = """
<div class="tgme_widget_message_text">Акция! Кредит под 24% годовых</div>
<div class="tgme_widget_message_text">Требуется кредитный офицер</div>
<div class="tgme_widget_message_text">Открыли новый офис</div>
"""

TARGETS = [{"subject_id": "rival-1", "url": "https://t.me/s/rival"}]


def _daemon(tmp_path, **kw):
    base = dict(targets=TARGETS, fetch_fn=lambda _u: _PAGE,
                clock=lambda: 1000.0,
                obs_store=ObservationStore(tmp_path),
                trigger_store=TriggerStore(tmp_path),
                decision_store=DecisionStore(tmp_path))
    base.update(kw)
    return StrategicDaemon(**base)


def _on(monkeypatch, *flags):
    for f in flags:
        monkeypatch.setenv(f, "1")


# --- пустой и базовый проход ----------------------------------------------
def test_empty_cycle_is_normal(tmp_path, monkeypatch):
    for f in ("IKI_GROUNDTRUTH", "IKI_MANDATE", "IKI_STRATEGIC"):
        monkeypatch.delenv(f, raising=False)
    cyc = _daemon(tmp_path).run_once()
    assert isinstance(cyc, StrategicCycle)
    assert cyc.observations_added == 0
    assert cyc.note == "изменений нет"


def test_collects_observations(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_GROUNDTRUTH")
    cyc = _daemon(tmp_path).run_once()
    assert cyc.observations_added > 0
    assert cyc.subjects_seen == ["rival-1"]


def test_repeat_run_is_idempotent(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_GROUNDTRUTH")
    d = _daemon(tmp_path)
    first = d.run_once()
    second = d.run_once()
    assert first.observations_added > 0
    assert second.observations_added == 0, "те же наблюдения не дублируются"


def test_no_network_is_not_zero_activity(tmp_path, monkeypatch):
    """Собственная слепота не должна выглядеть как обвал у конкурента."""
    _on(monkeypatch, "IKI_GROUNDTRUTH")
    cyc = _daemon(tmp_path, fetch_fn=None).run_once()
    assert cyc.observations_added == 0
    assert any("не ноль активности" in e for e in cyc.errors)


def test_fetch_failure_does_not_break_cycle(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_GROUNDTRUTH")

    def boom(_u):
        raise RuntimeError("сеть недоступна")

    cyc = _daemon(tmp_path, fetch_fn=boom).run_once()
    assert cyc.observations_added == 0
    assert isinstance(cyc.errors, list)


def test_distress_computed_after_enough_observations(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_GROUNDTRUTH")
    store = ObservationStore(tmp_path)
    ticks = [1000.0 + 86400.0 * i for i in range(10)]
    idx = {"i": 0}

    def clock():
        v = ticks[min(idx["i"], len(ticks) - 1)]
        idx["i"] += 1
        return v

    d = StrategicDaemon(targets=TARGETS, fetch_fn=lambda _u: _PAGE,
                        clock=clock, obs_store=store,
                        trigger_store=TriggerStore(tmp_path),
                        decision_store=DecisionStore(tmp_path))
    for _ in range(10):
        d.run_once()
    assert "rival-1" in (d.last.distress or {})


# --- триггеры -------------------------------------------------------------
def test_triggers_fire_on_metrics(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_MANDATE")
    d = _daemon(tmp_path, metrics_fn=lambda: {"dpd30_rate": 0.15})
    cyc = d.run_once()
    assert any(t["metric"] == "dpd30_rate" for t in cyc.triggers_fired)


def test_triggers_not_repeated(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_MANDATE")
    d = _daemon(tmp_path, metrics_fn=lambda: {"dpd30_rate": 0.15})
    d.run_once()
    assert d.run_once().triggers_fired == []


def test_metrics_failure_is_caught(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_MANDATE")

    def boom():
        raise RuntimeError("АБС недоступна")

    cyc = _daemon(tmp_path, metrics_fn=boom).run_once()
    assert any("метрики не собраны" in e for e in cyc.errors)


def test_triggers_off_without_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("IKI_MANDATE", raising=False)
    cyc = _daemon(tmp_path, metrics_fn=lambda: {"dpd30_rate": 0.9}).run_once()
    assert cyc.triggers_fired == []


# --- закрытие прогнозов ---------------------------------------------------
def _seed_forecast(store):
    from iki.engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
    from iki.strategic import record_move
    from iki.wargame import Move, RivalBelief, evaluate_move
    g = tuple(0.8 + 0.4 * i / 16.0 for i in range(17))
    firms = [FirmSpec("us", "мы", True, 1.0, 0.85, g),
             FirmSpec("r1", "конкурент", False, 1.0, 0.95, g)]
    ev = evaluate_move(Move("speed", 0.15), firms=firms, cfg=MarketConfig(),
                       reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                       belief=RivalBelief("r1", cost_lo=0.92, cost_hi=1.0,
                                          evidence_ids=("o1",)))
    return record_move(ev, geo="UZ", product_ref="microloan", rival_id="r1",
                       store=store)


def test_matured_forecast_is_settled(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_STRATEGIC")
    store = DecisionStore(tmp_path)
    pid = _seed_forecast(store)
    d = _daemon(tmp_path, decision_store=store,
                outcome_fn=lambda p: 0.01 if p == pid else None)
    cyc = d.run_once()
    assert cyc.outcomes_settled == 1
    assert len(store.load_pairs("UZ")) == 1


def test_forecast_without_fact_stays_open(tmp_path, monkeypatch):
    """Нет факта — прогноз остаётся открытым, а не закрывается нулём."""
    _on(monkeypatch, "IKI_STRATEGIC")
    store = DecisionStore(tmp_path)
    _seed_forecast(store)
    d = _daemon(tmp_path, decision_store=store, outcome_fn=lambda _p: None)
    cyc = d.run_once()
    assert cyc.outcomes_settled == 0 and cyc.outcomes_skipped == 1
    assert store.load_pairs("UZ") == []


def test_already_closed_not_settled_twice(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_STRATEGIC")
    store = DecisionStore(tmp_path)
    pid = _seed_forecast(store)
    d = _daemon(tmp_path, decision_store=store,
                outcome_fn=lambda p: 0.01 if p == pid else None)
    d.run_once()
    assert d.run_once().outcomes_settled == 0


def test_settle_off_without_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("IKI_STRATEGIC", raising=False)
    store = DecisionStore(tmp_path)
    pid = _seed_forecast(store)
    cyc = _daemon(tmp_path, decision_store=store,
                  outcome_fn=lambda _p: 0.01).run_once()
    assert cyc.outcomes_settled == 0


# --- поток ----------------------------------------------------------------
def test_start_stop_is_safe(tmp_path, monkeypatch):
    _on(monkeypatch, "IKI_GROUNDTRUTH")
    d = _daemon(tmp_path)
    d.start(interval=1.0)
    assert d.running
    d.start(interval=1.0)                       # повторный запуск безвреден
    d.stop()
    assert not d.running


def test_run_once_helper(tmp_path, monkeypatch):
    monkeypatch.delenv("IKI_GROUNDTRUTH", raising=False)
    cyc = run_once(obs_store=ObservationStore(tmp_path),
                   trigger_store=TriggerStore(tmp_path),
                   decision_store=DecisionStore(tmp_path))
    assert cyc.to_dict()["note"] == "изменений нет"
