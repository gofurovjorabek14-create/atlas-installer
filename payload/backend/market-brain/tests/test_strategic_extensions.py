# -*- coding: utf-8 -*-
"""Расширения слоя: N игроков, стохастика, теневой доход, overlap, DAG,
масштабы, триггеры, леджер, API и CLI."""
import json
import math

import pytest

from iki.engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
from iki.ffc import (CausalDAG, CycleError, ScaleForecast, aggregate_up,
                     do_effect, reconcile, reliable_horizon)
from iki.groundtruth import (BorrowerGraph, PaymentBehavior, build_from_loans,
                             calibrate_on_verified, concentration,
                             estimate_income, estimate_overlap)
from iki.mandate import (Trigger, TriggerStore, default_triggers,
                         evaluate_triggers)
from iki.strategic import DECISION_CLASS
from iki.wargame import (Distribution, MarketProcess, Move, OUParams,
                         RivalBelief, check_equilibrium, make_rngs, play_market,
                         regime_probabilities, simulate_move, worst_coalition)


def _grid(lo=0.8, hi=1.2, n=17):
    return tuple(lo + (hi - lo) * i / (n - 1) for i in range(n))


def _firms(costs=(0.85, 0.90, 0.95)):
    return [FirmSpec("f%d" % i, "игрок %d" % i, i == 0, 1.0, c, _grid())
            for i, c in enumerate(costs)]


# --- (1) N игроков --------------------------------------------------------
def test_market_of_three_converges_and_shares_sum_to_one():
    res = play_market(_firms(), MarketConfig(), RegulatorSpec())
    assert abs(sum(res.shares) - 1.0) < 1e-9
    assert len(res.prices) == 3


def test_equilibrium_check_finds_profitable_deviation():
    firms = _firms()
    bad = [1.2, 0.8, 0.8]          # заведомо не равновесие для конкурентов
    chk = check_equilibrium(bad, firms, MarketConfig())
    assert chk.is_equilibrium is False and chk.deviator


def test_our_firm_never_counted_as_deviator():
    chk = check_equilibrium([0.8, 1.0, 1.0], _firms(), MarketConfig())
    assert "f0" not in chk.gains


def test_worst_coalition_is_found_and_costs_us():
    firms = _firms()
    risk = worst_coalition([1.0, 1.0, 1.0], firms, MarketConfig(), our_idx=0,
                           max_size=2)
    assert risk is not None
    assert len(risk.members) >= 1
    assert isinstance(risk.stable, bool)


def test_coalitions_skipped_on_large_markets():
    many = _firms(tuple(0.85 + 0.01 * i for i in range(12)))
    res = play_market(many, MarketConfig(), RegulatorSpec())
    assert res.coalition is None


# --- (2) стохастика -------------------------------------------------------
def test_ou_returns_to_mean():
    ou = OUParams(theta=0.5, mu=1.0, sigma=0.0)
    x = 3.0
    for _ in range(20):
        x = ou.step(x, 0.0)
    assert abs(x - 1.0) < 0.01


def test_regime_chain_is_sticky():
    p = regime_probabilities("normal", periods=1)
    assert p["normal"] > 0.85
    far = regime_probabilities("normal", periods=60)
    assert abs(sum(far.values()) - 1.0) < 1e-6
    assert far["normal"] < p["normal"]


def test_regime_probabilities_deterministic():
    assert regime_probabilities("tightening", 12) == regime_probabilities(
        "tightening", 12)


def test_process_step_is_reproducible():
    rnd, unif = make_rngs(7)
    a = MarketProcess()
    seq_a = [a.step(rnd, unif)[0] for _ in range(10)]
    rnd, unif = make_rngs(7)
    b = MarketProcess()
    seq_b = [b.step(rnd, unif)[0] for _ in range(10)]
    assert seq_a == seq_b


def test_simulation_returns_distribution_not_mean():
    d = simulate_move(lambda demand, regime: demand - 0.9, periods=12,
                      n_paths=500, seed=3)
    assert isinstance(d, Distribution)
    assert d.q05 < d.q50 < d.q95
    assert 0.0 <= d.p_loss <= 1.0


def test_stress_regime_lowers_payoff():
    normal = simulate_move(lambda d, r: d, periods=6, n_paths=400, seed=5,
                           process=MarketProcess(regime="normal"))
    stress = simulate_move(lambda d, r: d, periods=6, n_paths=400, seed=5,
                           process=MarketProcess(regime="funding_stress"))
    assert stress.q50 < normal.q50


# --- (3) теневой доход ----------------------------------------------------
def test_no_history_gives_wide_interval_and_inferred_flag():
    inc = estimate_income(declared=1000.0, employment="trade")
    assert inc.inferred is True
    assert inc.hi > inc.lo
    assert inc.estimated > inc.declared


def test_budget_employment_has_almost_no_shadow():
    a = estimate_income(declared=1000.0, employment="budget")
    b = estimate_income(declared=1000.0, employment="trade")
    assert a.multiplier < b.multiplier


def test_shadow_estimate_is_capped():
    inc = estimate_income(declared=1000.0, employment="trade",
                          behavior=PaymentBehavior(
                              n_months=36, payments=tuple([100.0] * 36),
                              on_time_ratio=1.0, prepayments=9))
    assert inc.multiplier <= 4.0


def test_credibility_falls_with_wider_interval():
    narrow = estimate_income(declared=1000.0, employment="budget")
    wide = estimate_income(declared=1000.0, employment="trade")
    assert narrow.credibility > wide.credibility


def test_unknown_employment_maps_to_unknown_bucket():
    assert estimate_income(declared=100.0, employment="алхимик").employment == "unknown"


def test_calibration_ignores_thin_segments():
    rows = [{"employment": "payroll", "declared": 100, "verified": 130}] * 3
    assert calibrate_on_verified(rows) == {}


def test_calibration_learns_from_verified():
    rows = [{"employment": "payroll", "declared": 100, "verified": 150}] * 8
    cal = calibrate_on_verified(rows)
    assert "payroll" in cal and cal["payroll"][0] == pytest.approx(0.5, abs=1e-6)


# --- (4) overlapping loans ------------------------------------------------
def _graph():
    g = BorrowerGraph()
    for i in range(1, 12):
        g.add("c0", "c%d" % i, "employer")
    return g


def test_community_statistics_transfer_to_unknown_members():
    g = _graph()
    declared = {"c%d" % i: (i % 2 == 0) for i in range(1, 11)}
    est = estimate_overlap(g, declared)
    assert est["c11"].source in ("community", "prior")
    assert 0.0 <= est["c11"].probability <= 1.0


def test_declared_answer_wins_over_community():
    est = estimate_overlap(_graph(), {"c1": True})
    assert est["c1"].source == "declared" and est["c1"].probability == 1.0


def test_prior_used_when_no_community_data():
    g = BorrowerGraph()
    g.add("a", "b", "guarantor")
    est = estimate_overlap(g, {}, market_prior=0.4)
    assert est["a"].source == "prior"
    assert est["a"].probability == pytest.approx(0.4)


def test_concentration_flags_large_community():
    g = _graph()
    exposure = {"c%d" % i: 1000.0 for i in range(12)}
    est = estimate_overlap(g, {})
    alerts = concentration(g, exposure, est, portfolio_total=20000.0)
    assert alerts and alerts[0].size >= 8
    assert alerts[0].severity in ("watch", "high", "critical")


def test_employer_group_is_star_not_clique():
    loans = [{"client_key": "c%d" % i, "employer_key": "E"} for i in range(50)]
    g = build_from_loans(loans)
    assert len(g.edges) == 49            # звезда, не 1225 рёбер клики


def test_graph_communities_are_deterministic():
    g = _graph()
    assert g.communities() == g.communities()


# --- (5) каузальный DAG ---------------------------------------------------
def _dag():
    d = CausalDAG()
    d.add("remittance", "income", 0.6, 0.05)
    d.add("income", "dpd30", -0.4, 0.04)
    d.add("rate", "dpd30", 0.3, 0.03)
    return d


def test_cycle_is_rejected():
    d = _dag()
    with pytest.raises(CycleError):
        d.add("dpd30", "remittance", 0.1)


def test_chain_effect_is_product_of_links():
    eff = do_effect(_dag(), "remittance", "dpd30", check_backdoor=False)
    assert eff.beta == pytest.approx(0.6 * -0.4, abs=1e-9)
    assert eff.lo < eff.beta < eff.hi


def test_no_path_means_no_effect():
    eff = do_effect(_dag(), "rate", "income", check_backdoor=False)
    assert eff.beta == 0.0 and eff.reliable is False


def test_conditioning_on_descendant_is_refused():
    d = _dag()
    ok, why = d.is_valid_adjustment("remittance", "dpd30", ["income"])
    assert ok is False and "потомк" in why


def test_wide_interval_blocks_point_claim():
    d = CausalDAG()
    d.add("x", "y", 0.1, 0.9)
    assert do_effect(d, "x", "y", check_backdoor=False).reliable is False


def test_error_accumulation_limits_horizon():
    d = CausalDAG()
    d.add("x", "m", 0.5, 0.10)
    d.add("m", "y", 0.5, 0.10)
    h = reliable_horizon(d, "x", "y")
    assert h["reliable_periods"] >= 0
    assert "note" in h


# --- (6) масштабы ---------------------------------------------------------
def test_scales_reconcile_by_precision():
    fs = [ScaleForecast("daily", 30, 0.10, 0.05, 30),
          ScaleForecast("monthly", 30, 0.11, 0.01, 12)]
    r = reconcile(fs)
    assert r.consistent
    assert abs(r.value - 0.11) < abs(r.value - 0.10)


def test_conflicting_scales_are_not_averaged_silently():
    fs = [ScaleForecast("daily", 30, 0.10, 0.01, 30),
          ScaleForecast("monthly", 30, 0.60, 0.01, 12)]
    r = reconcile(fs)
    assert r.consistent is False and r.conflicts
    assert r.hi - r.lo > 0.4


def test_mixed_horizons_refused():
    fs = [ScaleForecast("daily", 30, 0.1, 0.01, 10),
          ScaleForecast("monthly", 90, 0.1, 0.01, 10)]
    assert reconcile(fs).consistent is False


def test_resolution_penalty_punishes_extrapolation():
    near = ScaleForecast("monthly", 30, 1.0, 0.1, 10)
    far = ScaleForecast("daily", 365, 1.0, 0.1, 10)
    assert far.resolution_penalty() < near.resolution_penalty()


def test_aggregate_up_additive_vs_average():
    vals = [1.0] * 30
    s_add, _ = aggregate_up(vals, "daily", "monthly", additive=True)
    s_avg, _ = aggregate_up(vals, "daily", "monthly", additive=False)
    assert s_add == pytest.approx(30.0)
    assert s_avg == pytest.approx(1.0)


# --- (7) триггеры ---------------------------------------------------------
def _trigger():
    return Trigger("T1", "dpd30_rate", "alarm", 0.08)


def test_trigger_fires_once_not_repeatedly(tmp_path):
    st = TriggerStore(tmp_path)
    a = evaluate_triggers([_trigger()], {"dpd30_rate": 0.12}, store=st, now=1000.0)
    b = evaluate_triggers([_trigger()], {"dpd30_rate": 0.13}, store=st, now=2000.0)
    assert [e.state for e in a] == ["fired"]
    assert b == []


def test_missing_metric_does_not_fire(tmp_path):
    assert evaluate_triggers([_trigger()], {}, store=TriggerStore(tmp_path)) == []


def test_hysteresis_prevents_flapping(tmp_path):
    st = TriggerStore(tmp_path)
    evaluate_triggers([_trigger()], {"dpd30_rate": 0.12}, store=st, now=1000.0)
    mid = evaluate_triggers([_trigger()], {"dpd30_rate": 0.075}, store=st,
                            now=2000.0)
    assert mid == []                       # ещё не ниже порога выхода
    out = evaluate_triggers([_trigger()], {"dpd30_rate": 0.05}, store=st,
                            now=3000.0)
    assert [e.state for e in out] == ["cleared"]


def test_unresolved_trigger_escalates(tmp_path):
    st = TriggerStore(tmp_path)
    evaluate_triggers([_trigger()], {"dpd30_rate": 0.12}, store=st, now=0.0)
    later = evaluate_triggers([_trigger()], {"dpd30_rate": 0.12}, store=st,
                              now=80 * 3600.0)
    assert [e.state for e in later] == ["escalated"]


def test_below_direction_trigger():
    t = Trigger("L", "liquidity", "stop", 1.1, direction="below")
    assert t.fires(0.9) and not t.fires(1.5)


def test_default_set_covers_key_metrics():
    ids = {t.trigger_id for t in default_triggers()}
    assert {"T-DSTI", "T-DPD", "T-LIQ", "T-CONC"} <= ids


# --- (10) леджер ----------------------------------------------------------
def _evaluation():
    from iki.wargame import evaluate_move
    firms = [FirmSpec("us", "мы", True, 1.0, 0.85, _grid()),
             FirmSpec("r1", "конкурент", False, 1.0, 0.95, _grid())]
    belief = RivalBelief("r1", cost_lo=0.92, cost_hi=1.0,
                         evidence_ids=("o1",))
    return evaluate_move(Move("speed", 0.15), firms=firms, cfg=MarketConfig(),
                         reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                         belief=belief)


def test_move_is_written_to_ledger_and_settled(tmp_path):
    from iki.decision.store import DecisionStore
    from iki.strategic import record_move, settle_move, strategic_accuracy
    st = DecisionStore(tmp_path)
    pid = record_move(_evaluation(), geo="UZ", product_ref="microloan",
                      rival_id="r1", store=st)
    assert pid
    res = settle_move(pid, 0.01, geo="UZ", store=st)
    assert res["written"] is True
    acc = strategic_accuracy("UZ", store=st)
    assert acc["n_pairs"] == 1 and acc["mape"] is not None


def test_no_data_outcome_is_not_written(tmp_path):
    from iki.decision.store import DecisionStore
    from iki.strategic import record_move, settle_move, strategic_accuracy
    st = DecisionStore(tmp_path)
    pid = record_move(_evaluation(), geo="UZ", product_ref="microloan",
                      rival_id="r1", store=st)
    res = settle_move(pid, 0.0, geo="UZ", store=st, verdict="no_data")
    assert res["written"] is False
    assert strategic_accuracy("UZ", store=st)["n_pairs"] == 0


def test_record_is_idempotent(tmp_path):
    from iki.decision.store import DecisionStore
    from iki.strategic import record_move
    st = DecisionStore(tmp_path)
    ev = _evaluation()
    a = record_move(ev, geo="UZ", product_ref="microloan", rival_id="r1",
                    store=st, created_at=1000.0)
    b = record_move(ev, geo="UZ", product_ref="microloan", rival_id="r1",
                    store=st, created_at=1000.0)
    assert a == b and len(st.load_forecasts("UZ")) == 1


def test_strategic_records_are_tagged():
    assert DECISION_CLASS == "strategic:move"


# --- (8) API --------------------------------------------------------------
def test_api_returns_none_for_foreign_path():
    from iki.strategic.api import handle
    assert handle("GET", "/api/reports", None, None) is None


def test_api_status_lists_routes():
    from iki.strategic.api import handle
    body, code = handle("GET", "/api/strategic/status", None, {})
    assert code == 200 and body["routes"]


def test_api_flag_off_returns_404(monkeypatch):
    """Выключенный контур отвечает 404 и НАЗЫВАЕТ флаг — отдельным полем.

    ПРОВЕРКА ДЕРЖАЛАСЬ ЗА ФОРМУЛИРОВКУ И ТЕМ ЗАКРЕПЛЯЛА ДЕФЕКТ. Она требовала
    «IKI_WARGAME» ВНУТРИ строки `error`, то есть внутри текста, который читает
    клиент. На экране «За кем следим» из-за этого стояло «наблюдения выключен
    (IKI_GROUNDTRUTH)»: имя переменной среды, запрещённое правилом 5, плюс
    рассогласование по числу.

    Смысл проверки сохранён целиком: вызывающий по-прежнему обязан узнать,
    какой контур выключен. Он узнаёт это из поля `флаг` — машиночитаемо, и
    поддержке так удобнее. В строку для человека переключатель не попадает.
    """
    from iki.strategic.api import handle
    monkeypatch.delenv("IKI_WARGAME", raising=False)
    body, code = handle("POST", "/api/strategic/market", {"firms": []}, None)
    assert code == 404
    assert body["флаг"] == "IKI_WARGAME"
    assert "IKI_" not in body["error"], body["error"]


def test_api_market_runs_with_flag(monkeypatch):
    from iki.strategic.api import handle
    monkeypatch.setenv("IKI_WARGAME", "1")
    payload = {"firms": [{"firm_id": "us", "is_ours": True, "cost": 0.85},
                         {"firm_id": "r1", "cost": 0.95}]}
    body, code = handle("POST", "/api/strategic/market", payload, None)
    assert code == 200 and len(body["prices"]) == 2


def test_api_rejects_illegal_observation(monkeypatch):
    from iki.strategic.api import handle
    monkeypatch.setenv("IKI_GROUNDTRUTH", "1")
    payload = {"subject_id": "r1", "observations": [
        {"subject_id": "r1", "channel": "hiring", "method": "public_channel",
         "observed_at": 1.0, "value": 2.0}]}          # без source_url
    body, code = handle("POST", "/api/strategic/distress", payload, None)
    assert code == 400


def test_api_errors_do_not_escape(monkeypatch):
    from iki.strategic.api import handle
    monkeypatch.setenv("IKI_FFC", "1")
    body, code = handle("POST", "/api/strategic/regstress",
                        {"rule": {"kind": "mind_control", "value": 1}}, None)
    assert code == 400 and "error" in body


# --- (9) CLI --------------------------------------------------------------
def test_cli_registers_strategic_command():
    from iki.cli import build_parser
    args = build_parser().parse_args(["strategic", "status"])
    assert callable(args.func)


def test_cli_status_runs():
    from iki.cli import main
    assert main(["strategic", "status"]) == 0


def test_cli_market_refuses_without_flag(monkeypatch):
    from iki.cli import main
    monkeypatch.delenv("IKI_WARGAME", raising=False)
    assert main(["strategic", "market"]) == 2
