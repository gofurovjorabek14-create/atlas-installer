# -*- coding: utf-8 -*-
"""Регистрация эксперимента ДО запуска и оценка эффекта после.

Без этого модуля любое утверждение вида «кампания дала +5% выдач» недоказуемо:
выдачи растут и от сезона, и от курса, и от того, что конкурент закрыл точку.
Разделить это можно только сравнением с контрольной группой, которая
подверглась тем же внешним силам и не подверглась воздействию.

Два правила, вшитые в код, а не в регламент:

1. **Дизайн регистрируется до старта.** Метрика, единица рандомизации,
   контрольные единицы и минимально детектируемый эффект фиксируются с
   отпечатком; изменить их задним числом нельзя, не сломав отпечаток. Иначе
   метрику подбирают после того, как увидели результат, — и находят «эффект»
   всегда.
2. **Оценка эффекта требует предпериода.** Разность-разностей опирается на
   предположение параллельных трендов; если до воздействия группы уже
   расходились, предположение нарушено, и оценка возвращается с признаком
   ``parallel_trends=False``, а не выдаётся как ни в чём не бывало.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .. import config

#: минимум единиц в группе для DiD со стандартными ошибками
MIN_UNITS = 4

#: минимум периодов до воздействия для проверки параллельности трендов
MIN_PRE_PERIODS = 3

#: p-значение, ниже которого расхождение предтрендов признаётся значимым
PRETREND_ALPHA = 0.05


class DesignLocked(ValueError):
    """Попытка изменить зарегистрированный дизайн."""


@dataclass(frozen=True)
class Design:
    """Дизайн эксперимента. Отпечаток берётся со всех полей, влияющих на вывод."""

    experiment_id: str
    hypothesis: str
    unit: str                       # district | branch | cohort
    metric: str
    treatment_units: Tuple[str, ...]
    control_units: Tuple[str, ...]
    mde: float                      # минимально детектируемый эффект
    registered_at: float = 0.0
    note: str = ""

    def __post_init__(self) -> None:
        if len(self.treatment_units) < MIN_UNITS:
            raise ValueError("единиц воздействия %d < %d — эффект не будет "
                             "отличим от шума" % (len(self.treatment_units),
                                                  MIN_UNITS))
        if len(self.control_units) < MIN_UNITS:
            raise ValueError("контрольных единиц %d < %d"
                             % (len(self.control_units), MIN_UNITS))
        overlap = set(self.treatment_units) & set(self.control_units)
        if overlap:
            raise ValueError("единицы в обеих группах: %s"
                             % ", ".join(sorted(overlap)))
        if self.mde <= 0:
            raise ValueError("минимально детектируемый эффект не задан")

    def fingerprint(self) -> str:
        payload = {"experiment_id": self.experiment_id, "unit": self.unit,
                   "metric": self.metric,
                   "treatment": sorted(self.treatment_units),
                   "control": sorted(self.control_units),
                   "mde": round(self.mde, 6),
                   "registered_at": round(self.registered_at, 3)}
        return hashlib.sha256(json.dumps(payload, sort_keys=True,
                                         ensure_ascii=False).encode("utf-8")
                              ).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["treatment_units"] = list(self.treatment_units)
        d["control_units"] = list(self.control_units)
        d["fingerprint"] = self.fingerprint()
        return d


@dataclass(frozen=True)
class Effect:
    """Оценка эффекта: величина, интервал и пригодность к утверждению."""

    estimate: float
    se: float
    lo: float
    hi: float
    n_treatment: int
    n_control: int
    parallel_trends: bool
    pretrend_gap: float
    significant: bool
    powered: bool                  # хватило ли мощности на заявленный MDE
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"estimate": round(self.estimate, 6), "se": round(self.se, 6),
                "interval": [round(self.lo, 6), round(self.hi, 6)],
                "n_treatment": self.n_treatment, "n_control": self.n_control,
                "parallel_trends": self.parallel_trends,
                "pretrend_gap": round(self.pretrend_gap, 6),
                "significant": self.significant, "powered": self.powered,
                "note": self.note}


def _mean(xs: Sequence[float]) -> float:
    return statistics.fmean(xs) if xs else 0.0


def _unit_means(series: Dict[str, Sequence[float]], units: Sequence[str],
                idx: slice) -> List[float]:
    out = []
    for u in units:
        vals = list(series.get(u, ()))[idx]
        if vals:
            out.append(_mean(vals))
    return out


def difference_in_differences(design: Design,
                              series: Dict[str, Sequence[float]],
                              n_pre: int) -> Effect:
    """Разность-разностей с ошибками, кластеризованными по единице.

    Кластеризация обязательна: наблюдения внутри района коррелированы, и
    обычная ошибка занижает разброс в разы — «значимый» эффект получается из
    ничего. Единица кластера здесь совпадает с единицей рандомизации.
    """
    t_units = [u for u in design.treatment_units if u in series]
    c_units = [u for u in design.control_units if u in series]
    if len(t_units) < MIN_UNITS or len(c_units) < MIN_UNITS:
        return Effect(0.0, 0.0, 0.0, 0.0, len(t_units), len(c_units), False,
                      0.0, False, False,
                      "единиц с данными недостаточно для оценки")
    if n_pre < MIN_PRE_PERIODS:
        return Effect(0.0, 0.0, 0.0, 0.0, len(t_units), len(c_units), False,
                      0.0, False, False,
                      "предпериод короче %d — параллельность трендов не "
                      "проверяема, оценка не выпускается" % MIN_PRE_PERIODS)

    pre, post = slice(0, n_pre), slice(n_pre, None)
    t_pre = _unit_means(series, t_units, pre)
    t_post = _unit_means(series, t_units, post)
    c_pre = _unit_means(series, c_units, pre)
    c_post = _unit_means(series, c_units, post)
    if not (t_pre and t_post and c_pre and c_post):
        return Effect(0.0, 0.0, 0.0, 0.0, len(t_units), len(c_units), False,
                      0.0, False, False, "в одной из групп нет наблюдений")

    # эффект по единицам: у каждой своя разность «после − до»
    t_diff = [a - b for a, b in zip(t_post, t_pre)]
    c_diff = [a - b for a, b in zip(c_post, c_pre)]
    est = _mean(t_diff) - _mean(c_diff)

    def var(xs: Sequence[float]) -> float:
        return statistics.pvariance(xs) if len(xs) > 1 else 0.0

    se = math.sqrt(var(t_diff) / max(1, len(t_diff))
                   + var(c_diff) / max(1, len(c_diff)))
    lo, hi = est - 1.96 * se, est + 1.96 * se

    # --- проверка параллельности трендов до воздействия -------------------
    gap, parallel = _pretrend_check(series, t_units, c_units, n_pre)
    significant = bool(se > 0 and not (lo <= 0.0 <= hi))
    powered = bool(se > 0 and 1.96 * se <= design.mde)

    notes = []
    if not parallel:
        notes.append("предтренды расходятся (%.4f) — предположение DiD "
                     "нарушено, оценка недостоверна" % gap)
    if not powered:
        notes.append("мощности не хватает на заявленный MDE %.4f: половина "
                     "интервала %.4f" % (design.mde, 1.96 * se))
    if significant and parallel and powered:
        notes.append("эффект отличим от нуля и от сезонного фона")
    return Effect(est, se, lo, hi, len(t_units), len(c_units), parallel, gap,
                  significant, powered, "; ".join(notes))


def _pretrend_check(series: Dict[str, Sequence[float]],
                    t_units: Sequence[str], c_units: Sequence[str],
                    n_pre: int) -> Tuple[float, bool]:
    """Расходились ли группы ДО воздействия.

    Сравниваются наклоны предпериода. Если группы уже расходились, разность
    «после − до» поймает продолжение старого расхождения и назовёт его
    эффектом кампании.
    """
    def slope(units: Sequence[str]) -> float:
        vals: List[float] = []
        for i in range(n_pre):
            xs = [list(series[u])[i] for u in units
                  if u in series and len(series[u]) > i]
            if xs:
                vals.append(_mean(xs))
        if len(vals) < 2:
            return 0.0
        n = len(vals)
        mx = (n - 1) / 2.0
        my = _mean(vals)
        num = sum((i - mx) * (v - my) for i, v in enumerate(vals))
        den = sum((i - mx) ** 2 for i in range(n)) or 1.0
        return num / den

    st, sc = slope(t_units), slope(c_units)
    scale = max(abs(st), abs(sc), 1e-9)
    gap = abs(st - sc)
    return gap, bool(gap / scale <= 0.5)


class ExperimentStore:
    """Журнал дизайнов. Регистрация — append-only, изменение — новый дизайн."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.experiments_dir()

    def _path(self) -> Path:
        return self.root / "designs.ndjson"

    def register(self, design: Design) -> str:
        """Зарегистрировать дизайн. Повторная регистрация того же id — отказ."""
        if self.find(design.experiment_id) is not None:
            raise DesignLocked(
                "эксперимент %s уже зарегистрирован — дизайн не меняется "
                "после старта; заведите новый" % design.experiment_id)
        p = self._path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(design.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return design.fingerprint()

    def _rows(self) -> List[Dict[str, Any]]:
        p = self._path()
        if not p.exists():
            return []
        out = []
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def find(self, experiment_id: str) -> Optional[Dict[str, Any]]:
        for r in self._rows():
            if r.get("experiment_id") == experiment_id:
                return r
        return None

    def verify(self, design: Design) -> Tuple[bool, str]:
        """Совпадает ли дизайн с зарегистрированным.

        Расхождение означает, что после старта поменяли метрику, состав групп
        или порог. Оценка по изменённому дизайну не имеет силы, и это должно
        быть видно, а не молча пройти.
        """
        rec = self.find(design.experiment_id)
        if rec is None:
            return False, "эксперимент не зарегистрирован до запуска"
        if rec.get("fingerprint") != design.fingerprint():
            return False, ("дизайн изменён после регистрации — результат не "
                           "имеет силы")
        return True, "дизайн совпадает с зарегистрированным"

    def all(self) -> List[Dict[str, Any]]:
        return self._rows()


__all__ = ["Design", "Effect", "difference_in_differences", "ExperimentStore",
           "DesignLocked", "MIN_UNITS", "MIN_PRE_PERIODS"]
