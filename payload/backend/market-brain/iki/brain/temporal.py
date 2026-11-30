"""Книжная state-динамика во времени — вплетена в реактивный цикл движка.

Здесь книги перестают быть «снимком цепочки» и становятся ЧАСТЬЮ темпорального
симулятора. :class:`BookDynamics` — это ``book_overlay`` для
``engine.reactive.simulate_reactive``: каждый период она

1. замыкает петлю с движком — реализованный импульс спроса (сарафанное радио
   агентов) вливается в книжные ключи принятия (``peer_adoption``/``adoption``);
2. прогоняет ОДИН хоп книжных передаточных функций (механизмов) — поэтому
   ``reinforcing_feedback`` раскручивается период-за-периодом (S-кривая от книг),
   ``delay`` даёт лаг, ``balancing_feedback`` гасит;
3. насыщает состояние (издержки не растут без предела — честная сатурация);
4. отдаёт ОГРАНИЧЕННОЕ давление на агентов как аддитив к ``a0_shift`` движка
   («B давит на агентов»), взвешенное эпистемическим тиром (``candidate``=0).

Так книжный граф и верифицированное равновесие движка (конкуренты/регулятор/СМИ/
соц-диффузия) считаются ОДНИМ процессом, а не двумя слоями рядом. Детерминированно,
без сети; движок при отсутствии overlay работает байт-в-байт прежним.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Dict, List, Optional

from .schema import Mechanism, PROMOTED, REFERENCE, CANDIDATE
from . import bindings


#: эпистемический тир → множитель веса ребра (губернатор: candidate инертен).
_TIER_W = {PROMOTED: 1.0, REFERENCE: 0.5, CANDIDATE: 0.0}


class BookDynamics:
    """Разворачиваемая во времени книжная state-динамика (overlay для реактива)."""

    def __init__(self, mechs: List[Mechanism], roots: Dict[str, float],
                 kappa: float = 0.08, damping: float = 0.5,
                 feedback_gain: float = 0.6, saturation: float = 1.5):
        #: рёбра-передаточные функции (retired и candidate-вес 0 отфильтрованы)
        self.edges = []
        for m in mechs:
            if m.confidence == "retired":
                continue
            tw = _TIER_W.get(m.confidence, 0.0)
            if tw <= 0.0:
                continue
            mag = abs(m.magnitude) if m.magnitude is not None else 1.0
            self.edges.append((m.cause_key, m.effect_key, m.sign * mag * tw, m.form))
        self.adj = defaultdict(list)
        for c, e, w, form in self.edges:
            self.adj[c].append((e, w, form))
        #: стартовое состояние = впрыск решения сценария в книжные ключи
        self.state: Dict[str, float] = dict(bindings.scenario_seeds(roots))
        #: прямые входы решения — домен ДВИЖКА (price/risk/base/trust/…). Они нужны,
        #: чтобы гнать механизмы, но в давление НЕ идут (иначе двойной счёт: движок
        #: уже считает их в _components). Книжный вклад = ЭМЕРДЖЕНТНЫЕ состояния.
        self._seed_keys = set(self.state)
        self.kappa = kappa
        self.damping = damping
        self.feedback_gain = feedback_gain
        self.saturation = saturation
        self.prev_demand: Optional[float] = None
        self.trace: List[Dict[str, Any]] = []

    def _saturate(self, x: float) -> float:
        s = self.saturation
        return max(-s, min(s, x))

    def __call__(self, period: int, state: Any, demand_prev: float) -> float:
        """Один период: петля со спросом → хоп механизмов → ограниченное давление."""
        # Нет активных (reference+) книжных рёбер → overlay полностью инертен:
        # ни петля импульса, ни давление не имеют книжного основания (candidate=0).
        if not self.edges:
            self.trace.append({"period": period,
                               "demand_prev": round(float(demand_prev), 4),
                               "a0_pressure": 0.0, "raw_sink": 0.0, "top_states": []})
            return 0.0
        # (1) петля с движком: ускорение принятия (импульс сарафанного радио) →
        #     книжные ключи принятия. Так «агенты влияют друг на друга» кормит
        #     книжные усиливающие петли (двусторонняя связка движок↔книги).
        if self.prev_demand is not None:
            momentum = demand_prev - self.prev_demand
            for k in ("peer_adoption", "adoption", "social_norm"):
                self.state[k] = self._saturate(
                    self.state.get(k, 0.0) + self.feedback_gain * momentum)
        self.prev_demand = demand_prev

        # (2) один хоп передаточных функций (темпоральный: хоп за период)
        delta: Dict[str, float] = defaultdict(float)
        for cause, level in list(self.state.items()):
            if abs(level) < 1e-12:
                continue
            for (eff, w, _form) in self.adj.get(cause, ()):  # noqa
                delta[eff] += self.damping * w * level
        for k, dv in delta.items():
            self.state[k] = self._saturate(self.state.get(k, 0.0) + dv)

        # (3) ограниченное давление на агентов к доле «да» — ТОЛЬКО по книжным
        #     стокам (BOOK_SINK) и ТОЛЬКО по эмерджентным ключам (не прямым входам
        #     решения): движок сам считает price/risk/base/trust, книги добавляют
        #     то, чего у движка нет (adoption/peer_adoption/social_norm/market_share…).
        #     Сглажено tanh до ±kappa; тир уже учтён в весах рёбер.
        raw = 0.0
        contribs: List[tuple] = []
        for k, v in self.state.items():
            if k in self._seed_keys:
                continue
            pol = bindings.BOOK_SINK_POLARITY.get(k, 0)
            if pol and abs(v) > 1e-9:
                c = pol * v
                raw += c
                contribs.append((k, round(c, 4)))
        pressure = self.kappa * math.tanh(raw)

        contribs.sort(key=lambda kv: -abs(kv[1]))
        self.trace.append({
            "period": period,
            "demand_prev": round(float(demand_prev), 4),
            "a0_pressure": round(pressure, 5),
            "raw_sink": round(raw, 4),
            "top_states": contribs[:6],
        })
        return pressure


def make_overlay(mechs: List[Mechanism], roots: Dict[str, float],
                 **kw: Any) -> BookDynamics:
    """Фабрика overlay для ``simulate_reactive(book_overlay=...)``."""
    return BookDynamics(mechs, roots, **kw)


__all__ = ["BookDynamics", "make_overlay"]
