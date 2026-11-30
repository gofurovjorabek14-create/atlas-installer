"""L1 — структурная причинная модель: контрфактика + идентифицируемость.

Надстройка над уже существующим причинным слоем (``causal/``), движок НЕ меняется:

* **Контрфактика (ринг 3 Перла)** — для ДЕТЕРМИНИРОВАННОГО SCM «абдукция» тривиальна:
  экзогенный шум = сами агенты (фиксированная популяция). Значит контрфактический
  исход = точное переигрывание того же движка при do-интервенции над рутами на той
  же подвыборке. Разница с фактическим миром измеряет эффект интервенции «для этих же
  единиц» — это именно ринг 3, а не ринг 2 (усреднённая интервенция).
* **Идентифицируемость** — backdoor/frontdoor-критерий на графе механизмов: даёт
  корректирующее множество или честно сообщает «не идентифицируемо» (эндогенные
  рыночные руты — результат равновесия, направление не идентифицируется).

Всё детерминировано и без сети.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from ..causal import graph
from ..causal.attribution import pinned_subsample


# ==========================================================================
# Контрфактика (ринг 3)
# ==========================================================================
def counterfactual(agents: List[Any], base_scenario, base_product,
                   evidence: Dict[str, float], intervention: Dict[str, float],
                   income_ref_map: Optional[Dict[str, float]] = None,
                   trust0: float = 0.5) -> Dict[str, Any]:
    """«Что было бы с ЭТИМИ агентами, если бы do(intervention), при факте evidence».

    ``evidence`` — наблюдаемые значения рутов (фактический мир поверх baseline);
    ``intervention`` — do-переопределения рутов. Возвращает фактический и
    контрфактический исход на ОДНОЙ подвыборке (детерминизм) и их разность."""
    baseline = graph.reference_vector()
    sub = pinned_subsample(agents)
    factual_world = {**baseline, **evidence}
    cf_world = {**factual_world, **intervention}      # do(): жёсткое переопределение
    y_fact = graph.eval_world(sub, base_scenario, base_product, factual_world,
                              income_ref_map, trust0)
    y_cf = graph.eval_world(sub, base_scenario, base_product, cf_world,
                            income_ref_map, trust0)
    endo_hit = sorted(r for r in intervention if graph.is_endogenous(r))
    return {
        "factual_yes": round(y_fact, 6),
        "counterfactual_yes": round(y_cf, 6),
        "delta": round(y_cf - y_fact, 6),
        "evidence": {k: round(float(v), 6) for k, v in evidence.items()},
        "intervention": {k: round(float(v), 6) for k, v in intervention.items()},
        "endogenous_intervened": endo_hit,
        "note": ("детерминированный SCM: контрфактика = переигрывание движка на той же "
                 "подвыборке (единицы фиксированы)"
                 + ("; интервенция на эндогенный рут — pinned (без переравновешивания)"
                    if endo_hit else "")),
    }


# ==========================================================================
# Идентифицируемость (backdoor / frontdoor)
# ==========================================================================
def _reachable(src: str, dst: str, children: Dict[str, Set[str]]) -> bool:
    seen: Set[str] = set()
    stack = [src]
    while stack:
        n = stack.pop()
        if n == dst and n != src:
            return True
        for c in children.get(n, ()):  # noqa
            if c not in seen:
                seen.add(c)
                stack.append(c)
    # отдельно проверяем прямое ребро src->dst
    return dst in children.get(src, set())


def _descendants(node: str, children: Dict[str, Set[str]]) -> Set[str]:
    seen: Set[str] = set()
    stack = list(children.get(node, set()))
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(children.get(n, set()))
    return seen


def identify(cause: str, effect: str,
             edges: Optional[List[Tuple[str, str]]] = None,
             endogenous: Optional[Set[str]] = None) -> Dict[str, Any]:
    """Идентифицируем ли причинный эффект ``cause→effect`` на данном графе.

    ``edges`` — рёбра (причина, следствие); по умолчанию берутся из графа движка
    (root→channel + channel→yes_rate). ``endogenous`` — руты-результаты равновесия
    (по умолчанию ``graph.FORCED_ENDOGENOUS``): их направление не идентифицируется."""
    if edges is None:
        edges = _default_edges()
    endogenous = set(endogenous if endogenous is not None
                     else graph.FORCED_ENDOGENOUS)

    parents: Dict[str, Set[str]] = {}
    children: Dict[str, Set[str]] = {}
    for s, d in edges:
        children.setdefault(s, set()).add(d)
        parents.setdefault(d, set()).add(s)

    if cause in endogenous:
        return {"identifiable": False, "criterion": "none", "adjustment_set": [],
                "reason": "эндогенная причина (равновесие) — направление не "
                          "идентифицируемо"}
    if not _reachable(cause, effect, children):
        return {"identifiable": False, "criterion": "none", "adjustment_set": [],
                "reason": "нет направленного пути причина→следствие"}

    backdoor_sources = parents.get(cause, set())
    if not backdoor_sources:
        return {"identifiable": True, "criterion": "backdoor", "adjustment_set": [],
                "reason": "причина экзогенна — задних путей нет, эффект идентифицируем"}

    # корректируем на родителей причины, кроме потомков следствия (не открыть коллайдер
    # и не кондиционировать пост-обработку)
    eff_desc = _descendants(effect, children)
    adj = sorted(p for p in backdoor_sources if p not in eff_desc and p != effect)
    return {"identifiable": True, "criterion": "backdoor", "adjustment_set": adj,
            "reason": "задние пути блокируются корректировкой на родителей причины"}


def _default_edges() -> List[Tuple[str, str]]:
    """Рёбра графа движка: root→channel и channel→yes_rate (сток)."""
    edges: List[Tuple[str, str]] = []
    for root, chans in graph.CAUSAL_EDGES.items():
        for (channel, _param, _prop) in chans:
            edges.append((root, channel))
            edges.append((channel, "yes_rate"))
    return edges


__all__ = ["counterfactual", "identify"]
