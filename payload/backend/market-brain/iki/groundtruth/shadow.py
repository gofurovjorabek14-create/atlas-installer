# -*- coding: utf-8 -*-
"""Теневой доход: сколько заёмщик зарабатывает на самом деле.

В Узбекистане значительная часть доходов не проходит через официальную
отчётность. Заявленный доход поэтому не измерение, а утверждение: у наёмного
работника он занижен на неофициальную часть, у торговца — заявлен произвольно,
у фермера — сезонный и не выражен помесячно.

Наивные крайности одинаково вредны. Верить заявленному — выдавать займы под
несуществующий доход. Не верить вовсе — отказывать половине рынка, который
платит исправно. Нужна ОЦЕНКА с интервалом.

Метод: доход восстанавливается по наблюдаемому поведению — регулярности
платежей, их размеру относительно заявленного, устойчивости к сезону — с
поправкой на занятость. Коэффициенты калибруются на подвыборке, где доход
подтверждаем (зарплатные проекты, госслужащие): для них известны и заявленный,
и фактический, и отношение переносится на схожие по поведению сегменты.

ИНВАРИАНТ: оценка теневого дохода НИКОГДА не повышает одобряемую сумму сверх
подтверждаемой без явного признака ``inferred``. Скрытый доход — основание
считать риск ниже, а не выдать больше вслепую.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: типы занятости и стартовая доля теневой части (Stage 0, до калибровки).
#: Числа — не измерение, а признание порядка величины: у бюджетника теневой
#: части почти нет, у рыночного торговца она основная.
EMPLOYMENT_SHADOW_PRIOR: Dict[str, Tuple[float, float]] = {
    # тип: (среднее отношение теневого к заявленному, СКО)
    "budget": (0.05, 0.05),        # госслужащий, бюджетник
    "payroll": (0.15, 0.10),       # зарплатный проект
    "private": (0.45, 0.25),       # частный найм
    "trade": (1.20, 0.60),         # торговля на рынке
    "farm": (0.80, 0.50),          # фермер, сезонный
    "migrant": (0.60, 0.35),       # доход из переводов
    "unknown": (0.40, 0.40),       # не установлено — широкий интервал
}

#: минимум месяцев платёжной истории для поведенческой поправки
MIN_MONTHS = 6

#: предел, выше которого оценка не поднимается ни при каком поведении:
#: восстановленный доход, вчетверо превышающий заявленный, — это не оценка,
#: а фантазия, и такие случаи должны идти к человеку, а не в модель
MAX_MULTIPLIER = 4.0


@dataclass(frozen=True)
class ShadowIncome:
    """Оценка реального дохода: точка, интервал и признак происхождения."""

    declared: float
    estimated: float
    lo: float
    hi: float
    multiplier: float
    employment: str
    inferred: bool                 # оценка выведена, а не подтверждена
    n_months: int
    note: str = ""

    @property
    def credibility(self) -> float:
        """Во что верить при расчёте ПДН: доля заявленного, подтверждаемая.

        Это НЕ множитель дохода вверх. Чем шире интервал, тем ниже
        достоверность, и тем строже получится ПДН — оценка теневого дохода
        снижает риск-оценку, но не увеличивает лимит автоматически.
        """
        if self.declared <= 0:
            return 0.0
        width = max(self.hi - self.lo, 1e-9)
        rel = width / max(self.estimated, 1e-9)
        return max(0.3, min(1.0, 1.0 / (1.0 + rel)))

    def to_dict(self) -> Dict[str, Any]:
        return {"declared": round(self.declared, 2),
                "estimated": round(self.estimated, 2),
                "interval": [round(self.lo, 2), round(self.hi, 2)],
                "multiplier": round(self.multiplier, 4),
                "employment": self.employment, "inferred": self.inferred,
                "n_months": self.n_months,
                "credibility": round(self.credibility, 4), "note": self.note}


@dataclass(frozen=True)
class PaymentBehavior:
    """Наблюдаемое платёжное поведение для восстановления дохода."""

    n_months: int = 0
    payments: Sequence[float] = ()          # фактические платежи по месяцам
    on_time_ratio: Optional[float] = None   # доля платежей в срок
    seasonal_dips: int = 0                  # число месяцев с провалом
    prepayments: int = 0                    # число досрочных погашений

    def capacity_signal(self) -> Optional[float]:
        """Сигнал платёжеспособности: устойчивость + запас. ``None`` — не читается.

        Считается по коэффициенту вариации платежей: ровные платежи с
        досрочными погашениями означают запас сверх заявленного, рваные с
        провалами — его отсутствие.
        """
        if self.n_months < MIN_MONTHS or len(self.payments) < MIN_MONTHS:
            return None
        vals = [float(p) for p in self.payments if p is not None]
        if len(vals) < MIN_MONTHS:
            return None
        mean = statistics.fmean(vals)
        if mean <= 0:
            return None
        cv = statistics.pstdev(vals) / mean
        signal = (1.0 - min(1.0, cv))                    # ровность
        signal += 0.15 * min(3, self.prepayments)        # запас
        signal -= 0.20 * min(3, self.seasonal_dips)      # провалы
        if self.on_time_ratio is not None:
            signal += 0.3 * (self.on_time_ratio - 0.8)
        return max(-1.0, min(1.5, signal))


def estimate_income(*, declared: float, employment: str,
                    behavior: Optional[PaymentBehavior] = None,
                    calibration: Optional[Dict[str, Tuple[float, float]]] = None
                    ) -> ShadowIncome:
    """Восстановить реальный доход по заявленному, занятости и поведению.

    Без поведенческой истории возвращается приор занятости с ШИРОКИМ
    интервалом и ``inferred=True``. Это честная позиция «мы не знаем, но знаем
    порядок», а не отказ и не выдуманная точность.
    """
    table = dict(EMPLOYMENT_SHADOW_PRIOR)
    if calibration:
        table.update(calibration)
    emp = employment if employment in table else "unknown"
    prior_mean, prior_sd = table[emp]

    sig = behavior.capacity_signal() if behavior is not None else None
    n_months = behavior.n_months if behavior is not None else 0

    if sig is None:
        mult = 1.0 + prior_mean
        lo = 1.0 + max(0.0, prior_mean - 2.0 * prior_sd)
        hi = 1.0 + prior_mean + 2.0 * prior_sd
        note = ("истории платежей нет (%d мес.) — оценка из приора занятости "
                "«%s» с широким интервалом" % (n_months, emp))
        inferred = True
    else:
        # поведение сдвигает приор: ровные платежи с запасом → выше теневая
        # часть; провалы → ниже. Сдвиг ограничен приорным СКО, чтобы поведение
        # не переписывало занятость целиком.
        shift = prior_sd * sig
        adj = max(0.0, prior_mean + shift)
        mult = 1.0 + adj
        spread = prior_sd * (1.0 - 0.4 * min(1.0, n_months / 24.0))
        lo = 1.0 + max(0.0, adj - 2.0 * spread)
        hi = 1.0 + adj + 2.0 * spread
        note = ("оценка по %d мес. платежей, занятость «%s»" % (n_months, emp))
        inferred = True

    mult = min(mult, MAX_MULTIPLIER)
    hi = min(hi, MAX_MULTIPLIER)
    lo = min(lo, mult)
    return ShadowIncome(declared=declared, estimated=declared * mult,
                        lo=declared * lo, hi=declared * hi, multiplier=mult,
                        employment=emp, inferred=inferred, n_months=n_months,
                        note=note)


def calibrate_on_verified(rows: Sequence[Dict[str, Any]]
                          ) -> Dict[str, Tuple[float, float]]:
    """Откалибровать приоры на подвыборке с ПОДТВЕРЖДЁННЫМ доходом.

    ``rows``: ``{"employment":.., "declared":.., "verified":..}`` — записи, где
    фактический доход известен (зарплатные проекты, справки при
    рефинансировании). Сегменты с числом наблюдений меньше пяти не
    калибруются: приор надёжнее оценки по трём точкам.
    """
    buckets: Dict[str, List[float]] = {}
    for r in rows:
        d = float(r.get("declared", 0.0))
        v = float(r.get("verified", 0.0))
        if d <= 0 or v <= 0:
            continue
        buckets.setdefault(str(r.get("employment", "unknown")), []).append(v / d - 1.0)
    out: Dict[str, Tuple[float, float]] = {}
    for emp, vals in sorted(buckets.items()):
        if len(vals) < 5:
            continue
        out[emp] = (statistics.fmean(vals),
                    max(statistics.pstdev(vals), 0.05) if len(vals) > 1 else 0.2)
    return out


__all__ = ["ShadowIncome", "PaymentBehavior", "estimate_income",
           "calibrate_on_verified", "EMPLOYMENT_SHADOW_PRIOR", "MIN_MONTHS",
           "MAX_MULTIPLIER"]
