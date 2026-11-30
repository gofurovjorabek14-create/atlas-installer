# -*- coding: utf-8 -*-
"""Поведенческие признаки платежей — то, чего нет ни в одном бюро.

Бюро видит факт просрочки. Здесь считается то, что происходит ДО неё: как
именно человек платит, пока формально всё в порядке. Дробление планового
платежа, переход из режима переплаты в режим ровно-плана, привязка платежа ко
дню поступления денег — всё это меняется за один-два месяца до первой
просрочки и не отражается нигде во внешних источниках.

ГЛАВНОЕ ПРАВИЛО МОДУЛЯ: признак, который не из чего посчитать, равен ``None``,
а не нулю. Ноль дроблений — это наблюдение «платит целиком»; отсутствие
истории — не наблюдение вовсе. Заполнение нулями создаёт у каждого нового
клиента признаки идеального плательщика, и модель уверенно выучивает, что
новизна — это хорошо.

Каждый признак объявляет свой ``min_payments``; при нехватке — ``None``.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import PaymentRecord

#: минимум платежей для признаков-долей
MIN_PAYMENTS = 6

#: минимум платежей для признаков, сравнивающих два окна
MIN_FOR_WINDOWS = 9

#: допуск, в пределах которого платёж считается равным плановому
PLAN_TOLERANCE = 0.02

#: сколько дней от даты платежа считается «одним платежом частями»
SPLIT_WINDOW_DAYS = 5


@dataclass
class Behavior:
    """Поведенческий профиль договора. ``None`` — признак не читается."""

    loan_id: str = ""
    n_payments: int = 0
    months_observed: int = 0
    split_ratio: Optional[float] = None
    min_pay_switch: Optional[bool] = None
    overpay_ratio: Optional[float] = None
    late_ratio: Optional[float] = None
    pay_hour_entropy: Optional[float] = None
    channel_drift: Optional[float] = None
    lag_from_due: Optional[float] = None
    amount_cv: Optional[float] = None
    readable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["readable"] = self.readable
        return d

    def as_scoring_features(self):
        """Перевести в ``groundtruth.BehaviorFeatures`` для латентного долга."""
        from ..groundtruth.scoring import BehaviorFeatures
        return BehaviorFeatures(months_observed=self.months_observed,
                                split_ratio=self.split_ratio,
                                min_pay_switch=self.min_pay_switch,
                                lag_from_inflow=self.lag_from_due,
                                pay_hour_entropy=self.pay_hour_entropy,
                                channel_drift=self.channel_drift)


def _entropy(counts: Dict[Any, int]) -> float:
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    return -sum((c / total) * math.log(c / total) for c in counts.values() if c > 0)


def _js_divergence(a: Dict[str, int], b: Dict[str, int]) -> float:
    """Расхождение Йенсена–Шеннона между двумя распределениями каналов.

    Симметрично и ограничено сверху ``ln 2`` — в отличие от KL, которая
    обращается в бесконечность, стоит появиться каналу, которого не было в
    первом окне. Для платёжных каналов такое происходит постоянно.
    """
    keys = set(a) | set(b)
    na, nb = sum(a.values()) or 1, sum(b.values()) or 1
    out = 0.0
    for k in keys:
        p, q = a.get(k, 0) / na, b.get(k, 0) / nb
        m = (p + q) / 2.0
        if p > 0:
            out += 0.5 * p * math.log(p / m)
        if q > 0:
            out += 0.5 * q * math.log(q / m)
    return out


def compute(loan_id: str, payments: Sequence[PaymentRecord]) -> Behavior:
    """Посчитать поведенческий профиль по платежам одного договора."""
    ps = sorted([p for p in payments if p.paid_at],
                key=lambda p: p.paid_at)  # type: ignore[arg-type]
    b = Behavior(loan_id=loan_id, n_payments=len(ps))
    if not ps:
        return b

    first, last = ps[0].paid_at, ps[-1].paid_at
    b.months_observed = max(0, (last.year - first.year) * 12
                            + (last.month - first.month))
    if len(ps) < MIN_PAYMENTS:
        return b                     # признаки не считаются, всё остаётся None
    b.readable = True

    # --- дробление: несколько платежей в узком окне вместо одного ---------
    groups: List[List[PaymentRecord]] = []
    for p in ps:
        if groups and (p.paid_at - groups[-1][-1].paid_at).days <= SPLIT_WINDOW_DAYS:
            groups[-1].append(p)
        else:
            groups.append([p])
    b.split_ratio = sum(1 for g in groups if len(g) > 1) / max(1, len(groups))

    # --- отношение к плану ------------------------------------------------
    planned = [(p.amount, p.planned_amount) for p in ps
               if p.amount is not None and p.planned_amount]
    if planned:
        ratios = [a / pl for a, pl in planned if pl]
        b.overpay_ratio = sum(1 for r in ratios if r > 1.0 + PLAN_TOLERANCE) / len(ratios)
        if len(ratios) >= MIN_FOR_WINDOWS:
            half = len(ratios) // 2
            early = ratios[:half]
            late = ratios[half:]
            was_over = sum(1 for r in early if r > 1.0 + PLAN_TOLERANCE) / len(early)
            now_exact = sum(1 for r in late
                            if abs(r - 1.0) <= PLAN_TOLERANCE) / len(late)
            b.min_pay_switch = bool(was_over >= 0.3 and now_exact >= 0.7)

    # --- просрочка платежа относительно срока -----------------------------
    lags = [(p.paid_at - p.due_date).days for p in ps if p.due_date]
    if lags:
        b.lag_from_due = statistics.median(lags)
        b.late_ratio = sum(1 for x in lags if x > 0) / len(lags)

    # --- час платежа -------------------------------------------------------
    hours = [p.hour for p in ps if p.hour is not None]
    if len(hours) >= MIN_PAYMENTS:
        counts: Dict[int, int] = {}
        for h in hours:
            counts[h] = counts.get(h, 0) + 1
        b.pay_hour_entropy = _entropy(counts)

    # --- дрейф канала ------------------------------------------------------
    chans = [p.channel for p in ps if p.channel]
    if len(chans) >= MIN_FOR_WINDOWS:
        half = len(chans) // 2
        a: Dict[str, int] = {}
        c: Dict[str, int] = {}
        for x in chans[:half]:
            a[x] = a.get(x, 0) + 1
        for x in chans[half:]:
            c[x] = c.get(x, 0) + 1
        b.channel_drift = _js_divergence(a, c)

    # --- разброс сумм ------------------------------------------------------
    amounts = [p.amount for p in ps if p.amount is not None]
    if len(amounts) >= MIN_PAYMENTS:
        m = statistics.fmean(amounts)
        if m > 0:
            b.amount_cv = statistics.pstdev(amounts) / m
    return b


def compute_all(payments_by_loan: Dict[str, List[PaymentRecord]]
                ) -> Dict[str, Behavior]:
    """Профили по всем договорам склейки."""
    return {lid: compute(lid, ps) for lid, ps in sorted(payments_by_loan.items())}


@dataclass(frozen=True)
class CoverageReport:
    """Насколько вообще читаемы поведенческие признаки на этом портфеле."""

    n_loans: int
    n_readable: int
    per_feature: Dict[str, float]
    note: str = ""

    @property
    def readable_share(self) -> float:
        return self.n_readable / max(1, self.n_loans)

    def to_dict(self) -> Dict[str, Any]:
        return {"n_loans": self.n_loans, "n_readable": self.n_readable,
                "readable_share": round(self.readable_share, 4),
                "per_feature": {k: round(v, 4)
                                for k, v in sorted(self.per_feature.items())},
                "note": self.note}


def coverage(profiles: Dict[str, Behavior]) -> CoverageReport:
    """Доля договоров, где каждый признак вообще посчитался.

    Отчёт обязателен перед обучением: признак, читаемый у 4% портфеля, в модели
    выглядит как слабый предиктор, а на деле просто отсутствует. Разница
    решающая — во втором случае чинить нужно выгрузку, а не модель.
    """
    feats = ("split_ratio", "min_pay_switch", "overpay_ratio", "late_ratio",
             "pay_hour_entropy", "channel_drift", "lag_from_due", "amount_cv")
    n = len(profiles)
    per = {f: (sum(1 for b in profiles.values() if getattr(b, f) is not None)
               / max(1, n)) for f in feats}
    readable = sum(1 for b in profiles.values() if b.readable)
    weak = [f for f, v in per.items() if v < 0.2]
    note = ("признаки почти не читаются: %s — проверять выгрузку, а не модель"
            % ", ".join(sorted(weak))) if weak else ""
    return CoverageReport(n, readable, per, note)


__all__ = ["Behavior", "compute", "compute_all", "CoverageReport", "coverage",
           "MIN_PAYMENTS", "MIN_FOR_WINDOWS"]
