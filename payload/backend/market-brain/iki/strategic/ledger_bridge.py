# -*- coding: utf-8 -*-
"""Мост в леджер прогнозов: ход и директива становятся проверяемыми.

До этого моста стратегический слой считал ходы, а леджер
(:mod:`iki.decision.store`) хранил прогнозы движка — и они не пересекались.
Это означало, что через квартал никто не мог сверить, сбылась ли оценка хода:
она существовала только в отчёте.

Здесь оценка хода записывается как ``ForecastRecord`` — в тот же журнал, теми
же полями, с теми же правилами идемпотентности. Дальше её подхватывает уже
существующий механизм: ``append_outcome`` считает ошибку, ``load_pairs``
отдаёт пару обучению, ``accuracy_summary`` показывает покрытие интервала.

Схема леджера НЕ расширяется: интервал хода кладётся в
``interval_low/interval_high``, ожидаемая величина — в ``equilibrium_yes_rate``,
происхождение — в ``scenario_levers`` (причинные поля surface-ятся только при
IKI_CAUSAL, так что при выключенном флаге выхлоп прежний). Новый вид записи в
общей схеме опаснее лишнего поля: он ломает всех читателей.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence

#: класс решений стратегического слоя — отдельная метка, чтобы стратегические
#: прогнозы можно было отделить от продуктовых при расчёте точности
DECISION_CLASS = "strategic:move"


def _scenario_hash(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def record_move(evaluation: Any, *, geo: str, product_ref: str,
                rival_id: str, store: Any = None,
                created_at: Optional[float] = None) -> str:
    """Записать оценку хода в леджер. Возвращает ``prediction_id``.

    Идемпотентность обеспечивается самим леджером: повторная запись того же
    хода с теми же параметрами не создаёт дубля.
    """
    from ..decision.model import ForecastRecord
    from ..decision.store import DecisionStore

    st = store or DecisionStore()
    mv = evaluation.move
    levers = {"kind": mv.kind, "magnitude": mv.magnitude,
              "segment": mv.segment, "rival_id": rival_id,
              "asymmetric": bool(evaluation.asymmetric),
              "war_probability": round(evaluation.war_probability, 4),
              "belief_entropy": round(evaluation.belief_entropy, 4)}

    mid = (evaluation.our_dprofit_lo + evaluation.our_dprofit_hi) / 2.0
    rec = ForecastRecord(
        geo=geo, product_ref=product_ref, family="strategic",
        scenario_hash=_scenario_hash(levers),
        decision_class=DECISION_CLASS,
        base_yes_rate=0.0,
        equilibrium_yes_rate=mid,
        static_yes_rate=0.0,
        interval_low=evaluation.our_dprofit_lo,
        interval_high=evaluation.our_dprofit_hi,
        avg_confidence=max(0.0, 1.0 - evaluation.belief_entropy),
        regime_shifted=not evaluation.converged,
        scenario_levers=levers,
    )
    if created_at is not None:
        rec.created_at = float(created_at)
    return st.append_forecast(rec)


def record_directive(directive: Any, *, geo: str, product_ref: str,
                     store: Any = None) -> str:
    """Связать директиву с уже записанным прогнозом.

    Директива не создаёт НОВОГО прогноза: она ссылается на существующий
    (``forecast_id`` — её обязательное поле). Здесь пишется объект ``Decision``,
    который связывает решение, прогноз и владельца, — тот же механизм, что у
    продуктовых решений.
    """
    from ..decision.model import Decision
    from ..decision.store import DecisionStore

    st = store or DecisionStore()
    d = Decision(
        id=directive.directive_id,
        created_at=directive.created_at,
        geo=geo,
        product_ref=product_ref,
        decision_text=directive.headline,
        forecast_id=directive.forecast_id,
    )
    return st.append_decision(d)


def settle_move(prediction_id: str, actual_dprofit: float, *, geo: str,
                store: Any = None, observed_at: Optional[float] = None,
                verdict: str = "") -> Dict[str, Any]:
    """Закрыть прогноз хода фактом. Возвращает сводку по паре.

    ``verdict='no_data'`` означает «проверить было нечем». Такой исход в леджер
    НЕ пишется вовсе: пара прогноз↔факт не создаётся, и обучение её не увидит.
    Записать нулевой факт там, где измерения не было, — самый дорогой из тихих
    отказов: модель уверенно выучивает провал, которого не происходило.
    """
    from ..decision.model import OutcomeRecord
    from ..decision.store import DecisionStore

    st = store or DecisionStore()
    if verdict == "no_data":
        return {"prediction_id": prediction_id, "predicted": None,
                "actual": None, "in_interval": None, "verdict": "no_data",
                "written": False,
                "note": "факта не было — пара не создана, обучение не тронуто"}

    oc = OutcomeRecord(prediction_id=prediction_id,
                       actual_yes_rate=float(actual_dprofit),
                       source=verdict or "manual")
    if observed_at is not None:
        oc.observed_at = float(observed_at)
    st.append_outcome(geo, oc)
    fc = st.find_forecast(geo, prediction_id)
    return {"prediction_id": prediction_id,
            "predicted": (fc.equilibrium_yes_rate if fc else None),
            "actual": float(actual_dprofit),
            "in_interval": (None if fc is None or fc.interval_high <= fc.interval_low
                            else fc.interval_low <= actual_dprofit <= fc.interval_high),
            "verdict": verdict, "written": True}


def strategic_accuracy(geo: str, store: Any = None) -> Dict[str, Any]:
    """Точность СТРАТЕГИЧЕСКИХ прогнозов отдельно от продуктовых.

    Смешивать их нельзя: у них разные горизонты и разная природа ошибки, и
    общая цифра точности не означала бы ничего ни для одного из двух.
    """
    from ..decision.store import DecisionStore

    st = store or DecisionStore()
    pairs = [(f, o) for f, o in st.load_pairs(geo)
             if f.decision_class == DECISION_CLASS]
    n = len(pairs)
    if n == 0:
        return {"geo": geo.upper(), "n_pairs": 0, "mape": None,
                "coverage": None, "coverage_n": 0,
                "note": "закрытых стратегических прогнозов нет"}
    mape = sum(o.abs_pct_error for _f, o in pairs) / n
    calibrated = [(f, o) for f, o in pairs if f.interval_high > f.interval_low]
    cov = (sum(1 for f, o in calibrated
               if f.interval_low <= o.actual_yes_rate <= f.interval_high)
           / len(calibrated)) if calibrated else None
    return {"geo": geo.upper(), "n_pairs": n, "mape": round(mape, 4),
            "coverage": round(cov, 4) if cov is not None else None,
            "coverage_n": len(calibrated),
            "note": "только записи класса %s" % DECISION_CLASS}


__all__ = ["record_move", "record_directive", "settle_move",
           "strategic_accuracy", "DECISION_CLASS"]
