# -*- coding: utf-8 -*-
"""Структуры варргейминга: убеждение о конкуренте, ход, оценка хода.

Слой ПРИПАЯН к :mod:`iki.engine.market_game`: он вызывает существующие
``best_response``/``market_share``, но ядро о нём ничего не знает и не
импортирует его (tests/test_layering.py).

Главное отличие от ``FirmSpec`` ядра: там издержки конкурента — ЧИСЛО
(сценарный вход, задаётся аналитиком). Здесь издержки — ИНТЕРВАЛ, потому что
у реального конкурента их никто не наблюдал; они выводятся из открытых
маркеров и всегда несут неопределённость. Любая оценка хода, которая
верна только при оптимистичном конце интервала, считается неверной.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace, asdict
from typing import Any, Dict, List, Optional, Tuple

#: типы поведения конкурента (скрытая переменная байесовской игры).
#: Больше трёх типов история ответов различить не позволяет: наблюдений
#: по одному конкуренту — единицы в квартал.
TYPES = ("aggressive", "accommodating", "constrained")

#: равномерное незнание: пока конкурент не ответил ни на один наш ход,
#: утверждать что-либо о его характере нельзя.
UNIFORM_TYPES = {t: 1.0 / len(TYPES) for t in TYPES}

#: запас на ошибку оценки чужих издержек в критерии асимметрии (§ evaluate).
#: Ноль означал бы «верим своей оценке издержек конкурента точно» — а её
#: никто не наблюдал.
ASYMMETRY_EPSILON = 0.002


@dataclass(frozen=True, slots=True)
class RivalBelief:
    """Убеждение о конкуренте. Всё, что не наблюдалось, — интервал или распределение.

    ``evidence_ids`` обязателен по смыслу: убеждение, которое нельзя возвести
    к конкретным наблюдениям, неотличимо от мнения аналитика. Пустой список
    допустим ровно в одном случае — стартовое незнание (``unknown``).
    """

    rival_id: str
    liquidity_mean: float = 0.0        # оценка запаса ликвидности (усл. ед.)
    liquidity_var: float = 1.0         # дисперсия оценки; растёт без наблюдений
    volume_mean: float = 0.0           # оценка объёма выдач
    volume_var: float = 1.0
    cost_lo: float = 0.0               # предельные издержки: НИЖНИЙ конец
    cost_hi: float = 0.0               # ВЕРХНИЙ конец
    fixed_burn: float = 0.0            # постоянные издержки за период
    debt_service: float = 0.0          # обслуживание фондирования за период
    margin: float = 0.0                # маржа на единицу объёма
    type_probs: Dict[str, float] = field(default_factory=lambda: dict(UNIFORM_TYPES))
    updated_at: float = 0.0
    evidence_ids: Tuple[str, ...] = ()

    # -- свойства ---------------------------------------------------------
    @property
    def cost_mid(self) -> float:
        return (self.cost_lo + self.cost_hi) / 2.0

    @property
    def cost_width(self) -> float:
        return max(0.0, self.cost_hi - self.cost_lo)

    def type_entropy(self) -> float:
        """Насколько мы не понимаем этого конкурента, в натах.

        Максимум ``ln(3) ≈ 1.0986`` — полное незнание. Ход, рассчитанный при
        энтропии у максимума, — авантюра, и это должно быть видно числом,
        а не подразумеваться.
        """
        return -sum(p * math.log(p + 1e-12) for p in self.type_probs.values())

    def dominant_type(self) -> str:
        return max(self.type_probs.items(), key=lambda kv: (kv[1], kv[0]))[0]

    def is_unknown(self) -> bool:
        """Стартовое незнание: убеждение ни на чём не основано."""
        return not self.evidence_ids

    def normalized(self) -> "RivalBelief":
        z = sum(self.type_probs.values()) or 1.0
        return replace(self, type_probs={k: v / z
                                         for k, v in sorted(self.type_probs.items())})

    @classmethod
    def unknown(cls, rival_id: str) -> "RivalBelief":
        return cls(rival_id=rival_id, type_probs=dict(UNIFORM_TYPES))

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["evidence_ids"] = list(self.evidence_ids)
        d["type_entropy"] = round(self.type_entropy(), 4)
        d["dominant_type"] = self.dominant_type()
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RivalBelief":
        return cls(
            rival_id=str(d["rival_id"]),
            liquidity_mean=float(d.get("liquidity_mean", 0.0)),
            liquidity_var=float(d.get("liquidity_var", 1.0)),
            volume_mean=float(d.get("volume_mean", 0.0)),
            volume_var=float(d.get("volume_var", 1.0)),
            cost_lo=float(d.get("cost_lo", 0.0)),
            cost_hi=float(d.get("cost_hi", 0.0)),
            fixed_burn=float(d.get("fixed_burn", 0.0)),
            debt_service=float(d.get("debt_service", 0.0)),
            margin=float(d.get("margin", 0.0)),
            type_probs=dict(d.get("type_probs") or UNIFORM_TYPES),
            updated_at=float(d.get("updated_at", 0.0)),
            evidence_ids=tuple(d.get("evidence_ids") or ()),
        )


@dataclass(frozen=True, slots=True)
class Move:
    """Наш ход. ``cost_to_us`` — прямые издержки хода, не альтернативные."""

    kind: str                       # rate | limit | speed | geo | product | channel
    magnitude: float                # относительное изменение (для rate — сдвиг цены)
    segment: str = "all"
    cost_to_us: float = 0.0
    reversible_within_days: int = 30
    label: str = ""

    @property
    def reversible(self) -> bool:
        return self.reversible_within_days <= 90

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["reversible"] = self.reversible
        return d


@dataclass(frozen=True, slots=True)
class MoveEvaluation:
    """Итог оценки одного хода.

    ``our_dprofit`` — интервал, а не число: он зависит от неизвестных издержек
    конкурента через его ответ. Точка здесь была бы ложной определённостью.
    """

    move: Move
    our_dprofit_lo: float
    our_dprofit_hi: float
    rival_response_price: float
    rival_dprofit_if_responds: float
    rival_dprofit_if_silent: float
    asymmetric: bool
    war_probability: float
    break_probability: Dict[int, float] = field(default_factory=dict)
    allowed: bool = True
    blocked_reason: str = ""
    belief_entropy: float = 0.0
    converged: bool = True
    notes: Tuple[str, ...] = ()

    @property
    def our_dprofit_worst(self) -> float:
        return self.our_dprofit_lo

    def to_dict(self) -> Dict[str, Any]:
        return {
            "move": self.move.to_dict(),
            "our_dprofit": [round(self.our_dprofit_lo, 6),
                            round(self.our_dprofit_hi, 6)],
            "rival_response_price": round(self.rival_response_price, 6),
            "rival_dprofit_if_responds": round(self.rival_dprofit_if_responds, 6),
            "rival_dprofit_if_silent": round(self.rival_dprofit_if_silent, 6),
            "asymmetric": self.asymmetric,
            "war_probability": round(self.war_probability, 4),
            "break_probability": {str(k): round(v, 4)
                                  for k, v in sorted(self.break_probability.items())},
            "allowed": self.allowed,
            "blocked_reason": self.blocked_reason,
            "belief_entropy": round(self.belief_entropy, 4),
            "converged": self.converged,
            "notes": list(self.notes),
        }


def update_type(belief: RivalBelief, observed_magnitude: float,
                expected_by_type: Dict[str, float],
                sharpness: float = 3.0,
                evidence_id: str = "") -> RivalBelief:
    """Байесовское обновление типа конкурента по НАБЛЮДЁННОМУ ответу.

    Правдоподобие тем выше, чем ближе фактический ход к ожидаемому от типа:
    ``P(a|θ) ∝ exp(-sharpness · |a − a_θ|)``. Тип нельзя спросить — его можно
    только вывести из истории того, как конкурент отвечал.

    Молчание — тоже наблюдение (``observed_magnitude=0``), и оно сдвигает
    апостериор к ``constrained``: у кого есть деньги и характер, тот отвечает.
    """
    post: Dict[str, float] = {}
    for theta in TYPES:
        prior = float(belief.type_probs.get(theta, 0.0))
        expected = float(expected_by_type.get(theta, 0.0))
        d = abs(observed_magnitude - expected)
        post[theta] = prior * math.exp(-sharpness * d)
    z = sum(post.values())
    if z <= 0.0:
        # ни один тип не объясняет наблюдение — не выдумываем апостериор,
        # возвращаемся к незнанию, но помним, что наблюдение было
        post = dict(UNIFORM_TYPES)
        z = 1.0
    ev = belief.evidence_ids + ((evidence_id,) if evidence_id else ())
    return replace(belief,
                   type_probs={k: v / z for k, v in sorted(post.items())},
                   evidence_ids=ev,
                   updated_at=time.time()).normalized()


__all__ = ["TYPES", "UNIFORM_TYPES", "ASYMMETRY_EPSILON",
           "RivalBelief", "Move", "MoveEvaluation", "update_type"]
