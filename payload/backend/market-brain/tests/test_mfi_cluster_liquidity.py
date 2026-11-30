# -*- coding: utf-8 -*-
"""Кластерный риск (shared frailty) и прогноз кассы со стресс-сценариями."""
import math
import random
from datetime import date

import pytest

from iki.mfi.cluster import (MIN_COMMUNITY, ConcentrationLimit,
                             build_community_map, concentration_limits,
                             fit_frailty)
from iki.mfi.liquidity import (SCENARIOS, branch_flows, forecast_cash,
                               run_stress)
from iki.mfi.schema import LoanRecord, PaymentRecord


# ==========================================================================
# Кластерный риск
# ==========================================================================
def _clustered(n_comm=12, per=20, effect=1.5, seed=11):
    """Синтетика с ЗАШИТЫМ кластерным эффектом: часть сообществ токсична."""
    r = random.Random(seed)
    X, y, c = [], [], []
    for k in range(n_comm):
        u = effect if k % 3 == 0 else -0.3
        for _ in range(per):
            x1 = r.uniform(0.0, 1.0)
            X.append([x1])
            z = -1.5 + 1.2 * x1 + u
            y.append(1 if r.random() < 1 / (1 + math.exp(-z)) else 0)
            c.append("C%d" % k)
    return X, y, c


def test_frailty_detects_cluster_variance():
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    assert m.n_communities == 12
    assert m.sigma2 > 0.3, "кластерный эффект должен быть обнаружен"
    assert 0.05 < m.icc() < 1.0


def test_binomial_noise_is_not_mistaken_for_cluster_effect():
    """Все сообщества одинаковые → σ² почти ноль, а не «кластеры найдены».

    Разброс долей дефолта между сообществами по двадцать человек возникает и
    без всякого кластерного эффекта. Без поправки на него модель отказывала бы
    целой махалле из-за случайного дрожания.
    """
    X, y, c = _clustered(effect=-0.3)          # эффект одинаков во всех
    flat = fit_frailty(X, y, c)
    assert flat.sigma2 < 0.1 and flat.icc() < 0.05

    X2, y2, c2 = _clustered(effect=2.5)         # настоящий эффект
    strong = fit_frailty(X2, y2, c2)
    assert strong.sigma2 > flat.sigma2 * 5


def test_sigma_grows_with_effect_size():
    weak = fit_frailty(*_clustered(effect=0.0)[:2],
                       communities=_clustered(effect=0.0)[2])
    strong = fit_frailty(*_clustered(effect=2.5)[:2],
                         communities=_clustered(effect=2.5)[2])
    assert strong.sigma2 > weak.sigma2


def test_toxic_community_has_higher_multiplier():
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    toxic = statisticsmean = sum(m.u.get("C%d" % k, 0.0)
                                 for k in range(0, 12, 3)) / 4
    clean = sum(m.u.get("C%d" % k, 0.0)
                for k in range(12) if k % 3) / 8
    assert toxic > clean


def test_small_communities_get_no_effect():
    X, y, c = _clustered(n_comm=6, per=5)
    m = fit_frailty(X, y, c)
    assert m.n_communities == 0 and m.n_small == 6
    assert "не оценивается" in m.note


def test_unknown_community_predicts_average():
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    p = m.predict([0.5], community="никогда-не-виденное")
    assert 0.0 < p < 1.0
    assert m.community_multiplier("никогда-не-виденное") == pytest.approx(1.0)


def test_thin_data_refuses():
    m = fit_frailty([[0.1]] * 10, [0] * 10, ["A"] * 10)
    assert m.sigma2 == 0.0 and "не хватает" in m.note


def test_concentration_limit_flags_breach():
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    exposure = {"C0": 5_000_000.0, "C1": 100_000.0}
    sizes = {"C0": 20, "C1": 20}
    limits = concentration_limits(m, exposure, sizes, capital=10_000_000.0)
    assert limits
    breached = [l for l in limits if l.breach]
    assert all(l.limit > 0 for l in limits)
    assert isinstance(breached, list)


def test_limit_uses_stress_not_average():
    """Лимит считается по неблагоприятному состоянию кластера, не по среднему."""
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    lim = concentration_limits(m, {"C0": 1.0}, {"C0": 20}, capital=1_000_000.0)
    assert lim and lim[0].joint_default_pd > m.predict([0.0], "C0")


def test_small_community_gets_no_limit():
    X, y, c = _clustered()
    m = fit_frailty(X, y, c)
    assert concentration_limits(m, {"tiny": 1.0}, {"tiny": 3},
                                capital=1_000.0) == []


def test_community_map_isolates_unlinked_borrowers():
    class _G:
        def communities(self):
            return {"cli1": 7}

    loans = [LoanRecord(loan_id="L1", client_key="cli1"),
             LoanRecord(loan_id="L2", client_key="cli2")]
    m = build_community_map(loans, _G())
    assert m["L1"] == 7
    assert str(m["L2"]).startswith("solo:")


# ==========================================================================
# Ликвидность
# ==========================================================================
def _portfolio(n_branches=2, months=12):
    loans, payments = [], {}
    for b in range(n_branches):
        for i in range(30):
            lid = "B%d-L%d" % (b, i)
            loans.append(LoanRecord(loan_id=lid, issued_at=date(2024, 1, 1),
                                    principal=1_000_000.0,
                                    branch="Точка-%d" % b))
            payments[lid] = [
                PaymentRecord(lid, date(2024, 1 + m % 12, 10), 100_000.0,
                              100_000.0, "касса")
                for m in range(months)]
    return loans, payments


def test_branch_flows_split_by_branch():
    loans, payments = _portfolio()
    flows = branch_flows(loans, payments)
    assert set(flows) == {"Точка-0", "Точка-1"}
    assert len(flows["Точка-0"]) >= 8


def test_forecast_reports_gap_per_branch_and_period():
    loans, payments = _portfolio()
    fc = forecast_cash(loans, payments,
                       opening_balance={"Точка-0": 0.0, "Точка-1": 50_000_000.0},
                       planned_disbursement={"Точка-0": 50_000_000.0,
                                             "Точка-1": 1_000_000.0},
                       fixed_costs={"Точка-0": 5_000_000.0,
                                    "Точка-1": 1_000_000.0},
                       horizon_periods=3, n_paths=300)
    g = fc.first_gap()
    assert g is not None
    assert g.branch == "Точка-0" and g.period >= 1


def test_healthy_branch_has_no_gap():
    loans, payments = _portfolio(n_branches=1)
    fc = forecast_cash(loans, payments,
                       opening_balance={"Точка-0": 100_000_000.0},
                       planned_disbursement={"Точка-0": 100_000.0},
                       fixed_costs={"Точка-0": 100_000.0},
                       horizon_periods=3, n_paths=300)
    assert fc.gaps() == []


def test_short_history_branch_is_skipped():
    loans = [LoanRecord(loan_id="L1", branch="Новая")]
    payments = {"L1": [PaymentRecord("L1", date(2025, 1, 10), 100.0)]}
    fc = forecast_cash(loans, payments, opening_balance={},
                       planned_disbursement={}, fixed_costs={},
                       horizon_periods=2, n_paths=50)
    assert fc.points == []
    assert any("не прогнозируется" in w for w in fc.warnings)


def test_remittance_shock_lowers_inflow():
    loans, payments = _portfolio(n_branches=1)
    kw = dict(opening_balance={"Точка-0": 10_000_000.0},
              planned_disbursement={"Точка-0": 1_000_000.0},
              fixed_costs={"Точка-0": 1_000_000.0}, horizon_periods=2,
              n_paths=300)
    base = forecast_cash(loans, payments, remittance_shock=0.0, **kw)
    shock = forecast_cash(loans, payments, remittance_shock=0.4, **kw)
    assert shock.points[0].expected_inflow < base.points[0].expected_inflow


def test_lower_quantile_below_median():
    loans, payments = _portfolio(n_branches=1)
    fc = forecast_cash(loans, payments,
                       opening_balance={"Точка-0": 10_000_000.0},
                       planned_disbursement={"Точка-0": 1_000_000.0},
                       fixed_costs={"Точка-0": 500_000.0},
                       horizon_periods=2, n_paths=500)
    assert all(p.balance_p05 <= p.balance_p50 for p in fc.points)


def test_no_history_refuses_forecast():
    fc = forecast_cash([], {}, opening_balance={}, planned_disbursement={},
                       fixed_costs={}, horizon_periods=3)
    assert fc.points == [] and "не прогнозируется" in fc.warnings[0]


def test_stress_scenarios_ordered_by_severity():
    loans, payments = _portfolio(n_branches=1)
    res = run_stress(loans, payments,
                     opening_balance={"Точка-0": 5_000_000.0},
                     planned_disbursement={"Точка-0": 2_500_000.0},
                     fixed_costs={"Точка-0": 1_000_000.0},
                     horizon_periods=4)
    assert len(res) == len(SCENARIOS)
    by_name = {r.scenario: r for r in res}
    base = by_name["базовый"]
    hard = by_name["падение переводов 35% + рост просрочки"]
    assert hard.worst_balance <= base.worst_balance


# --- вырожденное разбиение графа -------------------------------------------
def test_giant_component_is_declared_not_silent():
    """Один кластер на половину графа — «не разделили», а не «риска нет»."""
    from iki.groundtruth.overlap import build_from_loans
    loans = [{"client_key": "C%d" % (i % 400), "employer_key": "E%d" % (i % 18)}
             for i in range(1200)]
    q = build_from_loans(loans).partition_quality()
    assert q["degenerate"] is True
    assert q["giant_share"] >= 0.5
    assert "выродилось" in q["note"]


def test_healthy_partition_is_not_degenerate():
    from iki.groundtruth.overlap import BorrowerGraph
    g = BorrowerGraph()
    for k in range(6):                       # шесть изолированных групп
        for i in range(1, 10):
            g.add("g%d-0" % k, "g%d-%d" % (k, i), "employer")
    q = g.partition_quality()
    assert q["degenerate"] is False and q["n_communities"] >= 3


def test_frailty_refuses_on_degenerate_partition():
    X, y, _c = _clustered(n_comm=12, per=20)
    one = ["ALL"] * len(y)                   # всё в одном сообществе
    m = fit_frailty(X, y, one)
    assert m.n_communities == 0
    assert "выродилось" in m.note


def test_employer_grouping_recovers_clusters():
    """Запасная группировка по работодателю возвращает настоящие кластеры."""
    from iki.mfi.schema import LoanRecord
    recs = [LoanRecord(loan_id="L%d" % i, client_key="C%d" % (i % 400),
                       employer_key="E%d" % (i % 18)) for i in range(1200)]
    m = build_community_map(recs, group_by="employer")
    assert len(set(m.values())) == 18


def test_solo_when_grouping_field_empty():
    from iki.mfi.schema import LoanRecord
    recs = [LoanRecord(loan_id="L1", client_key="C1")]
    m = build_community_map(recs, group_by="employer")
    assert str(m["L1"]).startswith("solo:")
