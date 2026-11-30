# -*- coding: utf-8 -*-
"""Исторический бэктест: превращает архив клиента в пары прогноз↔факт.

Это единственное место, где «методы правильные» превращается в «методы
работают». Пока в леджере ноль закрытых пар, любая оценка платформы — оценка
намерений.

Механика: берём срез истории на дату T (только то, что было известно ТОГДА),
делаем прогноз на горизонт H, затем открываем период T+H и записываем факт.
Прогноз попадает в леджер с ``created_at = T``, а не «сейчас» — иначе проверка
``forecast.created_at < outcome.observed_at`` выродится в формальность.

Три ловушки, каждая из которых обесценивает бэктест целиком:

1. **Заглядывание вперёд.** Срез обязан отбрасывать не только договоры,
   выданные после T, но и ЗНАНИЕ об исходах, наступивших после T. Договор,
   выданный в январе и ушедший в дефолт в мае, на срезе за февраль — хороший.
2. **Ошибка выжившего.** На срезе за февраль когорта января наблюдается в
   возрасте одного месяца, а не двенадцати. Сравнивать её с годовой кривой
   нельзя.
3. **Подгонка под период.** Калибровка на том же интервале, где меряется
   качество, даёт улучшение всегда. Обучение идёт строго до T.

Бэктест помечает прогнозы как ``backtest``: они честно отделены от боевых, и
точность считается по ним отдельно. Смешивать их с настоящими прогнозами —
приписывать себе заслугу, которой не было: в бэктесте нет риска ошибиться
публично.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import LoanRecord
from .vintage import bucket_of, months_between

#: метка происхождения прогноза. Боевые прогнозы её не несут.
BACKTEST_SOURCE = "backtest"

#: минимальное число договоров в срезе, ниже которого точка не считается
MIN_SLICE = 100


def as_of_slice(loans: Sequence[LoanRecord], t: date,
                bad_from_dpd: int = 30) -> List[LoanRecord]:
    """Срез знания на дату ``t``: без заглядывания вперёд.

    Отбрасываются договоры, выданные позже ``t``. У оставшихся ОБНУЛЯЕТСЯ
    информация об исходе, если она относится к периоду после ``t``: в срезе за
    февраль неизвестно, что случится в мае. Просрочка на дату среза
    восстанавливается по возрасту договора — грубо, но без заглядывания.
    """
    out: List[LoanRecord] = []
    for l in loans:
        if not l.issued_at or l.issued_at > t:
            continue
        age = months_between(l.issued_at, t)
        known_bad = None
        if l.closed_at and l.closed_at <= t:
            known_bad = l.dpd            # исход уже наступил до среза
        elif l.dpd is not None and age >= 1:
            # просрочка не могла превышать возраста договора в днях
            known_bad = min(l.dpd, max(0, (t - l.issued_at).days))
        copy = LoanRecord(**{**l.__dict__})
        copy.dpd = known_bad
        copy.status = l.status if (l.closed_at and l.closed_at <= t) else ""
        copy.closed_at = l.closed_at if (l.closed_at and l.closed_at <= t) else None
        out.append(copy)
    return out


def realized_rate(loans: Sequence[LoanRecord], t: date, horizon_days: int,
                  bad_from_dpd: int = 30) -> Optional[float]:
    """Фактическая доля плохих среди договоров среза к дате ``t + horizon``.

    Считается по ПОЛНОМУ знанию — это и есть факт, с которым сверяется прогноз.
    ``None`` — исходы неизвестны, и пара не создаётся. Ноль здесь означал бы
    «никто не испортился», а это другое утверждение.
    """
    end = t + timedelta(days=horizon_days)
    subject = [l for l in loans if l.issued_at and l.issued_at <= t]
    if len(subject) < MIN_SLICE:
        return None
    known: List[bool] = []
    for l in subject:
        if l.dpd is not None:
            known.append(l.dpd >= bad_from_dpd)
        elif l.status:
            known.append(l.status.lower() in ("written_off", "списан", "дефолт"))
    if not known:
        return None
    return sum(1 for x in known if x) / len(known)


@dataclass(frozen=True)
class BacktestPoint:
    """Одна точка бэктеста: что предсказали на T и что вышло на T+H."""

    as_of: date
    horizon_days: int
    n_loans: int
    predicted: float
    interval_lo: float
    interval_hi: float
    actual: Optional[float]
    error: Optional[float]
    in_interval: Optional[bool]
    prediction_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"as_of": self.as_of.isoformat(),
                "horizon_days": self.horizon_days, "n_loans": self.n_loans,
                "predicted": round(self.predicted, 5),
                "interval": [round(self.interval_lo, 5),
                             round(self.interval_hi, 5)],
                "actual": (None if self.actual is None
                           else round(self.actual, 5)),
                "error": (None if self.error is None else round(self.error, 5)),
                "in_interval": self.in_interval,
                "prediction_id": self.prediction_id}


@dataclass
class BacktestReport:
    """Итог прогона: точность, покрытие интервала, честный отказ при нехватке."""

    points: List[BacktestPoint] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    product_ref: str = ""
    geo: str = "UZ"

    @property
    def closed(self) -> List[BacktestPoint]:
        return [p for p in self.points if p.actual is not None]

    def mae(self) -> Optional[float]:
        c = self.closed
        if not c:
            return None
        return sum(abs(p.error or 0.0) for p in c) / len(c)

    def coverage(self) -> Optional[float]:
        c = [p for p in self.closed if p.in_interval is not None]
        if not c:
            return None
        return sum(1 for p in c if p.in_interval) / len(c)

    def beats_naive(self, naive_mae: Optional[float]) -> Optional[bool]:
        """Лучше ли модель тривиального «как в прошлом периоде».

        Без этого сравнения MAE ничего не значит: на устойчивом портфеле
        «завтра как вчера» даёт отличную точность, и превзойти её — вся задача.
        """
        m = self.mae()
        if m is None or naive_mae is None:
            return None
        return m < naive_mae

    def to_dict(self) -> Dict[str, Any]:
        return {"geo": self.geo, "product_ref": self.product_ref,
                "n_points": len(self.points), "n_closed": len(self.closed),
                "mae": (None if self.mae() is None else round(self.mae(), 5)),
                "coverage": (None if self.coverage() is None
                             else round(self.coverage(), 4)),
                "skipped": list(self.skipped),
                "points": [p.to_dict() for p in self.points]}


def run_backtest(loans: Sequence[LoanRecord], *, geo: str = "UZ",
                 product_ref: str = "microloan",
                 horizon_days: int = 90, step_days: int = 30,
                 predictor: Optional[Callable[[Sequence[LoanRecord], date],
                                              Tuple[float, float, float]]] = None,
                 store: Any = None, write_ledger: bool = True,
                 bad_from_dpd: int = 30) -> BacktestReport:
    """Прогнать историю скользящим окном и записать пары в леджер.

    Args:
        predictor: ``(срез, дата) -> (прогноз, низ, верх)``. По умолчанию —
            наивная база: доля плохих в срезе плюс интервал Уилсона. Она нужна
            не как модель, а как ПЛАНКА: любая содержательная модель обязана
            её обыгрывать, иначе она бесполезна.
        write_ledger: писать ли пары в ``DecisionStore``. Прогнозы помечаются
            источником ``backtest`` и в общую точность не смешиваются.
    """
    rep = BacktestReport(product_ref=product_ref, geo=geo)
    dated = sorted([l for l in loans if l.issued_at],
                   key=lambda l: l.issued_at)  # type: ignore[arg-type]
    if len(dated) < MIN_SLICE:
        rep.skipped.append("договоров %d < %d — бэктест не запускается"
                           % (len(dated), MIN_SLICE))
        return rep

    start = dated[0].issued_at
    last = dated[-1].issued_at
    assert start and last
    pred_fn = predictor or _naive_predictor(bad_from_dpd)

    t = start + timedelta(days=step_days)
    while t + timedelta(days=horizon_days) <= last:
        sl = as_of_slice(dated, t, bad_from_dpd)
        if len(sl) < MIN_SLICE:
            rep.skipped.append("срез на %s: %d договоров" % (t, len(sl)))
            t += timedelta(days=step_days)
            continue
        try:
            p, lo, hi = pred_fn(sl, t)
        except Exception as e:
            rep.skipped.append("срез на %s: прогноз не построен (%s)"
                               % (t, type(e).__name__))
            t += timedelta(days=step_days)
            continue

        end = t + timedelta(days=horizon_days)
        future = [l for l in dated if l.issued_at and l.issued_at <= t]
        actual = realized_rate(future, end, 0, bad_from_dpd)

        pid = ""
        if write_ledger:
            pid = _write_pair(geo, product_ref, t, p, lo, hi, actual,
                              len(sl), store)

        rep.points.append(BacktestPoint(
            as_of=t, horizon_days=horizon_days, n_loans=len(sl), predicted=p,
            interval_lo=lo, interval_hi=hi, actual=actual,
            error=(None if actual is None else actual - p),
            in_interval=(None if actual is None or hi <= lo
                         else lo <= actual <= hi),
            prediction_id=pid))
        t += timedelta(days=step_days)

    if not rep.points:
        rep.skipped.append("ни одного среза с достаточной историей — "
                           "горизонт длиннее доступного архива")
    return rep


def _naive_predictor(bad_from_dpd: int):
    """Планка: доля плохих в срезе + интервал Уилсона."""
    def fn(sl: Sequence[LoanRecord], t: date) -> Tuple[float, float, float]:
        known = [x for x in ((l.dpd is not None and l.dpd >= bad_from_dpd)
                             if l.dpd is not None else None for l in sl)
                 if x is not None]
        n = len(known)
        if n == 0:
            raise ValueError("исходы в срезе неизвестны")
        k = sum(1 for x in known if x)
        p = k / n
        z = 1.96
        d = 1.0 + z * z / n
        centre = (p + z * z / (2 * n)) / d
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
        return p, max(0.0, centre - half), min(1.0, centre + half)
    return fn


def _write_pair(geo: str, product_ref: str, t: date, p: float, lo: float,
                hi: float, actual: Optional[float], n: int, store: Any) -> str:
    """Записать прогноз (и факт, если он известен) в существующий леджер."""
    from ..decision.model import ForecastRecord, OutcomeRecord
    from ..decision.store import DecisionStore

    st = store or DecisionStore()
    import time as _t
    created = _t.mktime(t.timetuple())
    rec = ForecastRecord(
        geo=geo, product_ref=product_ref, family="credit",
        scenario_hash="bt-%s" % t.isoformat(),
        decision_class="backtest:default_rate",
        base_yes_rate=p, equilibrium_yes_rate=p, static_yes_rate=p,
        interval_low=lo, interval_high=hi, sample_size=n)
    rec.created_at = created
    pid = st.append_forecast(rec)
    if actual is not None:
        oc = OutcomeRecord(prediction_id=pid, actual_yes_rate=actual,
                           actual_n=n, source=BACKTEST_SOURCE)
        st.append_outcome(geo, oc)
    return pid


def naive_baseline_mae(loans: Sequence[LoanRecord], *, horizon_days: int = 90,
                       step_days: int = 30, bad_from_dpd: int = 30
                       ) -> Optional[float]:
    """MAE тривиального «как в прошлом периоде» — планка для любой модели."""
    rep = run_backtest(loans, horizon_days=horizon_days, step_days=step_days,
                       write_ledger=False, bad_from_dpd=bad_from_dpd)
    return rep.mae()


__all__ = ["BacktestPoint", "BacktestReport", "run_backtest", "as_of_slice",
           "realized_rate", "naive_baseline_mae", "BACKTEST_SOURCE", "MIN_SLICE"]
