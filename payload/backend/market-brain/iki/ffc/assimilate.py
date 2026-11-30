# -*- coding: utf-8 -*-
"""Ассимиляция фактов в длинный прогноз и разбор ошибки по горизонту.

Годовой прогноз не считается один раз. Ведётся ансамбль траекторий, и каждый
пришедший факт ПОДТЯГИВАЕТ ансамбль, а не запускает пересчёт с нуля. Это
ансамблевый фильтр Калмана: усиление считается по выборочной ковариации
ансамбля, траектории не отбрасываются.

Схлопывание ансамбля (ensemble collapse) — главный тихий отказ этого класса
методов: разброс уходит в ноль, прогноз становится уверенным и стабильно
неверным. Поэтому здесь есть жёсткий пол разброса и явная проверка на него.

Требование «абсолютной плотности прогноза без затухания» невыполнимо: информация
о будущем стохастической системы убывает с горизонтом. Выполнимо другое, и оно
реализовано в :func:`decompose_error` — ЗАТУХАНИЕ ИЗМЕРЯЕТСЯ, ошибка
раскладывается на неустранимый шум, смещение (чинится структурой) и разброс
(чинится данными), а горизонт, где остался один шум, честно объявляется
непрогнозируемым по значению и переводится в структурный режим.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: доля стартового разброса, ниже которой ансамбль признан схлопнувшимся
COLLAPSE_FLOOR = 0.15

#: раздувание ансамбля при подходе к полу (covariance inflation)
INFLATION = 1.05

#: минимальный R², ниже которого точечный прогноз на горизонт не выпускается
MIN_R2_FOR_POINT = 0.10


@dataclass
class Ensemble:
    """Ансамбль траекторий одного показателя."""

    members: List[float]
    sd0: float
    step_sd: float
    drift: float = 0.0
    n_assimilated: int = 0
    collapsed_guard_hits: int = 0

    @property
    def mean(self) -> float:
        return sum(self.members) / max(1, len(self.members))

    @property
    def sd(self) -> float:
        n = len(self.members)
        if n < 2:
            return 0.0
        m = self.mean
        return math.sqrt(sum((x - m) ** 2 for x in self.members) / (n - 1))

    def advance(self, rnd) -> None:
        """Шаг вперёд: дрейф плюс собственный шум каждой траектории."""
        self.members = [x + self.drift + self.step_sd * rnd()
                        for x in self.members]

    def assimilate(self, obs: float, obs_sd: float, rnd) -> float:
        """Шаг ассимиляции. Возвращает применённое усиление K.

        Наблюдение возмущается (perturbed observations) — иначе апостериорный
        разброс систематически занижается, и ансамбль схлопывается за десяток
        шагов, оставаясь при этом внешне исправным.
        """
        var = self.sd ** 2
        r = max(obs_sd ** 2, 1e-12)
        K = var / (var + r)
        self.members = [x + K * ((obs + obs_sd * rnd()) - x) for x in self.members]
        self.n_assimilated += 1
        self._guard()
        return K

    def _guard(self) -> None:
        """Не дать разбросу уйти ниже пола: раздуваем вокруг среднего."""
        floor = COLLAPSE_FLOOR * self.sd0
        sd = self.sd
        if sd < floor and sd > 0.0:
            m = self.mean
            k = min(floor / sd, INFLATION * floor / max(sd, 1e-9))
            self.members = [m + (x - m) * k for x in self.members]
            self.collapsed_guard_hits += 1
        elif sd == 0.0 and self.sd0 > 0.0:
            m = self.mean
            self.members = [m + floor * (i - len(self.members) / 2.0)
                            / max(1.0, len(self.members))
                            for i in range(len(self.members))]
            self.collapsed_guard_hits += 1

    def collapsed(self) -> bool:
        return self.sd < COLLAPSE_FLOOR * self.sd0 * 0.999

    def to_dict(self) -> Dict[str, Any]:
        return {"mean": round(self.mean, 6), "sd": round(self.sd, 6),
                "n": len(self.members), "n_assimilated": self.n_assimilated,
                "guard_hits": self.collapsed_guard_hits,
                "collapsed": self.collapsed()}

    @classmethod
    def start(cls, mean: float, sd: float, n: int = 200, *,
              step_sd: float = 0.0, drift: float = 0.0,
              seed: int = 20260816) -> "Ensemble":
        rnd = make_rng(seed)
        return cls(members=[mean + sd * rnd() for _ in range(n)], sd0=sd,
                   step_sd=step_sd if step_sd > 0 else sd * 0.25, drift=drift)


def make_rng(seed: int):
    """Детерминированный стандартный нормальный генератор."""
    try:
        import numpy as _np
        g = _np.random.default_rng(seed)
        return lambda: float(g.standard_normal())
    except Exception:                                # pragma: no cover
        import random as _r
        r = _r.Random(seed)
        return lambda: r.gauss(0.0, 1.0)


# ==========================================================================
# Разбор ошибки по горизонту
# ==========================================================================
@dataclass(frozen=True)
class HorizonError:
    """Ошибка на одном горизонте, разложенная на источники."""

    horizon_days: int
    n: int
    mse: float
    bias2: float
    variance: float
    noise: float
    r2: float
    dominant: str                 # noise | bias | variance
    point_forecast_ok: bool
    advice: str

    def to_dict(self) -> Dict[str, Any]:
        return {"horizon_days": self.horizon_days, "n": self.n,
                "mse": round(self.mse, 6), "bias2": round(self.bias2, 6),
                "variance": round(self.variance, 6),
                "noise": round(self.noise, 6), "r2": round(self.r2, 4),
                "dominant": self.dominant,
                "point_forecast_ok": self.point_forecast_ok,
                "advice": self.advice}


def decompose_error(pairs: Sequence[Tuple[float, float]], horizon_days: int,
                    noise_floor: Optional[float] = None) -> HorizonError:
    """Разложить ошибку прогнозов на горизонте.

    Args:
        pairs: список ``(прогноз, факт)`` на этом горизонте.
        noise_floor: неустранимая дисперсия, если известна из независимого
            источника. Не задана — берётся дисперсия факта вокруг скользящей
            собственной динамики (грубая оценка снизу).

    Практический смысл разбора:

    * доминирует смещение → граф неверен, вызывать медленный контур;
    * доминирует разброс → мало данных, расширять сбор;
    * доминирует шум → на этом горизонте значение не прогнозируемо,
      выпускать структурный прогноз вместо числа.
    """
    n = len(pairs)
    if n < 3:
        return HorizonError(horizon_days, n, 0.0, 0.0, 0.0, 0.0, 0.0,
                            "noise", False,
                            "наблюдений меньше трёх: разбор ошибки не считается")
    errs = [f - p for p, f in pairs]
    facts = [f for _p, f in pairs]
    mean_err = sum(errs) / n
    bias2 = mean_err ** 2
    variance = sum((e - mean_err) ** 2 for e in errs) / n
    mse = sum(e * e for e in errs) / n
    fmean = sum(facts) / n
    sst = sum((f - fmean) ** 2 for f in facts) / n
    noise = noise_floor if noise_floor is not None else min(variance, sst * 0.25)
    r2 = 0.0 if sst <= 1e-12 else max(0.0, 1.0 - mse / sst)

    parts = {"bias": bias2, "variance": max(variance - noise, 0.0), "noise": noise}
    dominant = max(parts.items(), key=lambda kv: (kv[1], kv[0]))[0]
    ok = r2 >= MIN_R2_FOR_POINT
    advice = {
        "bias": "смещение доминирует — пересмотреть структуру (медленный контур)",
        "variance": "разброс доминирует — расширять сбор данных",
        "noise": "остался неустранимый шум — перейти к структурному прогнозу",
    }[dominant]
    if not ok:
        advice = ("R² %.2f ниже порога: точечный прогноз на этом горизонте "
                  "не выпускается, только структурный" % r2)
    return HorizonError(horizon_days, n, mse, bias2, variance, noise, r2,
                        dominant, ok, advice)


@dataclass(frozen=True)
class StructuralForecast:
    """Прогноз на горизонте, где число не выпускается: порядок механизмов.

    Проверяется не значение, а НАЛИЧИЕ И ПОРЯДОК звеньев — это фальсифицируемо
    и на годовом горизонте надёжнее числа.
    """

    horizon_days: int
    chain: List[Dict[str, Any]]
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"horizon_days": self.horizon_days, "chain": self.chain,
                "note": self.note}

    def verify(self, observed_order: Sequence[str]) -> Dict[str, Any]:
        """Сверка с фактом: какие звенья наступили и в том ли порядке."""
        expected = [str(c.get("mechanism", "")) for c in self.chain]
        present = [m for m in expected if m in observed_order]
        idx = [list(observed_order).index(m) for m in present]
        ordered = idx == sorted(idx)
        return {"expected": expected, "observed": list(observed_order),
                "present": present,
                "coverage": len(present) / max(1, len(expected)),
                "order_kept": ordered}


def to_structural(horizon_days: int, mechanisms: Sequence[Dict[str, Any]],
                  note: str = "") -> StructuralForecast:
    return StructuralForecast(horizon_days, [dict(m) for m in mechanisms], note)


__all__ = ["Ensemble", "make_rng", "HorizonError", "decompose_error",
           "StructuralForecast", "to_structural", "COLLAPSE_FLOOR",
           "MIN_R2_FOR_POINT"]
