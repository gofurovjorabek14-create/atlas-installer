# -*- coding: utf-8 -*-
"""Винтажный анализ и матрицы переходов просрочки.

Портфель нельзя оценивать целиком: в нём смешаны выдачи разных месяцев, и
свежие когорты просто не успели испортиться. Средняя просрочка по такому
портфелю всегда выглядит лучше правды ровно настолько, насколько быстро растёт
выдача, — и в момент, когда рост останавливается, «внезапно» ухудшается.

Винтаж лечит это: когорта выдачи наблюдается по СОБСТВЕННОМУ возрасту, и
когорты сравниваются в одинаковом возрасте, а не в одинаковую дату.

Второй инструмент — матрица переходов между корзинами просрочки. Она отвечает
на вопрос, который винтаж не решает: куда денутся уже просроченные. Состояние
«списан» поглощающее, и это не упрощение, а свойство: вернувшихся из списания
в кредитных данных практически нет, а модель, допускающая возврат, занижает
потери.

ИНВАРИАНТ: когорта, не дожившая до возраста t, в оценку возраста t НЕ входит.
Иначе кривая на длинных сроках строится по одним старым когортам — ошибка
выжившего, ровно та, о которой предупреждает :mod:`iki.derive`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import LoanRecord, PaymentRecord

#: корзины просрочки в днях: граница включается в верхнюю корзину
BUCKETS = ("0", "1-30", "31-60", "61-90", "90+", "written_off")

#: поглощающие состояния: из них не возвращаются
ABSORBING = frozenset({"written_off"})

#: минимальное число договоров в когорте, ниже которого она не публикуется
MIN_COHORT = 20


def bucket_of(dpd: Optional[int], status: str = "") -> str:
    """Корзина по числу дней просрочки. ``None`` — корзина неизвестна."""
    if status and status.lower() in ("write_off", "written_off", "списан",
                                     "списано", "безнадежный", "безнадёжный"):
        return "written_off"
    if dpd is None:
        return ""
    d = int(dpd)
    if d <= 0:
        return "0"
    if d <= 30:
        return "1-30"
    if d <= 60:
        return "31-60"
    if d <= 90:
        return "61-90"
    return "90+"


def months_between(a: date, b: date) -> int:
    """Полных месяцев от ``a`` до ``b``."""
    return (b.year - a.year) * 12 + (b.month - a.month) - (1 if b.day < a.day else 0)


@dataclass(frozen=True)
class VintagePoint:
    """Точка кривой: когорта в возрасте ``age_months``."""

    cohort: str                 # YYYY-MM выдачи
    age_months: int
    n_loans: int
    n_bad: int
    bad_rate: float
    exposure: float
    matured: bool               # дожила ли когорта до этого возраста

    def to_dict(self) -> Dict[str, Any]:
        return {"cohort": self.cohort, "age_months": self.age_months,
                "n_loans": self.n_loans, "n_bad": self.n_bad,
                "bad_rate": round(self.bad_rate, 4),
                "exposure": round(self.exposure, 2), "matured": self.matured}


@dataclass
class VintageCurves:
    """Кривые по когортам плюс сводная, с честным указанием зрелости."""

    points: List[VintagePoint] = field(default_factory=list)
    as_of: Optional[date] = None
    warnings: List[str] = field(default_factory=list)

    def cohorts(self) -> List[str]:
        return sorted({p.cohort for p in self.points})

    def curve(self, cohort: str) -> List[VintagePoint]:
        return sorted((p for p in self.points if p.cohort == cohort),
                      key=lambda p: p.age_months)

    def at_age(self, age: int, *, matured_only: bool = True
               ) -> List[VintagePoint]:
        return [p for p in self.points
                if p.age_months == age and (p.matured or not matured_only)]

    def average_at_age(self, age: int) -> Optional[float]:
        """Средняя доля плохих в возрасте ``age`` ТОЛЬКО по дожившим когортам.

        ``None`` — ни одна когорта до этого возраста не дожила. Это отказ, а не
        ноль: «мы не знаем, что бывает на 12-м месяце» и «на 12-м месяце всё
        хорошо» — противоположные утверждения.
        """
        pts = [p for p in self.at_age(age) if p.n_loans >= MIN_COHORT]
        if not pts:
            return None
        n = sum(p.n_loans for p in pts)
        return sum(p.n_bad for p in pts) / max(1, n)

    def to_dict(self) -> Dict[str, Any]:
        return {"as_of": self.as_of.isoformat() if self.as_of else None,
                "n_points": len(self.points), "cohorts": self.cohorts(),
                "warnings": list(self.warnings),
                "points": [p.to_dict() for p in self.points]}


def build_vintages(loans: Iterable[LoanRecord],
                   payments: Optional[Dict[str, List[PaymentRecord]]] = None,
                   *, as_of: Optional[date] = None,
                   bad_from_dpd: int = 30,
                   max_age: int = 24) -> VintageCurves:
    """Построить винтажные кривые.

    «Плохой» определяется по достигнутой просрочке (``dpd >= bad_from_dpd``)
    либо по статусу списания. Договор без известной просрочки в числитель НЕ
    попадает и из знаменателя НЕ выбрасывается: он остаётся наблюдением с
    неизвестным исходом, и это отражается предупреждением.
    """
    loans = list(loans)
    if not loans:
        return VintageCurves(warnings=["договоров нет"])
    ref = as_of or max((l.issued_at for l in loans if l.issued_at),
                       default=date.today())

    unknown = 0
    by_cohort: Dict[str, List[LoanRecord]] = {}
    for l in loans:
        if not l.issued_at:
            continue
        by_cohort.setdefault("%04d-%02d" % (l.issued_at.year, l.issued_at.month),
                             []).append(l)
        if l.dpd is None and not l.status:
            unknown += 1

    out = VintageCurves(as_of=ref)
    if unknown:
        out.warnings.append(
            "у %d договоров исход неизвестен — они в знаменателе, но не в "
            "числителе; доля плохих занижена не более чем на %.1f%%"
            % (unknown, 100.0 * unknown / max(1, len(loans))))

    for cohort, group in sorted(by_cohort.items()):
        if len(group) < MIN_COHORT:
            out.warnings.append("когорта %s: %d договоров — не публикуется"
                                % (cohort, len(group)))
            continue
        issued = min(l.issued_at for l in group if l.issued_at)
        observable = months_between(issued, ref)
        for age in range(0, max_age + 1):
            matured = age <= observable
            if not matured:
                continue                  # когорта до этого возраста не дожила
            bad = 0
            for l in group:
                if l.dpd is not None and l.dpd >= bad_from_dpd:
                    bad += 1
                elif bucket_of(l.dpd, l.status) == "written_off":
                    bad += 1
            exposure = sum(l.principal or 0.0 for l in group)
            out.points.append(VintagePoint(
                cohort=cohort, age_months=age, n_loans=len(group), n_bad=bad,
                bad_rate=bad / max(1, len(group)), exposure=exposure,
                matured=True))
    return out


@dataclass
class RollRate:
    """Матрица переходов между корзинами просрочки."""

    matrix: Dict[str, Dict[str, float]] = field(default_factory=dict)
    counts: Dict[str, int] = field(default_factory=dict)
    n_observations: int = 0

    def row(self, bucket: str) -> Dict[str, float]:
        return dict(self.matrix.get(bucket, {}))

    def project(self, start: Dict[str, float], periods: int
                ) -> List[Dict[str, float]]:
        """Разложить распределение по корзинам на ``periods`` вперёд."""
        cur = {b: float(start.get(b, 0.0)) for b in BUCKETS}
        out = [dict(cur)]
        for _ in range(max(0, periods)):
            nxt = {b: 0.0 for b in BUCKETS}
            for src, mass in cur.items():
                if mass <= 0:
                    continue
                row = self.matrix.get(src)
                if not row:
                    nxt[src] += mass          # нет данных о переходе — масса стоит
                    continue
                for dst, p in row.items():
                    nxt[dst] += mass * p
            cur = nxt
            out.append(dict(cur))
        return out

    def expected_loss(self, start: Dict[str, float], periods: int = 12,
                      lgd: float = 0.9) -> float:
        """Ожидаемая доля потерь: масса, дошедшая до списания, × LGD."""
        end = self.project(start, periods)[-1]
        return end.get("written_off", 0.0) * lgd

    def to_dict(self) -> Dict[str, Any]:
        return {"n_observations": self.n_observations,
                "counts": dict(sorted(self.counts.items())),
                "matrix": {k: {kk: round(vv, 4) for kk, vv in sorted(v.items())}
                           for k, v in sorted(self.matrix.items())}}


def build_rollrate(snapshots: Sequence[Dict[str, str]],
                   *, min_count: int = 10) -> RollRate:
    """Оценить матрицу переходов по последовательным снимкам портфеля.

    ``snapshots`` — список словарей ``{loan_id: корзина}`` по периодам подряд.
    Строка с числом наблюдений ниже ``min_count`` НЕ заполняется: доля,
    оценённая по трём переходам, выглядит как вероятность и ею не является.
    """
    rr = RollRate()
    raw: Dict[str, Dict[str, int]] = {}
    for prev, nxt in zip(snapshots, snapshots[1:]):
        for lid, src in prev.items():
            dst = nxt.get(lid)
            if not src or not dst:
                continue
            if src in ABSORBING:
                continue                   # из поглощающего не выходят
            raw.setdefault(src, {})
            raw[src][dst] = raw[src].get(dst, 0) + 1
            rr.n_observations += 1

    for src, row in raw.items():
        total = sum(row.values())
        rr.counts[src] = total
        if total < min_count:
            continue                       # строка остаётся пустой намеренно
        rr.matrix[src] = {dst: c / total for dst, c in row.items()}
    for a in ABSORBING:
        rr.matrix[a] = {a: 1.0}
    return rr


def snapshots_from_loans(loans: Iterable[LoanRecord]) -> Dict[str, str]:
    """Снимок «договор → корзина» на текущий момент выгрузки."""
    out: Dict[str, str] = {}
    for l in loans:
        b = bucket_of(l.dpd, l.status)
        if b:
            out[l.loan_id] = b
    return out


__all__ = ["BUCKETS", "ABSORBING", "bucket_of", "months_between", "VintagePoint",
           "VintageCurves", "build_vintages", "RollRate", "build_rollrate",
           "snapshots_from_loans", "MIN_COHORT"]
