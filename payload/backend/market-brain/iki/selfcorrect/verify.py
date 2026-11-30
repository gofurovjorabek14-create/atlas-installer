# -*- coding: utf-8 -*-
"""Сверка прогноза с фактом. Факт берётся отдельно и не знает про прогноз.

==========================================================================
ГЛАВНОЕ ПРАВИЛО СВЕРКИ
==========================================================================

Тот, кто добывает факт, не должен знать прогноза. Это не формальность:
получив прогноз, любой добытчик — человек или код — сможет, пусть без злого
умысла, подстроить ответ под него через выбор источника, округление или
границу периода. Платформа уже держит это правило в
:mod:`iki.learning.validator`, и здесь оно то же самое.

Поэтому сюда факт приходит ГОТОВЫМ ЧИСЛОМ. Функции сверки не умеют его
добывать — они умеют только сравнивать.

==========================================================================
ФАКТ БЕРЁТСЯ ТАКИМ, КАКИМ БЫЛ ИЗВЕСТЕН
==========================================================================

Официальная статистика правится задним числом. Если сверять прогноз с
последней, уже пересмотренной цифрой, точность получится выше настоящей: мы
сравним обещание с тем знанием, которого на момент проверки не существовало.

Отсюда обязательное поле ``known_at`` у факта и отказ сверять фактом, который
стал известен позже, чем мы проверяем.

==========================================================================
ПОПАДАНИЕ В ИНТЕРВАЛ ВАЖНЕЕ ТОЧНОСТИ ТОЧКИ
==========================================================================

Прогноз «112» при факте 120 промахнулся на 7%. Тот же прогноз с честными
границами «от 100 до 125» — попал. Это разные результаты, и первый сам по себе
ничего не говорит: точечная оценка почти никогда не совпадает.

Поэтому здесь считаются обе величины, и калибровка интервалов — доля
попаданий против заявленной вероятности — важнее средней ошибки. Модель,
попадающая в свой интервал в 80% случаев при заявленных 80%, честна, даже если
её точка всегда чуть мимо.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .snapshot import KIND_CRISIS, Snapshot


class FactFromTheFuture(ValueError):
    """Факт стал известен позже момента проверки — сверять им нельзя."""


@dataclass
class Fact:
    """Наблюдённое значение с меткой, когда оно стало известно."""

    subject: str
    value: float
    #: к какому моменту относится
    occurred_at: float
    #: когда стало известно. Без этой метки нельзя отличить настоящую точность
    #: от точности, полученной задним числом на пересмотренных данных
    known_at: float
    source_ref: str = ""

    def __post_init__(self) -> None:
        if not self.source_ref:
            raise ValueError(f"факт по «{self.subject}» без источника")
        if self.known_at < self.occurred_at:
            raise ValueError("известно раньше, чем произошло")


@dataclass
class Verdict:
    """Итог сверки одного прогноза с одним фактом."""

    snapshot_id: str
    kind: str
    subject: str
    predicted: float
    actual: float
    error: float = 0.0
    abs_pct_error: Optional[float] = None
    in_interval: bool = False
    #: ``попал`` | ``мимо`` | ``сверить нечем``
    outcome: str = "сверить нечем"
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"snapshot_id": self.snapshot_id, "вид": self.kind,
                "предмет": self.subject, "прогноз": self.predicted,
                "факт": self.actual, "ошибка": round(self.error, 6),
                "ошибка, %": (round(self.abs_pct_error, 2)
                              if self.abs_pct_error is not None else None),
                "в интервал попал": self.in_interval,
                "итог": self.outcome, "примечание": self.note}


def verify(snap: Snapshot, fact: Fact, *, at: Optional[float] = None) -> Verdict:
    """Сверить один срез с одним фактом.

    Args:
        snap: зафиксированный прогноз.
        fact: наблюдённое значение с меткой «когда стало известно».
        at: момент проверки; по умолчанию — момент, когда факт стал известен.

    Returns:
        :class:`Verdict`.

    Raises:
        FactFromTheFuture: факт стал известен позже проверки.
    """
    moment = fact.known_at if at is None else at
    v = Verdict(snapshot_id=snap.snapshot_id or snap.fingerprint(),
                kind=snap.kind, subject=snap.subject,
                predicted=snap.point, actual=fact.value)

    if snap.tampered:
        v.note = ("срез правился после записи: отпечаток не сходится с "
                  "содержимым — сверять таким прогнозом нельзя")
        return v
    if fact.known_at > moment:
        raise FactFromTheFuture(
            f"факт по «{fact.subject}» стал известен позже момента проверки")
    if fact.occurred_at < snap.horizon_at - 1e-9:
        v.note = ("факт относится к моменту РАНЬШЕ горизонта прогноза — это "
                  "другой период, сверять им нельзя")
        return v

    v.error = fact.value - snap.point
    if abs(snap.point) > 1e-12:
        v.abs_pct_error = abs(v.error) / abs(snap.point) * 100.0
    v.in_interval = snap.low - 1e-12 <= fact.value <= snap.high + 1e-12
    v.outcome = "попал" if v.in_interval else "мимо"
    v.note = (f"обещали {snap.point:.4f} в границах "
              f"[{snap.low:.4f}..{snap.high:.4f}], факт {fact.value:.4f}")
    return v


@dataclass
class Calibration:
    """Насколько модель честна в своей уверенности."""

    n: int = 0
    hits: int = 0
    stated: float = 0.0
    mape: Optional[float] = None
    #: систематический сдвиг: в среднем завышаем или занижаем
    bias: Optional[float] = None

    @property
    def observed(self) -> float:
        return (self.hits / self.n) if self.n else 0.0

    @property
    def overconfident(self) -> bool:
        """Обещали попадать чаще, чем попадаем."""
        return self.n > 0 and self.observed < self.stated - 0.05

    def to_dict(self) -> Dict[str, Any]:
        return {"сверок": self.n, "попаданий": self.hits,
                "заявленная вероятность": round(self.stated, 3),
                "фактическая доля попаданий": round(self.observed, 3),
                "самоуверенность": self.overconfident,
                "средняя ошибка, %": (round(self.mape, 2)
                                      if self.mape is not None else None),
                "систематический сдвиг": (round(self.bias, 6)
                                          if self.bias is not None else None)}


def calibration(verdicts: Sequence[Verdict],
                snapshots: Sequence[Snapshot]) -> Calibration:
    """Свести сверки в оценку честности модели.

    Калибровка важнее средней ошибки: модель, попадающая в свой интервал ровно
    так часто, как обещала, честна — даже если точка всегда чуть мимо. Модель
    с прекрасной точкой и узкими интервалами, в которые она не попадает,
    обманывает, и по средней ошибке этого не видно.
    """
    real = [v for v in verdicts if v.outcome in ("попал", "мимо")]
    c = Calibration(n=len(real), hits=sum(1 for v in real if v.in_interval))
    if not real:
        return c
    by_id = {s.snapshot_id or s.fingerprint(): s for s in snapshots}
    stated = [by_id[v.snapshot_id].stated_probability
              for v in real if v.snapshot_id in by_id]
    c.stated = (sum(stated) / len(stated)) if stated else 0.0
    errs = [v.abs_pct_error for v in real if v.abs_pct_error is not None]
    if errs:
        c.mape = sum(errs) / len(errs)
    c.bias = sum(v.error for v in real) / len(real)
    return c


__all__ = ["Fact", "Verdict", "Calibration", "verify", "calibration",
           "FactFromTheFuture"]
