"""Сборка ``Report.brain`` — read-only оркестрация слоёв «Мозга» над сценарием.

Точка входа для ``pipeline.py`` под флагом ``IKI_BRAIN``. НИЧЕГО не пишет
(инференс отделён от обучения): читает активный граф механизмов (пинит версию),
считает контрфактику и идентифицируемость (L1), сводит перспективы (L2) и делает
read-only превью предохранителей (L3) — не персистит. Детерминированно.

Наружу (в .docx/.html пользователю) это не выносит ссылок на книги (принцип 1):
поле ``brain`` — внутренний слой отчёта/дэшборда.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..causal import graph
from .schema import CANDIDATE, REFERENCE, PROMOTED, RETIRED
from .stores import MechanismStore
from .seed import seed_graph
from . import scm, lenses, safeguards, integrate, cascade


def _level_counts(mechs) -> Dict[str, int]:
    return {lvl: sum(m.confidence == lvl for m in mechs)
            for lvl in (CANDIDATE, REFERENCE, PROMOTED, RETIRED)}


def _roots_from_scenario(base_scenario, roots: Optional[Dict[str, float]]
                         ) -> Dict[str, float]:
    rv = graph.reference_vector()
    if roots:
        rv.update({k: float(v) for k, v in roots.items() if k in rv})
    pc = getattr(base_scenario, "price_change", None)
    if pc is not None:
        rv["price_change"] = float(pc)
    # Живое макро-состояние входит в сценарий наравне с рутами движка. Без
    # этого механизм, выученный макро-контуром из реальных исходов, доходил до
    # уровня reference и всё равно молчал: его причина — ключ macro.*, которого
    # в рут-векторе не бывало никогда, значит вклад тождественно ноль.
    # Пустое состояние (нет живых предупреждений) не меняет вектор ни на бит —
    # поэтому впрыск включён всегда и проявляется ровно тогда, когда снаружи
    # действительно что-то происходит. См. iki/macro/state.py.
    try:
        from ..macro.state import inject
        rv = inject(rv)
    except Exception:
        pass          # контур макро-разведки не условие работы прогноза
    return rv


def build_brain_report(agents: List[Any], base_scenario, product,
                       income_ref_map: Optional[Dict[str, float]] = None,
                       roots: Optional[Dict[str, float]] = None,
                       geo: str = "", product_ref: str = "",
                       decision_text: str = "",
                       store_root: Optional[str] = None) -> Dict[str, Any]:
    """Собрать внутренний слой рассуждения «Мозга» для отчёта (read-only)."""
    # L0: активный граф механизмов (пинним версию). Пусто → детерминированный
    # костяк in-memory (не публикуем: инференс не тренирует).
    ms = MechanismStore(store_root)
    version = ms.active_version()
    mechs = ms.load_active()
    graph_source = "active"
    if not mechs:
        mechs = seed_graph()
        version = "seed(unpublished)"
        graph_source = "seed"

    rv = _roots_from_scenario(base_scenario, roots)

    # L1: идентифицируемость основного канала решения + контрфактика «почему»
    identify = scm.identify("price_change", "yes_rate")
    counterfactual: Dict[str, Any] = {}
    if agents:
        # do(price_change = 0): что было бы без ценового рычага — атрибуция «почему»
        evidence = {"price_change": rv.get("price_change", 0.0)}
        counterfactual = scm.counterfactual(
            agents, base_scenario, product, evidence,
            intervention={"price_change": 0.0},
            income_ref_map=income_ref_map)

    # L2: мульти-линзовый ансамбль; конфликт = сигнал
    ensemble = lenses.run_ensemble(mechs, rv)

    # Слияние: движок как одна из линз → единый прогноз + мосты противоречий.
    # Аддитивно и обратимо; при OFF модуль не грузится, поле не surface-ится.
    unified = integrate.fuse(agents, base_scenario, product, rv, mechs,
                             ensemble, income_ref_map)

    # Каскад: решение → состояния → акторы → агенты (книжные передаточные цепочки)
    cascade_trace = cascade.trace(mechs, rv)

    # L3: read-only превью предохранителей над кандидатами (не персистим)
    context = {"edges": scm._default_edges()}
    candidates = [m for m in mechs if m.confidence == CANDIDATE]
    screened = safeguards.screen_graph(candidates, context)
    safeguards_preview = {
        "candidates_checked": len(candidates),
        "would_pass_reference": sum(m.confidence == REFERENCE for m in screened),
        "would_retire": sum(m.confidence == RETIRED for m in screened),
        "note": "read-only превью L3: реальный переход уровней делает тренер (L4), не инференс",
    }

    return {
        "enabled": True,
        "graph_version": version,
        "graph_source": graph_source,
        "n_mechanisms": len(mechs),
        "levels": _level_counts(mechs),
        "causal": {"identifiability": identify, "counterfactual": counterfactual},
        "lenses": ensemble,
        "unified": unified,
        "cascade": cascade_trace,
        "safeguards_preview": safeguards_preview,
        "provenance_note": ("кандидаты инертны: влияют на выдачу только после "
                            "предохранителей (reference) и подтверждения исходами (promoted)"),
    }


__all__ = ["build_brain_report"]
