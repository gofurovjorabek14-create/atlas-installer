# -*- coding: utf-8 -*-
"""Эхо общего контрагента: оценка чужого спроса вычитанием своего.

Метод строго вычитательный и потому законный: мы НЕ спрашиваем поставщика о
третьих лицах — это склонение его к нарушению обязательств. Мы наблюдаем
собственные метрики отношений с ним (срок исполнения наших заявок, доступность
слотов) и вычитаем собственный вклад.

Теория очередей даёт связь загрузки и срока исполнения:

    T ≈ T0 / (1 − U),   U = (Q_our + Q_others) / C

откуда при известных T0 и C:

    Q_others ≈ C · (1 − T0/T) − Q_our

C и T0 известны плохо — это оценки, а не измерения. Поэтому наружу выдаётся
НАПРАВЛЕНИЕ И ТЕМП изменения, а не уровень: производная устойчива к общей
ошибке масштаба, уровень — нет. И статус всегда ``candidate``: эхо
подтверждает прямой канал, но не заменяет его.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: минимум точек для оценки тренда. Три точки дают наклон и не дают понять,
#: наклон это или шум.
MIN_ECHO_POINTS = 6


@dataclass(frozen=True)
class EchoSignal:
    """Косвенный сигнал о чужом спросе у общего контрагента."""

    known: bool
    direction: int              # +1 чужой спрос растёт, −1 падает, 0 нет движения
    slope: float                # темп, в единицах оценённого объёма за период
    confidence: float           # 0..1, из отношения наклона к его разбросу
    n_points: int
    status: str = "candidate"   # эхо НИКОГДА не бывает самостоятельным знанием
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"known": self.known, "direction": self.direction,
                "slope": round(self.slope, 6),
                "confidence": round(self.confidence, 4),
                "n_points": self.n_points, "status": self.status,
                "note": self.note}

    @classmethod
    def insufficient(cls, n: int, note: str) -> "EchoSignal":
        return cls(False, 0, 0.0, 0.0, n, "candidate", note)


def _theil_sen(xs: Sequence[float], ys: Sequence[float]) -> Tuple[float, float]:
    """Робастная оценка наклона: медиана попарных наклонов + её разброс.

    МНК здесь непригоден: одна аномальная неделя у поставщика (авария, праздник)
    утащила бы наклон целиком, а таких недель в году несколько.
    """
    slopes: List[float] = []
    n = len(xs)
    for i in range(n):
        for j in range(i + 1, n):
            dx = xs[j] - xs[i]
            if abs(dx) > 1e-12:
                slopes.append((ys[j] - ys[i]) / dx)
    if not slopes:
        return 0.0, 0.0
    med = statistics.median(slopes)
    spread = statistics.pstdev(slopes) if len(slopes) > 1 else 0.0
    return med, spread


def deconvolve_shared_supplier(lead_times: Sequence[float],
                               our_volume: Sequence[float],
                               *, capacity_prior: float, t0_prior: float
                               ) -> EchoSignal:
    """Оценить движение чужого спроса у общего контрагента.

    Args:
        lead_times: наши сроки исполнения по периодам (наблюдаемо).
        our_volume: наш объём заявок по тем же периодам (известно точно).
        capacity_prior: оценка пропускной способности контрагента.
        t0_prior: срок исполнения при пустой очереди.

    Returns:
        Сигнал направления и темпа. ``known=False`` — данных не хватило либо
        сроки не превышают ``t0`` (очереди нет, эхо не читается).
    """
    n = min(len(lead_times), len(our_volume))
    if n < MIN_ECHO_POINTS:
        return EchoSignal.insufficient(
            n, "наблюдений %d < %d: эхо не читается" % (n, MIN_ECHO_POINTS))
    if capacity_prior <= 0.0 or t0_prior <= 0.0:
        return EchoSignal.insufficient(n, "оценки ёмкости и базового срока не заданы")

    xs: List[float] = []
    others: List[float] = []
    for i in range(n):
        t = float(lead_times[i])
        if t <= t0_prior:
            continue                    # очереди нет: загрузка не читается
        u = 1.0 - t0_prior / t
        others.append(capacity_prior * u - float(our_volume[i]))
        xs.append(float(i))
    if len(others) < MIN_ECHO_POINTS:
        return EchoSignal.insufficient(
            len(others), "периодов с непустой очередью недостаточно")

    slope, spread = _theil_sen(xs, others)
    conf = 0.0
    if spread > 1e-12:
        conf = min(1.0, abs(slope) / (spread + 1e-12))
    elif abs(slope) > 1e-12:
        conf = 1.0
    direction = 0
    if abs(slope) > 1e-9:
        direction = 1 if slope > 0 else -1
    return EchoSignal(known=True, direction=direction, slope=slope,
                      confidence=conf, n_points=len(others),
                      note="вычитательная оценка: наблюдались только свои "
                           "сроки и свой объём")


def echo_to_channel_value(sig: EchoSignal) -> Optional[float]:
    """Перевести эхо в значение канала ``supplier_lead_time`` для композита.

    Рост чужого спроса у общего контрагента — признак РАСШИРЕНИЯ конкурента,
    падение — сжатия. Возвращает None, когда сигнал не читается: канал тогда
    просто отсутствует, а не равен нулю.
    """
    if not sig.known or sig.direction == 0:
        return None
    return -float(sig.direction) * sig.confidence


__all__ = ["EchoSignal", "deconvolve_shared_supplier", "echo_to_channel_value",
           "MIN_ECHO_POINTS"]
