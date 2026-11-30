# -*- coding: utf-8 -*-
"""Разбор портфеля → директивы: пороги, приоритет, отказы."""
import time

import pytest

from iki.mandate import MandatePolicy, Verdict
from iki.mfi.decisions import OWNERS, THRESHOLDS, WINDOWS, DecisionSet, find, issue
from iki.mfi.pipeline import PortfolioReport

SECRET = "board-secret"
NOW = 1_760_000_000.0
FUTURE = NOW + 90 * 86400


def _clean() -> PortfolioReport:
    """Здоровый портфель: решать нечего."""
    r = PortfolioReport(ok=True, stopped_at="done", reason="ok")
    r.join = {"n_loans": 900, "n_payments": 7000, "match_rate": 0.98}
    r.coverage = {"readable_share": 0.85, "per_feature": {}}
    r.vintages = {"cohorts": ["2024-01"],
                  "points": [{"cohort": "2024-01", "age_months": 3,
                              "n_loans": 400, "n_bad": 30, "bad_rate": 0.075,
                              "exposure": 4.0e8}]}
    r.scoring = {"gini_holdout": 0.45, "ece_holdout": 0.02, "n_train": 600,
                 "features": ["dsti"], "iv": {"dsti": 0.3}}
    r.cluster = {"icc": 0.03, "sigma2": 0.1, "converged": True, "limits": []}
    r.liquidity = {"n_points": 6, "n_gaps": 0, "first_gap": None}
    r.stress = [{"scenario": "базовый", "first_gap_period": None,
                 "first_gap_branch": None, "n_gaps": 0,
                 "worst_balance": 5.0e7, "survives": True}]
    r.forecast_id = "fc-1"
    return r


def _troubled() -> PortfolioReport:
    r = _clean()
    r.coverage = {"readable_share": 0.30, "per_feature": {}}
    r.scoring = {**r.scoring, "gini_holdout": 0.18, "ece_holdout": 0.09}
    r.cluster = {"icc": 0.22, "sigma2": 0.9, "converged": True,
                 "limits": [{"community": "C7", "size": 40,
                             "current_exposure": 5.0e8, "limit": 2.0e8,
                             "breach": True, "joint_default_pd": 0.4}]}
    r.liquidity = {"n_points": 6, "n_gaps": 1,
                   "first_gap": {"branch": "Фергана", "period": 2,
                                 "balance_p05": -1.2e7}}
    r.stress = r.stress + [{"scenario": "падение переводов 35%",
                            "first_gap_period": 2, "first_gap_branch": "Фергана",
                            "n_gaps": 3, "worst_balance": -2.0e7,
                            "survives": False}]
    r.vintages = {"cohorts": ["2024-01", "2024-06"],
                  "points": [{"cohort": "2024-01", "age_months": 3,
                              "n_loans": 400, "n_bad": 30, "bad_rate": 0.075,
                              "exposure": 4.0e8},
                             {"cohort": "2024-06", "age_months": 3,
                              "n_loans": 400, "n_bad": 60, "bad_rate": 0.15,
                              "exposure": 4.0e8}]}
    return r


def _policy(action=Verdict.ADVISORY, threshold=None):
    return MandatePolicy("P1", "credit_limit",
                         threshold or {"gini_holdout": 99.0}, action,
                         override_roles=("cro",), signed_by=("board",),
                         expires_at=FUTURE).sign(SECRET)


# --- отбор находок ---------------------------------------------------------
def test_healthy_portfolio_yields_nothing():
    """Разбор, который каждый раз чего-то требует, перестают читать."""
    assert find(_clean()) == []


def test_troubled_portfolio_yields_findings():
    fs = find(_troubled())
    kinds = {f.kind for f in fs}
    assert {"liquidity", "concentration", "scoring", "data"} <= kinds


def test_stopped_report_yields_nothing():
    r = PortfolioReport(ok=False, stopped_at="join", reason="журналы не сошлись")
    assert find(r) == []


def test_liquidity_gap_is_stop_severity():
    fs = find(_troubled())
    liq = [f for f in fs if f.kind == "liquidity"]
    assert any(f.severity == "stop" for f in liq)


def test_vintage_worsening_detected():
    fs = find(_troubled())
    assert any(f.kind == "vintage" for f in fs)


def test_thresholds_are_configurable():
    fs = find(_clean(), thresholds={"gini_low": 0.9})
    assert any(f.kind == "scoring" for f in fs)


def test_every_finding_has_cost_of_inaction():
    for f in find(_troubled()):
        assert f.cost_hi > 0.0, f.headline
        assert f.expected[0] != f.expected[1] or f.cost_hi > f.cost_lo


def test_unconverged_cluster_gives_no_icc_finding():
    r = _troubled()
    r.cluster = {**r.cluster, "converged": False, "limits": []}
    assert not any(f.metric == "cluster_icc" for f in find(r))


# --- выпуск директив -------------------------------------------------------
def test_directives_issued_for_troubled():
    ds = issue(_troubled(), now=NOW)
    assert ds.directives
    assert all(d["forecast_id"] == "fc-1" for d in ds.directives)


def test_no_forecast_means_no_directives():
    """Директива без записанного прогноза — мнение, а не директива."""
    r = _troubled()
    r.forecast_id = ""
    ds = issue(r, now=NOW)
    assert ds.directives == []
    assert "нечем будет проверить" in ds.note


def test_clean_portfolio_says_so():
    ds = issue(_clean(), now=NOW)
    assert ds.directives == []
    assert "нормальный исход" in ds.note


def test_severity_ordering():
    ds = issue(_troubled(), now=NOW)
    order = [d["severity"] for d in ds.directives]
    rank = {"stop": 0, "act": 1, "watch": 2}
    assert order == sorted(order, key=lambda s: rank[s])


def test_windows_and_owners_by_kind():
    ds = issue(_troubled(), now=NOW)
    for d in ds.directives:
        kind = d["directive_id"].split("-")[1]
        assert d["window_days"] == WINDOWS[kind]
        assert d["owner_role"] == OWNERS[kind]


def test_hard_block_moves_finding_to_blocked():
    pol = _policy(Verdict.HARD_BLOCK, {"cluster_icc": 0.1})
    ds = issue(_troubled(), policies=[pol], mandate_secret=SECRET, now=NOW)
    assert ds.blocked and not ds.directives
    assert "мандат запрещает" in ds.blocked[0]["reason"]


def test_advisory_policy_does_not_block():
    pol = _policy(Verdict.ADVISORY, {"cluster_icc": 0.1})
    ds = issue(_troubled(), policies=[pol], mandate_secret=SECRET, now=NOW)
    assert ds.directives


def test_unsigned_policy_is_ignored_not_enforced():
    unsigned = MandatePolicy("P2", "credit_limit", {"cluster_icc": 0.1},
                             Verdict.HARD_BLOCK, signed_by=("board",),
                             expires_at=FUTURE)
    ds = issue(_troubled(), policies=[unsigned], mandate_secret=SECRET, now=NOW)
    assert ds.directives, "неподписанная политика не должна блокировать"


def test_directives_have_two_reasons_each():
    ds = issue(_troubled(), now=NOW)
    for d in ds.directives:
        assert len(d["because"]) >= 2


def test_expected_is_interval_not_point():
    ds = issue(_troubled(), now=NOW)
    for d in ds.directives:
        assert d["expected"][0] < d["expected"][1]


def test_decision_set_serializes():
    d = issue(_troubled(), now=NOW).to_dict()
    assert {"n_directives", "directives", "blocked", "findings"} <= set(d)
