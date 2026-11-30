"""L4 — петля ученичества: захват уроков Claude → стейджинг → предохранители →
промоция по реальным исходам.

Жёсткий принцип 4: вывод Claude входит как КАНДИДАТ (низкая уверенность,
провенанс «научено, не проверено»), НИКОГДА как готовое знание. Промоция в знание
(``reference → promoted``) — только после подтверждения фактическими исходами
леджера (``decision.store``). Арбитр — наполненный леджер; где исход не приходит,
кандидат навсегда остаётся справочной гипотезой (``reference``).

Обучение отделено от инференса: тренер публикует новую версию графа механизмов,
инференс пинит активную версию на прогон (детерминизм цел).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .schema import (Mechanism, Lesson, Provenance,
                     CANDIDATE, REFERENCE, PROMOTED, RETIRED, can_transition)
from .stores import MechanismStore, LessonStore
from . import safeguards
from ..causal import graph

_MIN_OUTCOMES = 20        # минимум пар прогноз↔факт для промоции
_MIN_CORR = 0.2           # порог |корреляции| причина↔исход для под/опровержения

_CHANNEL_TO_YES = {
    "yes_rate": +1, "base": +1, "income": +1, "feat": +1,
    "price": -1, "risk": -1, "afford": -1, "comply": -1, "substitutes": -1,
}


# ==========================================================================
# 1. Захват урока
# ==========================================================================
def capture(call_site: str, scenario_hash: str, structured_output: Dict[str, Any],
            lenses_used: Optional[List[int]] = None,
            mechanisms_touched: Optional[List[str]] = None,
            input_digest: str = "", store: Optional[LessonStore] = None,
            extractor: str = "claude") -> Lesson:
    """Захватить рабочий вывод Claude как урок-КАНДИДАТ (провенанс «не проверено»)."""
    lesson = Lesson(
        call_site=call_site, scenario_hash=scenario_hash,
        input_digest=input_digest, structured_output=structured_output,
        lenses_used=list(lenses_used or []),
        mechanisms_touched=list(mechanisms_touched or []),
        confidence=CANDIDATE,
        provenance=Provenance(origin="claude_lesson", extractor=extractor,
                              verified_by="none",
                              note="научено Claude в рабочем потоке, не проверено"))
    (store or LessonStore()).append(lesson)
    return lesson


# ==========================================================================
# 2. Стейджинг механизма из урока
# ==========================================================================
def stage_mechanism(lesson: Lesson) -> Optional[Mechanism]:
    """Перевести структурный вывод урока в типизированный механизм-КАНДИДАТ.

    Ожидает в ``structured_output`` поля cause_key/effect_key (+ sign/form/…).
    Нет причинной структуры — урок остаётся справочным, механизм не порождается."""
    so = lesson.structured_output or {}
    cause, effect = so.get("cause_key"), so.get("effect_key")
    if not cause or not effect:
        return None
    prov = Provenance(origin="claude_lesson", extractor=lesson.provenance.extractor,
                      verified_by="none", evidence_refs=[lesson.id],
                      source_ref=lesson.call_site,
                      note="стейджинг из урока Claude — кандидат, не проверено")
    return Mechanism(
        cause_key=str(cause), effect_key=str(effect),
        discipline=int(so.get("discipline", 15)),
        mtype=str(so.get("mtype", "generic")), sign=int(so.get("sign", 0)),
        form=str(so.get("form", "linear")),
        magnitude=so.get("magnitude"), magnitude_sd=so.get("magnitude_sd"),
        confidence=CANDIDATE, provenance=prov)


# ==========================================================================
# 3. Скрининг предохранителями (candidate → reference | retired) и публикация
# ==========================================================================
def screen_and_publish(mechs: List[Mechanism],
                       context: Optional[Dict[str, Any]] = None,
                       store: Optional[MechanismStore] = None) -> Dict[str, Any]:
    """Прогнать кандидатов через L3-гейт и опубликовать НОВУЮ версию графа."""
    screened = safeguards.screen_graph(mechs, context)
    store = store or MechanismStore()
    version = store.publish(screened)
    return {"version": version,
            "reference": sum(m.confidence == REFERENCE for m in screened),
            "retired": sum(m.confidence == RETIRED for m in screened),
            "candidate": sum(m.confidence == CANDIDATE for m in screened)}


# ==========================================================================
# 4. Промоция по реальным исходам (reference → promoted)
# ==========================================================================
def _expected_sign(m: Mechanism) -> int:
    pol = _CHANNEL_TO_YES.get(m.effect_key, 0)
    return m.sign * pol if (m.sign and pol) else 0


def _corr(xs: List[float], ys: List[float]) -> float:
    from .methods import _pearson
    return _pearson(xs, ys)


def promote_from_outcomes(geo: str, product_ref: str,
                          mechanism_store: Optional[MechanismStore] = None,
                          decision_store=None) -> Dict[str, Any]:
    """Промотировать reference-механизмы, подтверждённые исходами леджера.

    Для рут-механизмов сверяем знак связи «отклонение причины ↔ фактический исход»
    с приором. Совпал и |corr|≥порога при n≥минимума → promoted. Противоположный
    и значимый → retired. Иначе остаётся reference (нет подтверждения ≠ опровержение).

    **Зависимость:** пустой леджер исходов → промоций нет, всё остаётся reference."""
    from ..decision.store import DecisionStore
    mechanism_store = mechanism_store or MechanismStore()
    decision_store = decision_store or DecisionStore()

    active = mechanism_store.load_active()
    pairs = decision_store.load_pairs(geo, product_ref=product_ref)
    usable = [(fc, oc) for fc, oc in pairs if getattr(fc, "root_vector", None)]
    base = graph.reference_vector()

    result = {"geo": geo.upper(), "product_ref": product_ref,
              "n_outcomes": len(usable), "promoted": [], "retired": [],
              "unchanged": [], "status": "ok"}
    if len(usable) < _MIN_OUTCOMES:
        result["status"] = "insufficient_outcomes"
        result["note"] = (f"нужно ≥{_MIN_OUTCOMES} исходов с рут-вектором; "
                          f"есть {len(usable)} — механизмы остаются reference")
        return result

    changed = False
    new_graph: List[Mechanism] = []
    for m in active:
        if m.confidence != REFERENCE or m.cause_key not in base:
            new_graph.append(m)
            if m.confidence == REFERENCE:
                result["unchanged"].append(m.id)
            continue
        exp = _expected_sign(m)
        xs = [float(fc.root_vector.get(m.cause_key, base[m.cause_key]) - base[m.cause_key])
              for fc, _oc in usable]
        ys = [float(oc.actual_yes_rate) for _fc, oc in usable]
        corr = _corr(xs, ys)
        out = Mechanism.from_dict(m.to_dict())
        if exp and abs(corr) >= _MIN_CORR and (corr > 0) == (exp > 0):
            if can_transition(REFERENCE, PROMOTED):
                out.confidence = PROMOTED
                out.provenance.verified_by = "outcomes"
                out.provenance.evidence_refs = [oc.prediction_id for _f, oc in usable][:10]
                out.safeguard_report = {**out.safeguard_report,
                                        "promotion": {"corr": round(corr, 4),
                                                      "n": len(usable)}}
                result["promoted"].append(m.id)
                changed = True
        elif exp and abs(corr) >= _MIN_CORR and (corr > 0) != (exp > 0):
            out.confidence = RETIRED
            out.safeguard_report = {**out.safeguard_report,
                                    "refuted_by_outcomes": {"corr": round(corr, 4),
                                                            "n": len(usable)}}
            result["retired"].append(m.id)
            changed = True
        else:
            result["unchanged"].append(m.id)
        new_graph.append(out)

    if changed:
        result["version"] = mechanism_store.publish(new_graph)
    else:
        result["version"] = mechanism_store.active_version()
    return result


# ==========================================================================
# 5. Промоция по АТРИБУЦИИ вклада механизма к исходу (reference → promoted)
#    Работает и для КНИЖНЫХ механизмов (не только рут-причин): сверяем вклад
#    механизма в прогноз с реально случившимся исходом.
# ==========================================================================
def _variance(xs: List[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mu = sum(xs) / n
    return sum((x - mu) ** 2 for x in xs) / n


def promote_by_attribution(geo: str, product_ref: str,
                           mechanism_store: Optional[MechanismStore] = None,
                           decision_store=None,
                           min_outcomes: int = _MIN_OUTCOMES,
                           min_corr: float = _MIN_CORR) -> Dict[str, Any]:
    """Промоция/ретайр reference-механизмов по сверке ИХ ВКЛАДА с исходами.

    Для каждого reference-механизма собираем его знаковый вклад в прогноз на каждом
    сценарии (``lenses.per_mechanism_contributions``) и коррелируем с фактической
    долей «да». Вклад согласуется с реальностью (|corr|≥порога, corr>0) → promoted;
    систематически противоположен (corr<0) → retired; механизм не активировался ни
    в одном сценарии (нет вариации вклада) → остаётся reference (нет свидетельства).

    В отличие от :func:`promote_from_outcomes`, замыкает петлю и для КНИЖНЫХ
    механизмов. Пустой леджер → промоций нет.
    """
    from ..decision.store import DecisionStore
    from . import lenses
    mechanism_store = mechanism_store or MechanismStore()
    decision_store = decision_store or DecisionStore()

    active = mechanism_store.load_active()
    pairs = decision_store.load_pairs(geo, product_ref=product_ref)
    usable = [(fc, oc) for fc, oc in pairs if getattr(fc, "root_vector", None)]

    result = {"geo": geo.upper(), "product_ref": product_ref,
              "n_outcomes": len(usable), "promoted": [], "retired": [],
              "unchanged": [], "inactive": [], "status": "ok"}
    if len(usable) < min_outcomes:
        result["status"] = "insufficient_outcomes"
        result["note"] = (f"нужно ≥{min_outcomes} исходов с рут-вектором; "
                          f"есть {len(usable)} — механизмы остаются reference")
        return result

    ys = [float(oc.actual_yes_rate) for _fc, oc in usable]
    contrib_by_pair = [lenses.per_mechanism_contributions(active, fc.root_vector)
                       for fc, _oc in usable]

    changed = False
    new_graph: List[Mechanism] = []
    for m in active:
        if m.confidence != REFERENCE:
            new_graph.append(m)
            continue
        xs = [cp.get(m.id, 0.0) for cp in contrib_by_pair]
        out = Mechanism.from_dict(m.to_dict())
        # «не активировался» = вклад незначим по АМПЛИТУДЕ (не только по нулевой
        # дисперсии): иначе шумовой ~1e-5 вклад проходил бы гейт и промотировал/
        # ретайрил по шуму (corr масштаб-инвариантна). code-review #22.
        if max((abs(x) for x in xs), default=0.0) < 1e-6 or _variance(xs) < 1e-12:
            result["inactive"].append(m.id)
            new_graph.append(out)
            continue
        corr = _corr(xs, ys)
        if abs(corr) >= min_corr and corr > 0:
            out.confidence = PROMOTED
            out.provenance.verified_by = "outcomes"
            out.provenance.evidence_refs = [oc.prediction_id for _f, oc in usable][:10]
            out.safeguard_report = {**out.safeguard_report,
                                    "promotion": {"attribution_corr": round(corr, 4),
                                                  "n": len(usable)}}
            result["promoted"].append(m.id)
            changed = True
        elif abs(corr) >= min_corr and corr < 0:
            out.confidence = RETIRED
            out.safeguard_report = {**out.safeguard_report,
                                    "refuted_by_outcomes": {"attribution_corr": round(corr, 4),
                                                            "n": len(usable)}}
            result["retired"].append(m.id)
            changed = True
        else:
            result["unchanged"].append(m.id)
        new_graph.append(out)

    result["version"] = (mechanism_store.publish(new_graph) if changed
                         else mechanism_store.active_version())
    return result


__all__ = ["capture", "stage_mechanism", "screen_and_publish",
           "promote_from_outcomes", "promote_by_attribution"]
