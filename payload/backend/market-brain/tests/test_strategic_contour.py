# -*- coding: utf-8 -*-
"""Единый контур: четыре слоя стыкуются и честно останавливаются."""
import time

import pytest

from iki.engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
from iki.groundtruth import Method, Observation
from iki.mandate import MandatePolicy, Verdict
from iki.strategic import ContourResult, run
from iki.wargame import LiquidityFilter, Move, RivalBelief, marker_matrix

SECRET = "board"
FUTURE = time.time() + 90 * 86400


def _grid(lo=0.8, hi=1.2, n=17):
    return tuple(lo + (hi - lo) * i / (n - 1) for i in range(n))


def _firms():
    # конкурент в сжатии = дорогое фондирование: его издержки выше наших
    return [FirmSpec("us", "мы", True, 1.0, 0.85, _grid()),
            FirmSpec("r1", "конкурент", False, 1.0, 0.95, _grid())]


def _falling_obs(channel, subject="r1"):
    vals = [10, 10, 11, 10, 9, 4, 3, 2, 2, 1]
    return [Observation(subject, channel, Method.PUBLIC_CHANNEL, float(i),
                        float(v), "https://example/%d" % i)
            for i, v in enumerate(vals)]


def _observations():
    out = []
    for ch in ("ad_frequency", "hiring", "branch_count"):
        out.extend(_falling_obs(ch))
    return out


def _belief():
    return RivalBelief("r1", cost_lo=0.92, cost_hi=1.00,
                       type_probs={"aggressive": 0.15, "accommodating": 0.25,
                                   "constrained": 0.60},
                       evidence_ids=("o1", "o2"))


def _policy(action=Verdict.REQUIRE_ACK):
    return MandatePolicy("P1", "expansion", {"dsti": 0.6}, action,
                         override_roles=("cro",), signed_by=("board",),
                         expires_at=FUTURE).sign(SECRET)


def _filter():
    f = LiquidityFilter.start(liquidity0=6.0, volume0=5.0, margin=0.10,
                              fixed_burn=1.0, debt_service=0.2)
    H, R = marker_matrix(["branch_count"])
    for _ in range(6):
        f.predict()
        f.update([-0.3], H, R)
    return f


def _run(**kw):
    base = dict(observations=_observations(), rival_id="r1", belief=_belief(),
                moves=[Move("speed", 0.15, segment="переводы"),
                       Move("geo", 0.10, segment="ферганская")],
                firms=_firms(), cfg=MarketConfig(), reg=RegulatorSpec(),
                our_idx=0, rival_idx=1, metrics={"dsti": 0.4},
                policies=[_policy()], mandate_secret=SECRET,
                forecast_id="F-1", liquidity=_filter(), now=1000.0)
    base.update(kw)
    return run(**base)


def test_contour_completes_and_binds_forecast():
    res = _run()
    assert res.completed, res.reason
    assert res.directive["forecast_id"] == "F-1"
    assert len(res.directive["because"]) >= 2
    assert res.directive["expected"][0] < res.directive["expected"][1]


def test_contour_stops_without_enough_channels():
    res = _run(observations=_falling_obs("ad_frequency"))
    assert res.stopped_at == "distress" and not res.completed


def test_contour_stops_on_weak_signal():
    flat = []
    for ch in ("ad_frequency", "hiring", "branch_count"):
        flat.extend([Observation("r1", ch, Method.PUBLIC_CHANNEL, float(i),
                                 float(5 + (i % 2)), "https://e/%d" % i)
                     for i in range(10)])
    res = _run(observations=flat)
    assert res.stopped_at == "moves" and not res.completed


def test_hard_block_stops_before_directive():
    res = _run(policies=[_policy(Verdict.HARD_BLOCK)], metrics={"dsti": 0.9})
    assert res.stopped_at == "mandate" and not res.completed
    assert "мандат" in res.reason


def test_price_move_at_dominance_is_filtered_out():
    """Ценовой ход при большой доле не доходит до директивы."""
    firms = [FirmSpec("us", "мы", True, 1.0, 0.85, _grid(), weight=9.0),
             FirmSpec("r1", "конкурент", False, 1.0, 0.85, _grid(), weight=1.0)]
    res = _run(firms=firms, moves=[Move("rate", -0.03)])
    assert not res.completed
    assert res.stopped_at == "moves"


def test_breakpoint_reaches_directive_reasons():
    res = _run()
    assert res.breakpoint.get("known") is True
    assert any("слома" in b for b in res.directive["because"])


def test_result_serializes():
    d = _run().to_dict()
    assert d["completed"] is True and "distress" in d and "mandate" in d
