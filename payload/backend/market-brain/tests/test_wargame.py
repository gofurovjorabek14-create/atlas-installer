# -*- coding: utf-8 -*-
"""Варргейминг: игра, точка слома, предохранители."""
import math

import pytest

from iki.engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
from iki.wargame import (LiquidityFilter, Move, RivalBelief, WargameStore,
                         break_probability, evaluate_move, fictitious_play,
                         gate_move, marker_matrix, rank_moves, update_type)


def _grid(lo=0.8, hi=1.2, n=17):
    return tuple(lo + (hi - lo) * i / (n - 1) for i in range(n))


def _firms():
    return [FirmSpec("us", "мы", True, 1.0, 0.85, _grid()),
            FirmSpec("r1", "конкурент", False, 1.0, 0.85, _grid())]


# --- игра -----------------------------------------------------------------
def test_fictitious_play_converges_on_symmetric_duopoly():
    res = fictitious_play(_firms(), MarketConfig(), RegulatorSpec())
    assert res.converged
    assert res.iters < 80
    assert abs(sum(res.shares) - 1.0) < 1e-9


def test_nonconvergence_is_surfaced_not_hidden():
    """Несходимость обязана доехать наружу флагом, а не превратиться в цену."""
    res = fictitious_play(_firms(), MarketConfig(), RegulatorSpec(), iters=1)
    assert res.converged is False
    assert res.iters == 1


def test_our_price_is_never_optimized():
    firms = _firms()
    res = fictitious_play(firms, MarketConfig(), RegulatorSpec())
    assert res.prices[0] == pytest.approx(firms[0].price0)


# --- фильтр ликвидности ---------------------------------------------------
def _filter(**kw):
    d = dict(liquidity0=10.0, volume0=5.0, margin=0.3, fixed_burn=1.0,
             debt_service=0.5)
    d.update(kw)
    return LiquidityFilter.start(**d)


def test_missing_marker_widens_variance_and_keeps_mean():
    """Главный инвариант: пропуск наблюдения расширяет дисперсию, не двигает среднее."""
    f = _filter()
    f.predict()
    mean_before, var_before = f.liquidity, f.liquidity_var
    H, R = marker_matrix(["ad_frequency", "hiring"])
    used = f.update([None, None], H, R)
    assert used == 0
    assert f.liquidity == pytest.approx(mean_before)
    f.predict()
    assert f.liquidity_var > var_before


def test_observation_reduces_variance():
    f = _filter()
    f.predict()
    var_before = f.liquidity_var
    H, R = marker_matrix(["branch_count"])
    assert f.update([-1.0], H, R) == 1
    assert f.liquidity_var < var_before


def test_kalman_tracks_planted_decline():
    f = _filter(margin=0.05, fixed_burn=2.0, debt_service=0.5)
    H, R = marker_matrix(["branch_count"])
    first = None
    for step in range(8):
        f.predict()
        f.update([-0.5 * step], H, R)
        if first is None:
            first = f.liquidity
    assert f.liquidity < first


def test_break_probability_refuses_on_thin_evidence():
    f = _filter()
    f.predict()
    est = break_probability(f)
    assert est.known is False and est.by_horizon == {}


def test_break_probability_monotone_in_horizon():
    f = _filter(liquidity0=6.0, margin=0.10, fixed_burn=1.0, debt_service=0.2)
    H, R = marker_matrix(["branch_count"])
    for _ in range(6):
        f.predict()
        f.update([-0.3], H, R)
    est = break_probability(f, (90, 180, 365), n_paths=1500)
    assert est.known
    vals = [est.by_horizon[h] for h in (90, 180, 365)]
    assert vals == sorted(vals)
    assert vals[-1] > vals[0]


def test_healthy_rival_has_low_break_probability():
    f = _filter(liquidity0=100.0, margin=0.5, fixed_burn=0.5, debt_service=0.1)
    H, R = marker_matrix(["branch_count"])
    for _ in range(6):
        f.predict()
        f.update([0.2], H, R)
    assert break_probability(f, (365,), n_paths=1500).by_horizon[365] < 0.05


# --- байесовский тип ------------------------------------------------------
def test_silence_shifts_posterior_to_constrained():
    b = RivalBelief.unknown("r1")
    expected = {"aggressive": 0.9, "accommodating": 0.4, "constrained": 0.02}
    for i in range(4):
        b = update_type(b, 0.0, expected, evidence_id="obs%d" % i)
    assert b.dominant_type() == "constrained"
    assert b.type_entropy() < math.log(3)


def test_unknown_belief_has_max_entropy():
    assert RivalBelief.unknown("r1").type_entropy() == pytest.approx(
        math.log(3), abs=1e-6)


# --- предохранители -------------------------------------------------------
def test_below_cost_price_move_blocked():
    ok, why = gate_move(Move("rate", -0.2), our_price=0.7, our_cost=0.85,
                        our_share=0.1)
    assert not ok and "себестоимости" in why


def test_dominance_threshold_blocks_price_moves_only():
    blocked, _ = gate_move(Move("rate", -0.02), our_price=1.0, our_cost=0.85,
                           our_share=0.4)
    allowed, _ = gate_move(Move("speed", 0.02), our_price=1.0, our_cost=0.85,
                           our_share=0.4)
    assert blocked is False and allowed is True


def test_irreversible_move_blind_is_blocked():
    ok, why = gate_move(Move("geo", 0.1, cost_to_us=5.0,
                             reversible_within_days=400),
                        our_price=1.0, our_cost=0.85, our_share=0.1,
                        belief=RivalBelief.unknown("r1"))
    assert not ok and "не прочитан" in why


# --- сводная оценка -------------------------------------------------------
def _belief():
    return RivalBelief("r1", cost_lo=0.80, cost_hi=0.90,
                       type_probs={"aggressive": 0.6, "accommodating": 0.3,
                                   "constrained": 0.1},
                       evidence_ids=("o1",))


def test_evaluation_returns_interval_not_point():
    ev = evaluate_move(Move("rate", -0.03), firms=_firms(), cfg=MarketConfig(),
                       reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                       belief=_belief())
    assert ev.our_dprofit_lo <= ev.our_dprofit_hi
    assert 0.0 <= ev.war_probability <= 1.0


def test_nonprice_move_has_zero_war_probability():
    ev = evaluate_move(Move("speed", 0.1), firms=_firms(), cfg=MarketConfig(),
                       reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                       belief=_belief())
    assert ev.war_probability == 0.0


def test_blocked_move_is_still_evaluated():
    """Заблокированный ход считается: руководителю нужна цена запрета."""
    ev = evaluate_move(Move("rate", -0.5), firms=_firms(), cfg=MarketConfig(),
                       reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                       belief=_belief())
    assert ev.allowed is False and ev.blocked_reason
    assert ev.rival_response_price > 0


def test_rank_puts_allowed_first():
    moves = [Move("rate", -0.5), Move("speed", 0.1), Move("rate", -0.01)]
    ranked = rank_moves(moves, firms=_firms(), cfg=MarketConfig(),
                        reg=RegulatorSpec(), our_idx=0, rival_idx=1,
                        belief=_belief())
    assert ranked[0].allowed
    flags = [e.allowed for e in ranked]
    assert flags == sorted(flags, reverse=True)


# --- хранилище ------------------------------------------------------------
def test_store_roundtrip_and_unknown_default(tmp_path):
    s = WargameStore(root=tmp_path)
    assert s.current("r1").is_unknown()
    s.append_belief(_belief())
    assert s.current("r1").cost_lo == pytest.approx(0.80)
    assert s.rivals() == ["r1"]
