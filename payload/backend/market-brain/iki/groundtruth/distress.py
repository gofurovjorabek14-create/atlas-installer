# -*- coding: utf-8 -*-
"""Индекс операционного сжатия конкурента: разладка + композит.

Важен не уровень, а СЛОМ ТРЕНДА. Фирма может годами держать мало рекламы —
это её норма. Значение имеет момент, когда она перестала делать то, что делала.
Поэтому по каждому ряду работает CUSUM — накопительная сумма отклонений вниз,
которая срабатывает на устойчивом сдвиге и не срабатывает на одиночном выбросе.

Композит собирается из независимых по природе каналов. Веса до накопления
подтверждённых эпизодов — равные: обучать веса не на чем, а придуманные веса
неотличимы от мнения. Пока эпизодов меньше порога, композит имеет статус
``candidate`` и в действия не идёт (инвариант «кандидат ≠ знание»).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .schema import Series

#: порог CUSUM: во сколько сигм должен накопиться сдвиг вниз
CUSUM_THRESHOLD = 3.0

#: «мёртвая зона» CUSUM: сдвиги мельче половины сигмы не накапливаются вовсе,
#: иначе статистика уползает от обычного шума
CUSUM_SLACK = 0.5

#: сколько подтверждённых эпизодов нужно, чтобы веса каналов перестали быть
#: равными. Меньше — подгонка под единичные случаи.
MIN_EPISODES_FOR_WEIGHTS = 20

#: минимум каналов, ниже которого композит не выпускается: один канал,
#: сколь угодно яркий, — это одна причина, а не картина
MIN_CHANNELS = 3

#: каналы, где сжатие означает падение значения, и где — рост
_DOWN_IS_DISTRESS = frozenset({"ad_frequency", "promo_share", "hiring",
                               "branch_count", "reviews_rate"})
_UP_IS_DISTRESS = frozenset({"rate_aggression", "inflow_to_us",
                             "supplier_lead_time"})


@dataclass(frozen=True)
class ChangePoint:
    """Результат детектора разладки по одному ряду."""

    channel: str
    fired: bool
    at_index: int
    statistic: float
    direction: int          # -1 сжатие, +1 расширение, 0 нет

    def to_dict(self) -> Dict[str, Any]:
        return {"channel": self.channel, "fired": self.fired,
                "at_index": self.at_index,
                "statistic": round(self.statistic, 4),
                "direction": self.direction}


#: сколько первых точек ряда образуют базовый период — «как у него обычно».
#: Нормализация по ВСЕМУ ряду здесь неверна: включив падение в расчёт среднего,
#: мы занижаем базу и тем самым прячем само падение — оно перестаёт выглядеть
#: отклонением. База считается по началу ряда, слом ищется относительно неё.
BASELINE_POINTS = 4


def cusum(series: Series, threshold: float = CUSUM_THRESHOLD,
          slack: float = CUSUM_SLACK,
          baseline_points: int = BASELINE_POINTS) -> ChangePoint:
    """Двусторонний CUSUM по отклонениям от БАЗОВОГО периода ряда.

    ``S_hi = max(0, S_hi + z − slack)``, ``S_lo = max(0, S_lo − z − slack)``.
    Срабатывает первое из двух, что перевалило порог. Возвращает индекс
    срабатывания — момент, а не только факт: «упало» без «когда» не даёт
    сопоставить сигнал с событием рынка.
    """
    import statistics as _st
    base = series.raw[:max(2, min(baseline_points, len(series.raw)))]
    mu = _st.fmean(base)
    sd = _st.pstdev(base)
    if sd < 1e-9:
        # база-константа: масштабом берём разброс всего ряда, иначе любое
        # последующее движение обращается в бесконечность сигм
        sd = series.sd if series.sd > 1e-9 else 1.0
    zs = [(v - mu) / sd for v in series.raw]

    s_hi = s_lo = 0.0
    peak = 0.0
    for i, z in enumerate(zs):
        s_hi = max(0.0, s_hi + z - slack)
        s_lo = max(0.0, s_lo - z - slack)
        peak = max(peak, s_hi, s_lo)
        if s_lo >= threshold:
            return ChangePoint(series.channel, True, i, s_lo, -1)
        if s_hi >= threshold:
            return ChangePoint(series.channel, True, i, s_hi, +1)
    return ChangePoint(series.channel, False, -1, peak, 0)


def _distress_direction(channel: str) -> int:
    if channel in _DOWN_IS_DISTRESS:
        return -1
    if channel in _UP_IS_DISTRESS:
        return +1
    return 0


@dataclass(frozen=True)
class DistressIndex:
    """Композитный индекс сжатия.

    ``status='candidate'`` — сигнал есть, но в действия он не идёт: либо весов
    нет (мало эпизодов), либо каналов меньше порога. ``'actionable'`` —
    подтверждён и весами, и шириной покрытия.
    """

    subject_id: str
    value: float
    status: str                        # insufficient | candidate | actionable
    fired_channels: List[str]
    per_channel: Dict[str, float]
    n_channels: int
    n_episodes: int
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"subject_id": self.subject_id, "value": round(self.value, 4),
                "status": self.status, "fired_channels": list(self.fired_channels),
                "per_channel": {k: round(v, 4)
                                for k, v in sorted(self.per_channel.items())},
                "n_channels": self.n_channels, "n_episodes": self.n_episodes,
                "note": self.note}


def distress_index(series_by_channel: Dict[str, Optional[Series]],
                   *, weights: Optional[Dict[str, float]] = None,
                   n_episodes: int = 0,
                   echo_channels: Sequence[str] = ()) -> DistressIndex:
    """Собрать индекс сжатия из рядов.

    ``echo_channels`` — каналы, полученные косвенным выводом (эхо общего
    контрагента). Они НЕ могут в одиночку поднять индекс до actionable: их
    статус — подтверждающий, а не порождающий.
    """
    usable = {ch: s for ch, s in series_by_channel.items() if s is not None}
    if len(usable) < MIN_CHANNELS:
        return DistressIndex("", 0.0, "insufficient", [], {}, len(usable),
                             n_episodes,
                             "каналов %d < %d: композит не собирается"
                             % (len(usable), MIN_CHANNELS))

    subject = next(iter(usable.values())).subject_id
    per: Dict[str, float] = {}
    fired: List[str] = []
    for ch, s in sorted(usable.items()):
        cp = cusum(s)
        want = _distress_direction(ch)
        # сила сигнала = насколько статистика перевалила порог, срезано в [0,1]
        strength = min(1.0, cp.statistic / max(CUSUM_THRESHOLD, 1e-9))
        signed = strength if (cp.fired and cp.direction == want) else 0.0
        per[ch] = signed
        if signed > 0.0:
            fired.append(ch)

    w = dict(weights or {})
    if not w:
        w = {ch: 1.0 for ch in per}
    z = sum(w.get(ch, 0.0) for ch in per) or 1.0
    value = sum(per[ch] * w.get(ch, 0.0) for ch in per) / z

    only_echo = bool(fired) and set(fired).issubset(set(echo_channels))
    if not fired:
        return DistressIndex(subject, 0.0, "candidate", [], per, len(usable),
                             n_episodes,
                             "ни один канал не показал слома тренда")
    if n_episodes < MIN_EPISODES_FOR_WEIGHTS or only_echo:
        status = "candidate"
        note = ("эпизодов %d < %d: веса равные, сигнал не выпускается в действия"
                % (n_episodes, MIN_EPISODES_FOR_WEIGHTS))
        if only_echo:
            note = "сигнал держится только на косвенном эхе — требуется прямой канал"
    else:
        status = "actionable"
        note = ""
    return DistressIndex(subject, value, status, fired, per, len(usable),
                         n_episodes, note)


@dataclass
class WeightLearner:
    """Обучение весов каналов на ПОДТВЕРЖДЁННЫХ эпизодах.

    Эпизод — случай, где сжатие впоследствии подтвердилось наблюдаемым фактом
    (закрытие точки, уход из сегмента, зафиксированный переток). Логистическая
    регрессия на признаках-срабатываниях; пока эпизодов мало, веса остаются
    равными — это и есть отказ выдумывать.
    """

    channels: List[str]
    w: List[float] = field(default_factory=list)
    n_episodes: int = 0
    trained: bool = False

    def __post_init__(self) -> None:
        if not self.w:
            self.w = [0.0] * len(self.channels)

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[int],
            *, lr: float = 0.2, iters: int = 400, l2: float = 0.1) -> bool:
        self.n_episodes = len(y)
        if self.n_episodes < MIN_EPISODES_FOR_WEIGHTS:
            self.trained = False
            return False
        w = [0.0] * len(self.channels)
        b = 0.0
        for _ in range(iters):
            gw = [0.0] * len(w)
            gb = 0.0
            for xi, yi in zip(X, y):
                zt = b + sum(w[j] * xi[j] for j in range(len(w)))
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, zt))))
                err = p - yi
                for j in range(len(w)):
                    gw[j] += err * xi[j]
                gb += err
            n = max(1, len(y))
            for j in range(len(w)):
                w[j] -= lr * (gw[j] / n + l2 * w[j])
            b -= lr * gb / n
        # веса для композита неотрицательны: канал не может «уменьшать» сжатие
        self.w = [max(0.0, x) for x in w]
        self.trained = True
        return True

    def weights(self) -> Dict[str, float]:
        if not self.trained:
            return {}
        return {ch: self.w[i] for i, ch in enumerate(self.channels)}


__all__ = ["cusum", "ChangePoint", "distress_index", "DistressIndex",
           "WeightLearner", "CUSUM_THRESHOLD", "MIN_EPISODES_FOR_WEIGHTS",
           "MIN_CHANNELS"]
