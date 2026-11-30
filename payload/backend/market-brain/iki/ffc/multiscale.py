# -*- coding: utf-8 -*-
"""Согласование масштабов: день, месяц, год говорят об одном рынке.

Разные горизонты живут в разных данных и разных моделях. Дневной — платежи и
касса, месячный — винтажи и просрочка, годовой — макро и регулятор. Если их не
согласовывать, платформа выдаёт три прогноза, противоречащих друг другу, и
руководитель выбирает тот, который ему нравится.

Согласование — не усреднение. Приоритет отдаётся масштабу с БОЛЬШЕЙ
разрешающей способностью на своём горизонте, а расхождение между масштабами
не сглаживается, а измеряется: устойчивое расхождение — это сигнал, что одна
из моделей сломалась, и он ценнее любого из двух прогнозов.

Алгоритм: сначала агрегация нижнего масштаба в верхний, затем взвешивание по
обратной дисперсии, затем проверка согласованности (совместимы ли интервалы).
Несовместимые интервалы НЕ сливаются — возвращается конфликт.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: масштабы и их длительность в днях
SCALES = {"daily": 1, "weekly": 7, "monthly": 30, "quarterly": 91,
          "yearly": 365}

#: во сколько сигм должны разойтись интервалы, чтобы это признали конфликтом,
#: а не шумом
CONFLICT_SIGMAS = 2.0


@dataclass(frozen=True)
class ScaleForecast:
    """Прогноз одного масштаба на общий горизонт."""

    scale: str
    horizon_days: int
    value: float
    sd: float
    n_obs: int
    source: str = ""

    def __post_init__(self) -> None:
        if self.scale not in SCALES:
            raise ValueError("неизвестный масштаб: %s" % self.scale)
        if self.sd < 0:
            raise ValueError("СКО не может быть отрицательным")

    @property
    def precision(self) -> float:
        """Обратная дисперсия — вес при согласовании."""
        return 1.0 / max(self.sd ** 2, 1e-12)

    def resolution_penalty(self) -> float:
        """Штраф за экстраполяцию далеко за пределы своего масштаба.

        Дневная модель на годовом горизонте формально даёт число, но её
        разрешение к этому горизонту не относится. Штраф растёт с отношением
        горизонта к длительности масштаба.
        """
        own = SCALES[self.scale]
        ratio = self.horizon_days / max(own, 1)
        return 1.0 / (1.0 + math.log1p(max(0.0, ratio - 1.0)))

    def to_dict(self) -> Dict[str, Any]:
        return {"scale": self.scale, "horizon_days": self.horizon_days,
                "value": round(self.value, 6), "sd": round(self.sd, 6),
                "n_obs": self.n_obs, "source": self.source,
                "resolution_penalty": round(self.resolution_penalty(), 4)}


@dataclass(frozen=True)
class Reconciled:
    """Итог согласования: значение, интервал и — главное — конфликты."""

    value: float
    sd: float
    lo: float
    hi: float
    contributors: Dict[str, float]
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    consistent: bool = True
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"value": round(self.value, 6), "sd": round(self.sd, 6),
                "interval": [round(self.lo, 6), round(self.hi, 6)],
                "contributors": {k: round(v, 4)
                                 for k, v in sorted(self.contributors.items())},
                "conflicts": self.conflicts, "consistent": self.consistent,
                "note": self.note}


def _conflict(a: ScaleForecast, b: ScaleForecast) -> Optional[Dict[str, Any]]:
    """Расходятся ли два прогноза больше, чем допускает их собственный шум."""
    gap = abs(a.value - b.value)
    pooled = math.sqrt(a.sd ** 2 + b.sd ** 2) or 1e-9
    if gap > CONFLICT_SIGMAS * pooled:
        return {"scales": [a.scale, b.scale],
                "values": [round(a.value, 6), round(b.value, 6)],
                "gap_sigmas": round(gap / pooled, 2),
                "note": "масштабы противоречат друг другу — сливать нельзя"}
    return None


def reconcile(forecasts: Sequence[ScaleForecast]) -> Reconciled:
    """Согласовать прогнозы разных масштабов на один горизонт.

    Конфликтующие прогнозы НЕ усредняются: среднее двух несовместимых чисел —
    третье число, которого не утверждает ни одна модель. Возвращается признак
    ``consistent=False``, и решение принимает человек, зная о расхождении.
    """
    fs = [f for f in forecasts if f.n_obs > 0]
    if not fs:
        return Reconciled(0.0, 0.0, 0.0, 0.0, {}, [], False,
                          "прогнозов с наблюдениями нет")
    if len({f.horizon_days for f in fs}) > 1:
        return Reconciled(0.0, 0.0, 0.0, 0.0, {}, [], False,
                          "прогнозы даны на разные горизонты — согласование "
                          "не выполняется")

    conflicts: List[Dict[str, Any]] = []
    for i in range(len(fs)):
        for j in range(i + 1, len(fs)):
            c = _conflict(fs[i], fs[j])
            if c:
                conflicts.append(c)

    weights = {f.scale: f.precision * f.resolution_penalty() for f in fs}
    z = sum(weights.values()) or 1.0
    value = sum(f.value * weights[f.scale] for f in fs) / z
    var = 1.0 / max(sum(f.precision * f.resolution_penalty() for f in fs), 1e-12)
    sd = math.sqrt(var)

    if conflicts:
        # интервал расширяется до объединения расходящихся, чтобы согласованное
        # значение не выглядело точнее, чем позволяет спор моделей
        lo = min(f.value - 1.96 * f.sd for f in fs)
        hi = max(f.value + 1.96 * f.sd for f in fs)
        return Reconciled(value, sd, lo, hi,
                          {k: v / z for k, v in weights.items()}, conflicts,
                          False,
                          "масштабы расходятся: интервал расширен до их "
                          "объединения, точечное значение справочно")

    return Reconciled(value, sd, value - 1.96 * sd, value + 1.96 * sd,
                      {k: v / z for k, v in weights.items()}, [], True,
                      "масштабы согласованы взвешиванием по точности")


def aggregate_up(values: Sequence[float], from_scale: str, to_scale: str,
                 *, additive: bool = True) -> Tuple[float, float]:
    """Поднять ряд нижнего масштаба до верхнего. Возвращает ``(значение, СКО)``.

    ``additive=True`` — величина складывается (объём выдач, платежи);
    ``False`` — усредняется (ставка, доля просрочки). Перепутать это — обычная
    причина расхождения на порядок между дневным и месячным контуром.
    """
    if from_scale not in SCALES or to_scale not in SCALES:
        raise ValueError("неизвестный масштаб")
    k = SCALES[to_scale] / max(SCALES[from_scale], 1)
    vals = [float(v) for v in values]
    if not vals:
        return 0.0, 0.0
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)
    if additive:
        # сумма k независимых периодов: среднее ×k, дисперсия ×k
        return mean * k, math.sqrt(max(var * k, 0.0))
    # среднее k периодов: дисперсия делится на k
    return mean, math.sqrt(max(var / k, 0.0))


__all__ = ["SCALES", "ScaleForecast", "Reconciled", "reconcile", "aggregate_up",
           "CONFLICT_SIGMAS"]
