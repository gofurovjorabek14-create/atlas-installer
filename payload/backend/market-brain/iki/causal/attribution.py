"""Атрибуция по путям (Часть A, Фаза 5) — ТОЧНАЯ арифметика по графу движка.

Движок — чистая детерминированная функция, поэтому do(root=v) — это точное
переигрывание того же кода. Эффект решения на долю «да» раскладывается между
рут-факторами ТОЧНЫМИ значениями Шепли (единственный аддитивный дележ,
поглощающий взаимодействия), а по каналам — структурной медиацией (разложение
V на слагаемые), НЕ вторым дележом.

Две честности: efficiency (Σφ = Δ, арифметика дележа) и delta_stability
(SE(Δ) по подвыборкам — насколько сам эффект устойчив). Порог «неотличимо от
нуля» меряется от SE(Δ), не от шума подвыборки. Эндогенные рыночные руты дают
частную производную при фиксированном равновесии (pinned) — помечаются.

Всё детерминировано (точное Шепли перебором, одна подвыборка на все коалиции).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from ..engine.vector import build_arrays, _components
from . import graph

_ATTR_CAP = 4000          # подвыборка для 2^k переигрываний (дёшево, детерминир.)
_POP_FOLDS = 4            # фолды для SE(Δ)
_MAX_PLAYERS = 8          # жёсткий предел игроков Шепли (2^8=256 миров)


@dataclass
class AttributionResult:
    total_effect: float                       # Δ = y(factual) − y(baseline)
    baseline_yes: float
    factual_yes: float
    metric_key: str = "adoption_yes_rate"     # какая величина атрибутирована
    phi: Dict[str, float] = field(default_factory=dict)         # вклад рута
    phi_kind: Dict[str, str] = field(default_factory=dict)      # exogenous|pinned
    indistinguishable: List[str] = field(default_factory=list)
    channel_route: Dict[str, float] = field(default_factory=dict)
    counterfactuals: Dict[str, Any] = field(default_factory=dict)
    se_y: float = 0.0                          # шум подвыборки sqrt(p(1-p)/m)
    se_delta: float = 0.0                      # нестабильность эффекта
    efficiency_gap: float = 0.0                # |Σφ − Δ|
    grouped_players: Dict[str, List[str]] = field(default_factory=dict)
    note: str = "атрибуция по КАНАЛАМ модели; эндогенные руты — pinned (частная производная при фиксированном равновесии)"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_effect": round(self.total_effect, 4),
            "baseline_yes": round(self.baseline_yes, 4),
            "factual_yes": round(self.factual_yes, 4),
            "metric_key": self.metric_key,
            "phi": {k: round(v, 4) for k, v in self.phi.items()},
            "phi_kind": dict(self.phi_kind),
            "indistinguishable_from_zero": list(self.indistinguishable),
            "channel_route": {k: round(v, 4) for k, v in self.channel_route.items()},
            "counterfactuals": self.counterfactuals,
            "se_subsample": round(self.se_y, 5),
            "se_effect": round(self.se_delta, 5),
            "efficiency_gap": round(self.efficiency_gap, 9),
            "grouped_players": self.grouped_players,
            "note": self.note,
        }


def pinned_subsample(agents: List[Any], cap: int = _ATTR_CAP,
                     offset: int = 0, stride: int = 1) -> List[Any]:
    """Детерминированная подвыборка (страйд/префикс) для всех коалиций."""
    sub = agents[offset::stride] if stride > 1 else agents
    return sub[:cap] if len(sub) > cap else sub


def _changed_players(factual: Dict[str, float], baseline: Dict[str, float]
                     ) -> List[str]:
    """Руты, отличающиеся от baseline (только они участвуют в дележе)."""
    return [r for r in graph.ROOT_KEYS
            if abs(float(factual.get(r, baseline[r])) - baseline[r]) > 1e-9]


def _group_if_needed(players: List[str], marg: Dict[str, float]
                     ) -> "tuple[List[str], Dict[str, List[str]]]":
    """При k>_MAX_PLAYERS слить наименее влиятельные руты в одного игрока."""
    if len(players) <= _MAX_PLAYERS:
        return players, {}
    ranked = sorted(players, key=lambda r: -abs(marg.get(r, 0.0)))
    keep = ranked[:_MAX_PLAYERS - 1]
    merged = ranked[_MAX_PLAYERS - 1:]
    eff = keep + ["__grouped__"]
    return eff, {"__grouped__": merged}


def _coalition_values(players: List[str], factual: Dict[str, float],
                      baseline: Dict[str, float], grouping: Dict[str, List[str]],
                      eval_fn: Callable[[Dict[str, float]], float]
                      ) -> Dict[frozenset, float]:
    """Значение y(мир) для каждой из 2^k коалиций (одна подвыборка)."""
    def world_of(combo) -> Dict[str, float]:
        w = dict(baseline)
        for idx in combo:
            p = players[idx]
            members = grouping.get(p, [p])
            for m in members:
                w[m] = factual.get(m, baseline[m])
        return w
    k = len(players)
    vals: Dict[frozenset, float] = {}
    for size in range(k + 1):
        for combo in combinations(range(k), size):
            vals[frozenset(combo)] = eval_fn(world_of(combo))
    return vals


def _shapley(players: List[str], vals: Dict[frozenset, float]
             ) -> "tuple[Dict[str, float], float]":
    k = len(players)
    base = vals[frozenset()]
    phi: Dict[str, float] = {}
    for i in range(k):
        others = [j for j in range(k) if j != i]
        total = 0.0
        for size in range(len(others) + 1):
            for combo in combinations(others, size):
                S = frozenset(combo)
                w = (math.factorial(size) * math.factorial(k - size - 1)
                     / math.factorial(k))
                total += w * (vals[S | {i}] - vals[S])
        phi[players[i]] = total
    delta = vals[frozenset(range(k))] - base
    return phi, delta


def _channel_means(agents_sub, scenario_dict, product_dict) -> Dict[str, float]:
    A = build_arrays(agents_sub, product_dict, None)
    comps = _components(A, scenario_dict, product_dict)
    keys = ["price", "income", "risk", "afford", "demo", "comply", "feat"]
    out = {k: float(np.mean(comps[i])) for i, k in enumerate(keys)}
    out["base"] = product_dict["a0"] + scenario_dict.get("a0_shift", 0.0)
    return out


def attribute(agents: List[Any], base_scenario, base_product,
              factual_roots: Dict[str, float],
              income_ref_map: Optional[Dict[str, float]] = None,
              trust0: float = 0.5,
              world_eval_fn: Optional[Callable[[List[Any], Dict[str, float]], float]] = None,
              metric_key: str = "adoption_yes_rate") -> AttributionResult:
    """Разложить эффект решения на рут-факторы (Шепли) и каналы (медиация).

    По умолчанию (``world_eval_fn=None``) — БЕЗ ИЗМЕНЕНИЙ: та же атрибуция доли
    «да» через ``graph.eval_world``, что и раньше. ``world_eval_fn(sub, world)``
    — необязательная точка расширения: подставить любую другую метрику (не
    только принятие продукта одним движком), например агрегат гетерогенной
    экономики (см. ``agents.economy.Economy.eval_world``). Формула Шепли и
    честные диагностики (efficiency/SE) работают одинаково для любой метрики;
    разложение по КАНАЛАМ — только для встроенной модели (см. ниже)."""
    baseline = graph.reference_vector()
    sub = pinned_subsample(agents)

    def ev(world: Dict[str, float]) -> float:
        if world_eval_fn is not None:
            return world_eval_fn(sub, world)
        return graph.eval_world(sub, base_scenario, base_product, world,
                                income_ref_map, trust0)

    players0 = _changed_players(factual_roots, baseline)
    y_base = ev(baseline)
    y_fact = ev({**baseline, **{r: factual_roots.get(r, baseline[r])
                                for r in players0}})
    res = AttributionResult(total_effect=y_fact - y_base, baseline_yes=y_base,
                            factual_yes=y_fact, metric_key=metric_key)
    if not players0:
        return res

    # маргиналы (для группировки при k>предела)
    marg = {r: abs(ev({**baseline, r: factual_roots[r]}) - y_base)
            for r in players0}
    players, grouping = _group_if_needed(players0, marg)

    vals = _coalition_values(players, factual_roots, baseline, grouping, ev)
    phi, delta = _shapley(players, vals)
    res.phi = phi
    res.phi_kind = {p: ("pinned" if any(graph.is_endogenous(m)
                                        for m in grouping.get(p, [p]))
                        else "exogenous") for p in players}
    res.efficiency_gap = abs(sum(phi.values()) - delta)
    res.grouped_players = grouping

    # SE(y) шум подвыборки и SE(Δ) стабильность эффекта
    m = max(len(sub), 1)
    # SE(y) — шум формулы Бернулли p(1-p)/m; неопределён для произвольной метрики
    res.se_y = 0.0 if world_eval_fn is not None else math.sqrt(
        max(y_fact * (1 - y_fact), 0.0) / m)
    deltas = []
    for f in range(_POP_FOLDS):
        subf = pinned_subsample(agents, offset=f, stride=_POP_FOLDS)
        if len(subf) < 50:
            continue

        def evf(world, _s=subf):
            if world_eval_fn is not None:
                return world_eval_fn(_s, world)
            return graph.eval_world(_s, base_scenario, base_product, world,
                                    income_ref_map, trust0)
        fact_world = {**baseline, **{r: factual_roots.get(r, baseline[r])
                                     for r in players0}}
        deltas.append(evf(fact_world) - evf(baseline))
    if len(deltas) >= 2:
        res.se_delta = float(np.std(deltas, ddof=1))
    # порог шума: SE(Δ) при наличии ≥2 фолдов, иначе fallback на SE(y),
    # чтобы при малой популяции список не схлопывался в пустой (2·0=0)
    noise_thr = 2 * max(res.se_delta, res.se_y)
    res.indistinguishable = [p for p, v in phi.items()
                             if abs(v) < noise_thr]

    # маршрут по каналам (структурная медиация) — только для встроенной модели
    # принятия продукта; для внешней метрики (world_eval_fn) разложение по
    # каналам не имеет смысла (нет формулы V, которую можно разложить) — честно
    # оставляем пустым с пояснением, а не гадаем
    fact_world = {**baseline, **{r: factual_roots.get(r, baseline[r])
                                 for r in players0}}
    if world_eval_fn is None:
        p_dict = base_product.to_engine_dict()
        ch_fact = _channel_means(sub, _scen_dict(base_scenario, fact_world, trust0),
                                 _product_at(base_product, fact_world))
        ch_base = _channel_means(sub, _scen_dict(base_scenario, baseline, trust0), p_dict)
        res.channel_route = {k: ch_fact[k] - ch_base[k] for k in ch_fact}
    else:
        res.note = (res.note + "; метрика задана внешней функцией — разложение "
                    "по каналам недоступно (канал специфичен формуле принятия "
                    "продукта одного движка)")

    # контрфактики по каждому руту (что было бы при возврате к baseline)
    for r in players0:
        cf_world = dict(fact_world)
        cf_world[r] = baseline[r]
        cf = ev(cf_world) - y_fact
        entry = {"if_root_at_baseline_delta": round(cf, 4)}
        if graph.is_endogenous(r):
            entry["kind"] = "pinned (fixed equilibrium; full re-equilibration differs)"
        res.counterfactuals[r] = entry
    return res


def _scen_dict(base_scenario, roots: Dict[str, float], trust0: float) -> Dict:
    from dataclasses import replace as _r
    ov = graph._overrides_from_market(roots, trust0)
    scen = _r(base_scenario,
              price_change=roots.get("price_change",
                                     getattr(base_scenario, "price_change", 0.0)),
              substitutes=ov["substitutes"], a0_shift=ov["a0_shift"])
    return scen.to_engine_dict()


def _product_at(base_product, roots: Dict[str, float]) -> Dict:
    from ..engine.calibration import (calibrate_product, _INFLATION_ANCHOR,
                                      _RATE_ANCHOR)
    macro = {"central_bank.inflation_rate":
             roots.get("central_bank.inflation_rate", _INFLATION_ANCHOR),
             "central_bank.policy_rate":
             roots.get("central_bank.policy_rate", _RATE_ANCHOR)}
    return calibrate_product(base_product, macro)[0].to_engine_dict()
