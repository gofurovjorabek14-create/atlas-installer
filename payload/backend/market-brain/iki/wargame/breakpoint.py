# -*- coding: utf-8 -*-
"""Точка слома конкурента: ненаблюдаемая ликвидность по наблюдаемым маркерам.

Запас ликвидности конкурента не наблюдаем никем, кроме него самого. Наблюдаемы
шумные косвенные маркеры: частота рекламных публикаций, число точек, темп
найма, агрессивность публичных тарифов, доля перетока клиентов к нам. Это в
точности постановка задачи фильтрации: скрытое состояние + зашумлённые
наблюдения.

Модель состояния (период = месяц):

    L(t+1) = L(t) + margin · V(t) − fixed_burn − debt_service + w,  w ~ N(0, q_L)
    V(t+1) = phi · V(t)                                          + w,  w ~ N(0, q_V)

Наблюдение: y = H · [L, V]' + v, v ~ N(0, R).

Почему фильтр, а не регрессия: маркеры приходят нерегулярно и с разной
надёжностью, часть месяцев наблюдений нет вовсе. Фильтр умеет шаг без
наблюдения (только предсказание, дисперсия растёт). Регрессия на пропуске
молча подставляет ноль и врёт тем увереннее, чем меньше видит.

ГЛАВНЫЙ ИНВАРИАНТ МОДУЛЯ: отсутствие наблюдения РАСШИРЯЕТ дисперсию и НЕ
двигает среднее. Обратное поведение — тихий отказ, при котором система
становится тем увереннее, чем хуже видит.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np
    _HAVE_NUMPY = True
except Exception:                                    # pragma: no cover
    np = None                                        # type: ignore
    _HAVE_NUMPY = False

#: инерция объёма выдач: месяц к месяцу портфель не переписывается заново
VOLUME_INERTIA = 0.95

#: сколько траекторий гоняем в задаче о первом достижении нуля. 4000 даёт
#: стандартную ошибку доли ≈0.008 — достаточно для решения «ходить/не ходить»
#: и дёшево по времени.
DEFAULT_PATHS = 4000

#: минимум наблюдений, ниже которого вероятность слома не выпускается наружу
#: числом. Две точки дают формально считаемую дисперсию и полностью
#: бессмысленную экстраполяцию на год.
MIN_OBSERVATIONS = 4


@dataclass
class LiquidityFilter:
    """Фильтр Калмана над состоянием ``x = [ликвидность, объём]``.

    Все матрицы держим списками списков и считаем вручную (2×2), чтобы модуль
    работал и без numpy: офлайн-инвариант платформы важнее пары строк кода.
    """

    x: List[float]                                   # [L, V]
    P: List[List[float]]                             # ковариация 2×2
    margin: float
    fixed_burn: float
    debt_service: float
    #: опорная точка и масштаб для перевода состояния в пространство маркеров.
    #: Маркеры — это z-скоры относительно СОБСТВЕННОЙ истории конкурента
    #: (0 — обычный для него уровень, −1 — на сигму ниже), а не абсолютные
    #: величины: «шесть отделений» ничего не говорят о ликвидности, а «на две
    #: сигмы меньше отделений, чем обычно» говорит.
    ref: List[float] = field(default_factory=lambda: [0.0, 0.0])
    scale: List[float] = field(default_factory=lambda: [1.0, 1.0])
    q_liquidity: float = 0.25
    q_volume: float = 0.05
    n_updates: int = 0
    n_predicts: int = 0
    history: List[Tuple[float, float]] = field(default_factory=list)

    # -- линейная алгебра 2×2 (без зависимостей) --------------------------
    @staticmethod
    def _mm(a: List[List[float]], b: List[List[float]]) -> List[List[float]]:
        return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] for j in range(2)]
                for i in range(2)]

    @staticmethod
    def _mv(a: List[List[float]], v: List[float]) -> List[float]:
        return [a[0][0] * v[0] + a[0][1] * v[1], a[1][0] * v[0] + a[1][1] * v[1]]

    @staticmethod
    def _t(a: List[List[float]]) -> List[List[float]]:
        return [[a[0][0], a[1][0]], [a[0][1], a[1][1]]]

    # -- шаги фильтра -----------------------------------------------------
    def predict(self) -> None:
        """Шаг предсказания. Вызывается КАЖДЫЙ период, даже без наблюдений."""
        A = [[1.0, self.margin], [0.0, VOLUME_INERTIA]]
        b = [-(self.fixed_burn + self.debt_service), 0.0]
        self.x = [self._mv(A, self.x)[0] + b[0], self._mv(A, self.x)[1] + b[1]]
        AP = self._mm(A, self.P)
        self.P = self._mm(AP, self._t(A))
        self.P[0][0] += self.q_liquidity
        self.P[1][1] += self.q_volume
        self.n_predicts += 1
        self.history.append((self.x[0], self.P[0][0]))

    def update(self, y: Sequence[Optional[float]],
               H: Sequence[Sequence[float]],
               R: Sequence[float]) -> int:
        """Шаг коррекции по ПРИШЕДШИМ маркерам.

        ``y[i] is None`` — маркер не пришёл. Такой маркер выбрасывается из
        шага целиком: он не участвует ни в невязке, ни в усилении. Ноль вместо
        пропуска здесь означал бы «мы наблюдали ноль рекламы», что ложь.

        Возвращает число фактически использованных маркеров (0 — коррекции не
        было, состояние осталось от predict со своей расширенной дисперсией).
        """
        idx = [i for i, v in enumerate(y) if v is not None]
        if not idx:
            return 0
        used = 0
        # скалярная последовательная коррекция: каждый маркер обрабатывается
        # отдельно. Для диагонального R это в точности эквивалентно
        # совместному шагу, но не требует обращения матриц произвольного
        # размера — и остаётся честным при любом наборе пришедших маркеров.
        for i in idx:
            # h пересчитан в единицы состояния: маркер приходит в z, состояние
            # живёт в своих единицах, поэтому вес делится на масштаб.
            h_z = [float(H[i][0]), float(H[i][1])]
            h = [h_z[0] / max(self.scale[0], 1e-9),
                 h_z[1] / max(self.scale[1], 1e-9)]
            r = float(R[i])
            Ph = [self.P[0][0] * h[0] + self.P[0][1] * h[1],
                  self.P[1][0] * h[0] + self.P[1][1] * h[1]]
            s = h[0] * Ph[0] + h[1] * Ph[1] + r
            if s <= 1e-12:
                continue
            K = [Ph[0] / s, Ph[1] / s]
            predicted = (h[0] * (self.x[0] - self.ref[0])
                         + h[1] * (self.x[1] - self.ref[1]))
            resid = float(y[i]) - predicted
            self.x = [self.x[0] + K[0] * resid, self.x[1] + K[1] * resid]
            newP = [[0.0, 0.0], [0.0, 0.0]]
            for a in range(2):
                for b_ in range(2):
                    newP[a][b_] = self.P[a][b_] - K[a] * Ph[b_]
            self.P = newP
            used += 1
        self.n_updates += used
        if self.history:
            self.history[-1] = (self.x[0], self.P[0][0])
        return used

    # -- сводка -----------------------------------------------------------
    @property
    def liquidity(self) -> float:
        return self.x[0]

    @property
    def liquidity_var(self) -> float:
        return max(self.P[0][0], 1e-9)

    @property
    def volume(self) -> float:
        return self.x[1]

    def drift_per_period(self) -> float:
        """Ожидаемое изменение ликвидности за период при текущем объёме."""
        return self.margin * self.x[1] - self.fixed_burn - self.debt_service

    def to_dict(self) -> Dict[str, Any]:
        return {"liquidity": round(self.x[0], 4),
                "liquidity_sd": round(math.sqrt(self.liquidity_var), 4),
                "volume": round(self.x[1], 4),
                "drift": round(self.drift_per_period(), 4),
                "n_updates": self.n_updates, "n_predicts": self.n_predicts}

    @classmethod
    def start(cls, *, liquidity0: float, volume0: float, margin: float,
              fixed_burn: float, debt_service: float,
              liquidity_sd0: float = 2.0, volume_sd0: float = 1.0
              ) -> "LiquidityFilter":
        return cls(x=[float(liquidity0), float(volume0)],
                   P=[[liquidity_sd0 ** 2, 0.0], [0.0, volume_sd0 ** 2]],
                   margin=float(margin), fixed_burn=float(fixed_burn),
                   debt_service=float(debt_service),
                   ref=[float(liquidity0), float(volume0)],
                   scale=[float(liquidity_sd0), float(volume_sd0)])


@dataclass(frozen=True)
class BreakEstimate:
    """Оценка вероятности слома. ``known=False`` — наблюдений не хватило."""

    known: bool
    by_horizon: Dict[int, float]
    liquidity: float
    liquidity_sd: float
    drift: float
    n_observations: int
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"known": self.known,
                "by_horizon": {str(k): round(v, 4)
                               for k, v in sorted(self.by_horizon.items())},
                "liquidity": round(self.liquidity, 4),
                "liquidity_sd": round(self.liquidity_sd, 4),
                "drift": round(self.drift, 4),
                "n_observations": self.n_observations,
                "note": self.note}

    @classmethod
    def insufficient(cls, f: "LiquidityFilter", note: str) -> "BreakEstimate":
        return cls(known=False, by_horizon={}, liquidity=f.liquidity,
                   liquidity_sd=math.sqrt(f.liquidity_var),
                   drift=f.drift_per_period(), n_observations=f.n_updates,
                   note=note)


def break_probability(f: LiquidityFilter,
                      horizons_days: Sequence[int] = (90, 180, 365),
                      n_paths: int = DEFAULT_PATHS,
                      seed: int = 20260816) -> BreakEstimate:
    """P(ликвидность уйдёт ниже нуля хотя бы раз за горизонт).

    Это задача о первом достижении границы неоднородным случайным блужданием.
    Аналитической формулы для дрейфа, меняющегося вместе с объёмом, нет —
    считаем Монте-Карло. Seed фиксирован: воспроизводимость в этом
    репозитории — инвариант (см. engine/social.py, engine/survey.py).

    Отказ выдать число при нехватке наблюдений — часть контракта, а не
    ошибка: экстраполяция на год по двум точкам выглядит как результат и
    результатом не является.
    """
    if f.n_updates < MIN_OBSERVATIONS:
        return BreakEstimate.insufficient(
            f, f"наблюдений {f.n_updates} < {MIN_OBSERVATIONS}: "
               f"вероятность слома не оценивается")

    sd_state = math.sqrt(f.liquidity_var)
    sd_step = math.sqrt(max(f.q_liquidity, 1e-9))
    drift = f.drift_per_period()
    rng = _rng(seed)
    out: Dict[int, float] = {}
    max_periods = max(1, max(horizons_days) // 30)

    hits_by_period = [0] * (max_periods + 1)
    for _ in range(n_paths):
        L = f.liquidity + sd_state * rng()
        V = f.volume
        hit_at = None
        for p in range(1, max_periods + 1):
            V *= VOLUME_INERTIA
            L += (f.margin * V - f.fixed_burn - f.debt_service) + sd_step * rng()
            if L < 0.0:
                hit_at = p
                break
        if hit_at is not None:
            for p in range(hit_at, max_periods + 1):
                hits_by_period[p] += 1

    for h in horizons_days:
        periods = max(1, min(h // 30, max_periods))
        out[int(h)] = hits_by_period[periods] / float(n_paths)

    # монотонность по горизонту — свойство задачи о первом достижении:
    # событие «упал за 90 дней» вложено в «упал за 180». Нарушение означало бы
    # ошибку счёта, а не свойство рынка.
    prev = 0.0
    for h in sorted(out):
        out[h] = max(out[h], prev)
        prev = out[h]

    return BreakEstimate(known=True, by_horizon=out, liquidity=f.liquidity,
                         liquidity_sd=sd_state, drift=drift,
                         n_observations=f.n_updates,
                         note=f"{n_paths} траекторий, seed={seed}")


def _rng(seed: int):
    """Стандартный нормальный генератор. numpy, если есть; иначе Бокс–Мюллер.

    Один и тот же seed при разных путях даёт РАЗНЫЕ числа — это допустимо:
    воспроизводимость требуется в пределах одной установки, а не между
    установками с разным набором пакетов. Ветка без numpy существует, чтобы
    модуль не отказывал на машине без него.
    """
    if _HAVE_NUMPY:
        gen = np.random.default_rng(seed)
        return lambda: float(gen.standard_normal())
    import random as _random
    r = _random.Random(seed)
    return lambda: r.gauss(0.0, 1.0)


def marker_matrix(channels: Sequence[str]) -> Tuple[List[List[float]], List[float]]:
    """Матрица наблюдения H и дисперсии шума R для стандартного набора маркеров.

    Веса и шумы — стартовые (Stage 0 в терминах engine-spec): они говорят,
    НАСКОЛЬКО косвенным является каждый маркер. Реклама и найм отражают объём
    (фирма тратит, когда растёт), закрытие точек и рост тарифов — прямое
    давление на ликвидность. Тарифная агрессия шумнее всех: её меняют и по
    маркетинговым причинам, поэтому её дисперсия максимальна.
    """
    table = {
        # маркер:            (h_L, h_V, дисперсия шума)
        "ad_frequency":      (0.0, 1.0, 0.30),
        "hiring":            (0.0, 0.8, 0.45),
        "branch_count":      (0.3, 0.7, 0.25),
        "rate_aggression":   (-0.5, 0.2, 0.80),
        "inflow_to_us":      (-0.6, -0.4, 0.35),
        "promo_share":       (0.0, 0.6, 0.50),
    }
    H: List[List[float]] = []
    R: List[float] = []
    for ch in channels:
        h_l, h_v, r = table.get(ch, (0.0, 0.5, 1.0))
        H.append([h_l, h_v])
        R.append(r)
    return H, R


__all__ = ["LiquidityFilter", "BreakEstimate", "break_probability",
           "marker_matrix", "VOLUME_INERTIA", "MIN_OBSERVATIONS"]
