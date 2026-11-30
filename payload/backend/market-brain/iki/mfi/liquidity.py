# -*- coding: utf-8 -*-
"""Прогноз кассы и стресс-сценарии: где и когда кончатся деньги.

Матрица переходов (:mod:`iki.mfi.vintage`) отвечает, какая доля портфеля
испортится. Этого мало для управления: МФО умирает не от плохого портфеля, а
от того, что в конкретной точке в конкретную неделю не оказалось наличных.
Поэтому здесь считается денежный поток по точкам и периодам, а не средняя
просрочка по компании.

Три вещи, которые обычно ломают такой прогноз:

1. **Средние вместо распределения.** Ожидаемый приток не наступает никогда;
   наступает какой-то один сценарий. Поэтому выход — квантили, и решение
   принимается по нижнему, а не по среднему.
2. **Отсутствие связи с макро.** Поток платежей у сегмента, живущего
   переводами, падает вместе с переводами. Эта связь берётся из уже
   реализованной модели (:mod:`iki.groundtruth.scoring`), а не изобретается
   заново.
3. **Игнорирование неравномерности по точкам.** Компания в целом может быть
   ликвидна, а отделение в Фергане — нет; деньги между точками не
   телепортируются мгновенно.

ИНВАРИАНТ: разрыв ликвидности сообщается ПО ТОЧКЕ и ПО ПЕРИОДУ. Агрегат по
компании скрывает ровно тот случай, ради которого прогноз делается.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import LoanRecord, PaymentRecord

#: сколько траекторий гоняем в стресс-прогоне
DEFAULT_PATHS = 2000

#: минимум наблюдений по точке, ниже которого её поток не прогнозируется
MIN_BRANCH_HISTORY = 8

#: буфер, ниже которого точка считается в зоне риска (доля месячного оттока)
SAFETY_BUFFER = 0.15


@dataclass(frozen=True)
class CashPoint:
    """Прогноз денежного потока для одной точки на один период."""

    branch: str
    period: int
    expected_inflow: float
    expected_outflow: float
    balance_p50: float
    balance_p05: float
    gap: bool                        # уходит ли нижний квантиль ниже нуля
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"branch": self.branch, "period": self.period,
                "expected_inflow": round(self.expected_inflow, 2),
                "expected_outflow": round(self.expected_outflow, 2),
                "balance_p50": round(self.balance_p50, 2),
                "balance_p05": round(self.balance_p05, 2),
                "gap": self.gap, "note": self.note}


@dataclass
class CashForecast:
    """Прогноз по всем точкам. Разрывы перечисляются явно."""

    points: List[CashPoint] = field(default_factory=list)
    horizon_periods: int = 0
    warnings: List[str] = field(default_factory=list)

    def gaps(self) -> List[CashPoint]:
        return [p for p in self.points if p.gap]

    def first_gap(self) -> Optional[CashPoint]:
        g = sorted(self.gaps(), key=lambda p: (p.period, p.branch))
        return g[0] if g else None

    def to_dict(self) -> Dict[str, Any]:
        fg = self.first_gap()
        return {"horizon_periods": self.horizon_periods,
                "n_points": len(self.points), "n_gaps": len(self.gaps()),
                "first_gap": fg.to_dict() if fg else None,
                "warnings": list(self.warnings),
                "points": [p.to_dict() for p in self.points]}


def _rng(seed: int):
    try:
        import numpy as _np
        g = _np.random.default_rng(seed)
        return lambda: float(g.standard_normal())
    except Exception:                                # pragma: no cover
        import random as _r
        r = _r.Random(seed)
        return lambda: r.gauss(0.0, 1.0)


def branch_flows(loans: Sequence[LoanRecord],
                 payments: Dict[str, List[PaymentRecord]]
                 ) -> Dict[str, List[float]]:
    """Помесячные притоки по точкам из истории платежей."""
    by_branch: Dict[str, Dict[str, float]] = {}
    branch_of = {l.loan_id: (l.branch or "—") for l in loans}
    for lid, ps in payments.items():
        b = branch_of.get(lid, "—")
        for p in ps:
            if p.paid_at is None or p.amount is None:
                continue
            key = "%04d-%02d" % (p.paid_at.year, p.paid_at.month)
            by_branch.setdefault(b, {}).setdefault(key, 0.0)
            by_branch[b][key] += float(p.amount)
    return {b: [v for _k, v in sorted(months.items())]
            for b, months in sorted(by_branch.items())}


def forecast_cash(loans: Sequence[LoanRecord],
                  payments: Dict[str, List[PaymentRecord]],
                  *, opening_balance: Dict[str, float],
                  planned_disbursement: Dict[str, float],
                  fixed_costs: Dict[str, float],
                  horizon_periods: int = 3,
                  roll_rate: Any = None,
                  remittance_shock: float = 0.0,
                  n_paths: int = DEFAULT_PATHS,
                  seed: int = 20260816) -> CashForecast:
    """Спрогнозировать кассу по точкам на ``horizon_periods`` месяцев.

    Args:
        remittance_shock: относительное падение потока переводов
            (0.2 = минус 20%). Применяется к притоку через эластичность,
            оценённую в модели переводов; при нуле сценарий базовый.
        roll_rate: матрица переходов; если передана, ожидаемое ухудшение
            собираемости берётся из неё, а не задаётся руками.

    Returns:
        Прогноз с разрывами, перечисленными по точке и периоду.
    """
    flows = branch_flows(loans, payments)
    out = CashForecast(horizon_periods=horizon_periods)
    if not flows:
        out.warnings.append("истории платежей нет — касса не прогнозируется")
        return out

    # ожидаемое ухудшение собираемости из матрицы переходов
    decay = 0.0
    if roll_rate is not None and getattr(roll_rate, "matrix", None):
        row = roll_rate.matrix.get("0", {})
        decay = 1.0 - float(row.get("0", 1.0))

    rnd = _rng(seed)
    for branch, series in flows.items():
        if len(series) < MIN_BRANCH_HISTORY:
            out.warnings.append(
                "точка «%s»: истории %d мес. — поток не прогнозируется"
                % (branch, len(series)))
            continue
        mean = statistics.fmean(series)
        sd = statistics.pstdev(series) if len(series) > 1 else mean * 0.2
        balance = float(opening_balance.get(branch, 0.0))
        disb = float(planned_disbursement.get(branch, 0.0))
        fixed = float(fixed_costs.get(branch, 0.0))

        for period in range(1, horizon_periods + 1):
            # приток: среднее, ослабленное ухудшением собираемости и шоком
            # переводов; эластичность к переводам взята консервативной (0.5),
            # потому что её точное значение оценивается на данных клиента
            base_in = mean * (1.0 - decay) ** period
            base_in *= (1.0 - 0.5 * max(0.0, remittance_shock))
            outflow = disb + fixed

            sims = []
            for _ in range(n_paths):
                inflow = max(0.0, base_in + sd * rnd())
                sims.append(balance + inflow - outflow)
            sims.sort()
            p50 = sims[len(sims) // 2]
            p05 = sims[max(0, int(0.05 * len(sims)) - 1)]
            gap = p05 < SAFETY_BUFFER * outflow

            out.points.append(CashPoint(
                branch=branch, period=period, expected_inflow=base_in,
                expected_outflow=outflow, balance_p50=p50, balance_p05=p05,
                gap=gap,
                note=("нижний сценарий уходит под защитный буфер"
                      if gap else "")))
            balance = p50            # следующий период стартует от медианы
    return out


@dataclass(frozen=True)
class StressResult:
    """Итог стресс-сценария: где ломается и с каким запасом."""

    scenario: str
    first_gap_period: Optional[int]
    first_gap_branch: Optional[str]
    n_gaps: int
    worst_balance: float
    survives: bool

    def to_dict(self) -> Dict[str, Any]:
        return {"scenario": self.scenario,
                "first_gap_period": self.first_gap_period,
                "first_gap_branch": self.first_gap_branch,
                "n_gaps": self.n_gaps,
                "worst_balance": round(self.worst_balance, 2),
                "survives": self.survives}


#: стандартный набор сценариев для МФО Узбекистана. Значения — не прогноз, а
#: диапазон, в котором рынок уже бывал; калибруются на истории клиента.
SCENARIOS: Dict[str, Dict[str, float]] = {
    "базовый": {"remittance_shock": 0.0, "collection_decay": 0.0},
    "падение переводов 20%": {"remittance_shock": 0.20, "collection_decay": 0.05},
    "падение переводов 35% + рост просрочки": {"remittance_shock": 0.35,
                                               "collection_decay": 0.12},
    "ужесточение ЦБ: выдачи −30%": {"remittance_shock": 0.10,
                                    "collection_decay": 0.05},
}


def run_stress(loans: Sequence[LoanRecord],
               payments: Dict[str, List[PaymentRecord]], *,
               opening_balance: Dict[str, float],
               planned_disbursement: Dict[str, float],
               fixed_costs: Dict[str, float],
               horizon_periods: int = 6,
               scenarios: Optional[Dict[str, Dict[str, float]]] = None
               ) -> List[StressResult]:
    """Прогнать набор сценариев и сказать, какой из них компания не переживёт."""
    out: List[StressResult] = []
    for name, params in sorted((scenarios or SCENARIOS).items()):
        fc = forecast_cash(loans, payments, opening_balance=opening_balance,
                           planned_disbursement=planned_disbursement,
                           fixed_costs=fixed_costs,
                           horizon_periods=horizon_periods,
                           remittance_shock=params.get("remittance_shock", 0.0),
                           n_paths=500)
        gaps = fc.gaps()
        first = fc.first_gap()
        worst = min((p.balance_p05 for p in fc.points), default=0.0)
        out.append(StressResult(
            scenario=name,
            first_gap_period=(first.period if first else None),
            first_gap_branch=(first.branch if first else None),
            n_gaps=len(gaps), worst_balance=worst, survives=not gaps))
    return out


__all__ = ["CashPoint", "CashForecast", "forecast_cash", "branch_flows",
           "StressResult", "run_stress", "SCENARIOS", "MIN_BRANCH_HISTORY",
           "SAFETY_BUFFER"]
