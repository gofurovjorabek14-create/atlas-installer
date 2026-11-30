# -*- coding: utf-8 -*-
"""Сквозной разбор портфеля: контур честно останавливается там, где не может."""
import random
from datetime import date, timedelta

import pytest

from iki.decision.store import DecisionStore
from iki.groundtruth.overlap import build_from_loans
from iki.mfi.pipeline import MIN_FOR_SCORING, analyse_portfolio

SALT = "очень-длинная-соль-для-теста"


def _rows(n=900, seed=5, with_payments=True, months=10):
    """Выгрузки в «сыром» виде — как их отдаёт учётная система."""
    r = random.Random(seed)
    loans, payments = [], []
    start = date(2024, 1, 1)
    for i in range(n):
        issued = start + timedelta(days=i // 3)
        dsti = r.uniform(0.15, 0.85)
        income = r.randint(1_500_000, 9_000_000)
        p_bad = 0.05 + 0.45 * dsti
        bad = r.random() < p_bad
        loans.append({
            "contract_no": "L%d" % i,
            "client_id": "PIN%d" % (i % 300),
            "issue_date": issued.strftime("%d.%m.%Y"),
            "amount": str(1_000_000 + 1000 * i),
            "term": "12", "rate": "0.32",
            "product": r.choice(["экспресс", "залоговый"]),
            "region": r.choice(["Ташкент / Юнусабад", "Фергана / Кува",
                                "Бухара / Ромитан"]),
            "доход": str(income),
            "dti": "%.3f" % dsti,
            "работодатель": "E%d" % (i % 25),
            # 120 дней: договор считается проблемным с 90-го — единый порог
            # платформы (iki/просрочка.ПЛОХОЙ_ОТ_ДНЕЙ). Здесь стоял свой,
            # в 30 дней, и «плохой» на этом экране значил не то, что на
            # соседних.
            "dpd": "120" if bad else "0",
            "филиал": "Точка-%d" % (i % 2),
        })
        if with_payments:
            for m in range(months):
                payments.append({
                    "contract_no": "L%d" % i,
                    "pay_datetime": "%s 10:30:00" % (
                        (issued + timedelta(days=30 * (m + 1))).isoformat()),
                    "pay_amount": "100000", "plan_amount": "100000",
                    "pay_channel": r.choice(["касса", "приложение"]),
                    "due_date": (issued + timedelta(days=30 * (m + 1))
                                 ).strftime("%d.%m.%Y"),
                })
    return loans, payments


def test_full_pipeline_completes():
    loans, payments = _rows()
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert rep.ok, rep.reason
    assert rep.stopped_at == "done"
    assert rep.join["n_loans"] == 900
    assert rep.scoring["trained"] is True


def test_stops_at_join_when_journals_mismatch():
    loans, _p = _rows(300)
    other = [{"contract_no": "X%d" % i, "pay_date": "01.02.2025",
              "pay_amount": "1"} for i in range(100)]
    rep = analyse_portfolio(loans, other, salt=SALT)
    assert rep.ok is False and rep.stopped_at == "join"


def test_stops_at_scoring_when_too_few_outcomes():
    loans, payments = _rows(120)
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert rep.ok is False and rep.stopped_at == "scoring"
    assert str(MIN_FOR_SCORING) in rep.reason


def test_coverage_reported_even_when_low():
    loans, payments = _rows(600, months=2)
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert "readable_share" in rep.coverage
    assert rep.coverage["readable_share"] <= 1.0


def test_scoring_reports_holdout_quality():
    loans, payments = _rows()
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert rep.scoring["n_holdout"] > 0
    g = rep.scoring["gini_holdout"]
    assert g is None or -1.0 <= g <= 1.0


def test_cluster_absent_is_stated_not_zeroed():
    loans, payments = _rows()
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert "не считался" in rep.cluster.get("note", "")


def test_cluster_computed_with_graph():
    loans, payments = _rows()
    rep0 = analyse_portfolio(loans, payments, salt=SALT)
    from iki.mfi import join_journals
    jr = join_journals(loans, payments, salt=SALT)
    graph = build_from_loans([{"client_key": l.client_key,
                               "employer_key": l.employer_key,
                               "guarantors": l.guarantors}
                              for l in jr.loans.values()])
    rep = analyse_portfolio(loans, payments, salt=SALT, graph=graph)
    assert "sigma2" in rep.cluster
    assert rep.cluster["n_communities"] >= 0


def test_limits_computed_when_capital_given():
    loans, payments = _rows()
    from iki.mfi import join_journals
    jr = join_journals(loans, payments, salt=SALT)
    graph = build_from_loans([{"client_key": l.client_key,
                               "employer_key": l.employer_key}
                              for l in jr.loans.values()])
    rep = analyse_portfolio(loans, payments, salt=SALT, graph=graph,
                            capital=500_000_000.0)
    assert "limits" in rep.cluster or rep.cluster.get("n_communities") == 0


def test_liquidity_absent_is_stated():
    loans, payments = _rows()
    rep = analyse_portfolio(loans, payments, salt=SALT)
    assert "не прогнозировалась" in rep.liquidity.get("note", "")


def test_liquidity_and_stress_computed():
    loans, payments = _rows()
    rep = analyse_portfolio(
        loans, payments, salt=SALT,
        opening_balance={"Точка-0": 50_000_000.0, "Точка-1": 50_000_000.0},
        planned_disbursement={"Точка-0": 10_000_000.0, "Точка-1": 10_000_000.0},
        fixed_costs={"Точка-0": 2_000_000.0, "Точка-1": 2_000_000.0})
    assert rep.liquidity.get("n_points", 0) > 0
    assert len(rep.stress) == 4


def test_calibration_runs_when_prior_given():
    loans, payments = _rows()
    rep = analyse_portfolio(loans, payments, salt=SALT,
                            prior={"a0": -0.5, "theta_afford": 0.5,
                                   "observed_default_rate": 0.5})
    assert "accepted" in rep.calibration


def test_forecast_written_to_ledger(tmp_path):
    loans, payments = _rows()
    store = DecisionStore(tmp_path)
    rep = analyse_portfolio(loans, payments, salt=SALT, write_forecast=True,
                            store=store)
    assert rep.forecast_id
    recs = store.load_forecasts("UZ")
    assert len(recs) == 1
    assert recs[0].decision_class == "mfi:portfolio_default_rate"
    assert recs[0].interval_high > recs[0].interval_low


def test_no_forecast_without_flag(tmp_path):
    loans, payments = _rows()
    store = DecisionStore(tmp_path)
    analyse_portfolio(loans, payments, salt=SALT, store=store)
    assert store.load_forecasts("UZ") == []


def test_unknown_outcomes_excluded_from_training():
    loans, payments = _rows(600)
    for r in loans[:200]:
        r["dpd"] = ""
    rep = analyse_portfolio(loans, payments, salt=SALT)
    if rep.ok:
        assert rep.scoring["n_train"] <= 400


def test_report_serializes():
    loans, payments = _rows()
    d = analyse_portfolio(loans, payments, salt=SALT).to_dict()
    assert set(d) >= {"ok", "join", "coverage", "vintages", "scoring",
                      "cluster", "liquidity", "warnings"}
