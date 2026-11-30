"""Теоретический причинный DAG движка + do-оператор (Фаза 5).

Причинный граф не выводится из данных — он ЗАКОДИРОВАН в формуле полезности
движка (``vector._components``): корни (макро-факты + рычаги решения + рыночные
силы) → каналы (8 слагаемых V) → сток (доля «да»). Здесь этот граф объявлен
явно, а ``eval_world`` реализует do-оператор: точное переигрывание того же
движка при заданных значениях корней (интервенция).

``FORCED_ENDOGENOUS`` — рыночные корни, которые сами являются РЕЗУЛЬТАТОМ
равновесия (ответ конкурентов, настроение, доверие); их нельзя трактовать как
экзогенные причины в discovery, а в атрибуции они дают «частную производную при
фиксированном равновесии» (pinned).
"""

from __future__ import annotations

import math
from dataclasses import replace as _dc_replace
from typing import Any, Dict, List, Optional

from ..engine.calibration import (calibrate_product, _INFLATION_ANCHOR,
                                   _RATE_ANCHOR)
from ..engine.engine import yes_rates_many

# root_key → (channel, engine_param, propagation)
CAUSAL_EDGES: Dict[str, List[tuple]] = {
    "central_bank.inflation_rate": [("price", "kappa_p", "calibrate")],
    "central_bank.policy_rate": [("risk", "kappa_r", "calibrate"),
                                 ("base", "a0", "calibrate")],
    "price_change": [("price", "price_change", "lever")],
    "market.competitor_rate_rel": [("price", "substitutes", "reactive")],
    "media.sentiment": [("base", "a0_shift", "reactive")],
    "market.trust": [("base", "a0_shift", "reactive")],
}

#: корни, уже подключённые в теоретической модели (для missing/misspecified)
THEORY_EDGES = frozenset(CAUSAL_EDGES)

#: рыночные корни — результат равновесия; структурно не «экзогенная причина»
FORCED_ENDOGENOUS = frozenset({"market.competitor_rate_rel", "media.sentiment",
                               "market.trust"})

#: канонический порядок корней (общий для storage / A / B)
ROOT_KEYS = ["central_bank.inflation_rate", "central_bank.policy_rate",
             "price_change", "market.competitor_rate_rel", "media.sentiment",
             "market.trust"]

#: базовые (нейтральные) значения корней — do-baseline
_BASELINE = {
    "central_bank.inflation_rate": _INFLATION_ANCHOR,
    "central_bank.policy_rate": _RATE_ANCHOR,
    "price_change": 0.0,
    "market.competitor_rate_rel": 1.0,
    "media.sentiment": 0.0,
    "market.trust": 0.5,
}
#: сила эндогенных каналов при пиннинге (частная производная): доля рынка → substitutes
_XI = 0.5
_MU = 0.20     # вклад настроения в a0_shift
_NU = 0.15     # вклад доверия в a0_shift
_GAMMA = 1.2   # = MarketConfig.gamma (чувствительность логит-доли рынка к цене)


def channels_of(root: str) -> List[str]:
    return [e[0] for e in CAUSAL_EDGES.get(root, [])]


def reference_vector() -> Dict[str, float]:
    """Нейтральный do-baseline корней (макро-якоря + дефолты рынка)."""
    return dict(_BASELINE)


def is_endogenous(root: str) -> bool:
    return root in FORCED_ENDOGENOUS


def _overrides_from_market(rv: Dict[str, float], trust0: float) -> Dict[str, Any]:
    """Пиннингованные overrides сценария из рыночных корней (аддитивно).

    Доля рынка — ТА ЖЕ логит-доля, что в движке (market_game.market_share для
    двух равновесных фирм): дороже конкурент → выше наша доля → ниже substitutes
    (do-оператор = точное переигрывание движка, не суррогат 1/(1+comp)).
    """
    ov: Dict[str, Any] = {}
    comp = rv.get("market.competitor_rate_rel", 1.0)
    our_price = 1.0 + rv.get("price_change", 0.0)
    share0 = 1.0 / (1.0 + math.exp(-_GAMMA * (comp - our_price)))
    ov["substitutes"] = max(0.5, min(1.5, 1.0 + _XI * (1.0 - share0)))
    sentiment = rv.get("media.sentiment", 0.0)
    trust = rv.get("market.trust", trust0)
    ov["a0_shift"] = _MU * sentiment + _NU * (trust - trust0)
    return ov


def eval_world(agents_sub, base_scenario, base_product,
               root_values: Dict[str, float],
               income_ref_map: Optional[Dict[str, float]] = None,
               trust0: float = 0.5) -> float:
    """do-оператор: доля «да» при заданных значениях корней (интервенция).

    Макро-корни проходят через калибровку продукта (kappa_p/kappa_r/a0),
    рычаг ``price_change`` и рыночные каналы — через сценарий. Тот же
    детерминированный движок, переигранный при новом состоянии.
    """
    macro = {
        "central_bank.inflation_rate": root_values.get(
            "central_bank.inflation_rate", _INFLATION_ANCHOR),
        "central_bank.policy_rate": root_values.get(
            "central_bank.policy_rate", _RATE_ANCHOR),
    }
    product_star, _ = calibrate_product(base_product, macro)
    ov = _overrides_from_market(root_values, trust0)
    scen = _dc_replace(
        base_scenario,
        price_change=root_values.get("price_change",
                                     getattr(base_scenario, "price_change", 0.0)),
        substitutes=ov["substitutes"], a0_shift=ov["a0_shift"])
    return yes_rates_many(agents_sub, [scen], product_star, income_ref_map)[0]
