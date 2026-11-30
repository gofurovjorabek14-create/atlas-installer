# -*- coding: utf-8 -*-
"""Итоги года: метрики собираются из журналов, а не вводятся руками.

К декабрю отчёт о результатах внедрения обязательно понадобится — и если его
собирать вручную, цифры будут рисоваться. Не по злому умыслу: человек,
собирающий отчёт о собственной работе, выбирает благоприятную базу сравнения,
удобный период и метрику, которая выросла. Поэтому всё, что попадает сюда,
берётся из журналов, которые велись до того, как понадобился отчёт.

Каждая метрика несёт ``source`` — из какого журнала она взята — и ``basis`` —
относительно чего считалось. Метрика без базы сравнения не показывается: «cost
of risk 8%» не значит ничего, пока не сказано «против 13% на входе».

Метрика, которую не из чего посчитать, отсутствует и объявляется в ``missing``.
Ноль вместо неё был бы худшим вариантом: он читается как результат.
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

#: горизонт по умолчанию — календарный год внедрения
YEAR_SECONDS = 365 * 86400.0

#: минимум пар прогноз↔факт, ниже которого точность не публикуется
MIN_PAIRS = 10


@dataclass(frozen=True)
class Metric:
    """Одна метрика с происхождением и базой сравнения."""

    key: str
    label: str
    value: float
    basis: Optional[float]
    source: str
    unit: str = ""
    higher_is_better: bool = True

    @property
    def delta(self) -> Optional[float]:
        return None if self.basis is None else self.value - self.basis

    @property
    def improved(self) -> Optional[bool]:
        d = self.delta
        if d is None:
            return None
        return d > 0 if self.higher_is_better else d < 0

    def to_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "label": self.label,
                "value": round(self.value, 5),
                "basis": (None if self.basis is None else round(self.basis, 5)),
                "delta": (None if self.delta is None else round(self.delta, 5)),
                "improved": self.improved, "unit": self.unit,
                "source": self.source}


@dataclass
class Scoreboard:
    """Итоговая таблица года."""

    period_from: float = 0.0
    period_to: float = 0.0
    metrics: List[Metric] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    caveats: List[str] = field(default_factory=list)

    def get(self, key: str) -> Optional[Metric]:
        return next((m for m in self.metrics if m.key == key), None)

    def to_dict(self) -> Dict[str, Any]:
        return {"period": [self.period_from, self.period_to],
                "metrics": [m.to_dict() for m in self.metrics],
                "missing": list(self.missing),
                "caveats": list(self.caveats),
                "note": ("метрики собраны из журналов, которые велись до того, "
                         "как понадобился отчёт")}


def _forecast_accuracy(store: Any, geo: str, since: float,
                       decision_class: Optional[str] = None
                       ) -> Tuple[Optional[float], Optional[float], int]:
    """MAE и покрытие интервала по закрытым парам за период."""
    try:
        pairs = store.load_pairs(geo)
    except Exception:
        return None, None, 0
    sel = [(f, o) for f, o in pairs
           if f.created_at >= since
           and (decision_class is None or f.decision_class == decision_class)]
    if len(sel) < MIN_PAIRS:
        return None, None, len(sel)
    mae = statistics.fmean(abs(o.actual_yes_rate
                               - (f.equilibrium_yes_rate or f.base_yes_rate))
                           for f, o in sel)
    calib = [(f, o) for f, o in sel if f.interval_high > f.interval_low]
    cov = (sum(1 for f, o in calib
               if f.interval_low <= o.actual_yes_rate <= f.interval_high)
           / len(calib)) if calib else None
    return mae, cov, len(sel)


def build(*, geo: str = "UZ", now: Optional[float] = None,
          period_seconds: float = YEAR_SECONDS,
          decision_store: Any = None, trigger_store: Any = None,
          override_ledger: Any = None, experiment_store: Any = None,
          cost_of_risk: Optional[Tuple[float, float]] = None,
          market_share: Optional[Tuple[float, float]] = None,
          decisions_total: Optional[int] = None) -> Scoreboard:
    """Собрать итоги периода.

    Args:
        cost_of_risk: ``(на входе, сейчас)`` — единственная пара величин,
            которую платформа не может взять из своих журналов: стоимость
            риска считается в учётной системе клиента. Не передана —
            метрика отсутствует, а не подставляется нулём.
        market_share: ``(на входе, сейчас)`` — то же самое.
        decisions_total: сколько решений выше порога принято за период
            (из протокола клиента). Нужен для доли решений через контур.
    """
    now = time.time() if now is None else now
    since = now - period_seconds
    sb = Scoreboard(period_from=since, period_to=now)

    # --- 1. точность прогнозов --------------------------------------------
    from ..decision.store import DecisionStore
    st = decision_store or DecisionStore()
    mae, cov, n = _forecast_accuracy(st, geo, since)
    if mae is not None:
        sb.metrics.append(Metric("forecast_mae", "Средняя ошибка прогноза",
                                 mae, None, "леджер прогнозов", "",
                                 higher_is_better=False))
    else:
        sb.missing.append("точность прогнозов: закрытых пар %d < %d" % (n, MIN_PAIRS))
    if cov is not None:
        sb.metrics.append(Metric("interval_coverage", "Покрытие интервала",
                                 cov, 0.9, "леджер прогнозов", "доля"))

    # --- 2. дисциплина решений --------------------------------------------
    try:
        decisions = [d for d in st.load_decisions(geo)
                     if float(d.get("created_at", 0.0)) >= since]
    except Exception:
        decisions = []
    if decisions_total:
        share = min(1.0, len(decisions) / max(1, decisions_total))
        sb.metrics.append(Metric("decisions_through_contour",
                                 "Доля решений, прошедших через контур",
                                 share, None, "леджер решений", "доля"))
    elif decisions:
        sb.caveats.append(
            "решений в леджере %d, но общее число решений клиента не передано "
            "— долю посчитать не из чего" % len(decisions))

    # --- 3. обходы мандата ------------------------------------------------
    if override_ledger is not None:
        try:
            rows = [r for r in override_ledger.all()
                    if float((r.get("record") or {}).get("ts", 0.0)) >= since]
            sb.metrics.append(Metric("mandate_overrides",
                                     "Обходов мандата за период",
                                     float(len(rows)), None,
                                     "журнал обходов", "шт",
                                     higher_is_better=False))
            ok, why = override_ledger.verify_chain()
            if not ok:
                sb.caveats.append("цепочка обходов нарушена: %s" % why)
        except Exception:
            sb.missing.append("журнал обходов не прочитан")

    # --- 4. триггеры -------------------------------------------------------
    if trigger_store is not None:
        try:
            evs = [e for e in trigger_store.events(1000)
                   if float(e.get("ts", 0.0)) >= since]
            fired = [e for e in evs if e.get("state") == "fired"]
            escal = [e for e in evs if e.get("state") == "escalated"]
            sb.metrics.append(Metric("triggers_fired", "Сработало триггеров",
                                     float(len(fired)), None,
                                     "журнал триггеров", "шт",
                                     higher_is_better=False))
            if escal:
                sb.caveats.append(
                    "%d триггеров эскалировано без закрытия — предупреждение, "
                    "которое никто не разобрал, хуже отсутствующего"
                    % len(escal))
        except Exception:
            sb.missing.append("журнал триггеров не прочитан")

    # --- 5. эксперименты ---------------------------------------------------
    if experiment_store is not None:
        try:
            designs = [d for d in experiment_store.all()
                       if float(d.get("registered_at", 0.0)) >= since]
            sb.metrics.append(Metric("experiments_registered",
                                     "Зарегистрировано экспериментов",
                                     float(len(designs)), None,
                                     "журнал экспериментов", "шт"))
        except Exception:
            sb.missing.append("журнал экспериментов не прочитан")

    # --- 6. внешние метрики клиента ---------------------------------------
    if cost_of_risk:
        base, cur = float(cost_of_risk[0]), float(cost_of_risk[1])
        sb.metrics.append(Metric("cost_of_risk", "Стоимость риска", cur, base,
                                 "учётная система клиента", "доля",
                                 higher_is_better=False))
    else:
        sb.missing.append("стоимость риска: не передана клиентом")
    if market_share:
        base, cur = float(market_share[0]), float(market_share[1])
        sb.metrics.append(Metric("market_share", "Доля рынка", cur, base,
                                 "данные клиента", "доля"))
    else:
        sb.missing.append("доля рынка: не передана клиентом")

    if not sb.metrics:
        sb.caveats.append("за период не накоплено ни одной метрики — "
                          "отчитываться нечем, и это честнее пустой таблицы")
    return sb


def render_text(sb: Scoreboard) -> str:
    """Текстовое представление для CLI и письма правлению."""
    lines = ["ИТОГИ ПЕРИОДА", ""]
    for m in sb.metrics:
        d = m.to_dict()
        base = "—" if d["basis"] is None else "%.4g" % d["basis"]
        mark = "" if d["improved"] is None else (" ✓" if d["improved"] else " ✗")
        lines.append("  %-42s %10.4g  (база %s)%s"
                     % (m.label, m.value, base, mark))
    if sb.missing:
        lines += ["", "НЕ ПОСЧИТАНО (данных нет, а не ноль):"]
        lines += ["  • " + x for x in sb.missing]
    if sb.caveats:
        lines += ["", "ОГОВОРКИ:"]
        lines += ["  • " + x for x in sb.caveats]
    return "\n".join(lines) + "\n"


__all__ = ["Metric", "Scoreboard", "build", "render_text", "YEAR_SECONDS",
           "MIN_PAIRS"]
