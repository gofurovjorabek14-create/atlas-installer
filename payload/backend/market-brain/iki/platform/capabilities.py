"""Каталог возможностей платформы Iki — широта явно + честная оценка покрытия.

Перечисляет способности Iki по функциональным областям Palantir и считает покрытие
ПРОЗРАЧНО (built=1.0, partial=0.5, planned=0.0) — не маркетинговая цифра, а
воспроизводимый расчёт. Делает Iki самоописываемой платформой (discoverable surface).
"""

from __future__ import annotations

from typing import Any, Dict, List

BUILT, PARTIAL, PLANNED = "built", "partial", "planned"
_W = {BUILT: 1.0, PARTIAL: 0.5, PLANNED: 0.0}

#: (область, способность, модуль, статус, аналог в Palantir)
CAPABILITIES: List[Dict[str, Any]] = [
    # -- Интеграция данных --------------------------------------------------
    ("data_integration", "governed inbound connectors", "integrations", PARTIAL,
     "Foundry connectors"),
    ("data_integration", "partitioned bounded-memory ingest", "scale.channel", BUILT,
     "Foundry data pipelines"),
    ("data_integration", "dirty-data cleaning/normalization", "scale.clean", BUILT,
     "Foundry data health/transforms"),
    ("data_integration", "outbound integration (push)", "integrations.outbound", BUILT,
     "Foundry actions/webhooks"),
    ("data_integration", "real backend drivers (S3/Kafka/Spark)", "scale.ports", PLANNED,
     "Foundry connector library"),
    # -- Онтология ----------------------------------------------------------
    ("ontology", "typed objects/links/actions", "ontology", BUILT, "Foundry Ontology"),
    ("ontology", "kinetic actions → simulation + write-back", "ontology.kinetic", BUILT,
     "Ontology actions"),
    ("ontology", "immutable versioning + lineage of objects", "ontology.store", BUILT,
     "Foundry object versioning"),
    ("ontology", "entity resolution", "finint.resolve", PARTIAL, "Foundry ER"),
    # -- Каталог/лайндж -----------------------------------------------------
    ("catalog_lineage", "dataset catalog + lineage", "scale.catalog", BUILT,
     "Foundry data lineage"),
    ("catalog_lineage", "reasoning lineage (glass box)", "explain", BUILT,
     "(нет прямого аналога)"),
    # -- Аналитика/рассуждение (сильная сторона) ----------------------------
    ("reasoning", "causal engine (counterfactual/identify)", "brain.scm", BUILT,
     "(нет — уникально)"),
    ("reasoning", "multi-lens epistemic ensemble", "brain.lenses", BUILT,
     "(нет — уникально)"),
    ("reasoning", "anti-self-deception safeguards + ladder", "brain.safeguards", BUILT,
     "(нет — уникально)"),
    ("reasoning", "outcome-attribution learning (L4)", "brain.apprentice", BUILT,
     "(нет — уникально)"),
    ("simulation", "economic reaction simulation", "engine+agents", BUILT,
     "(нет нативно)"),
    ("simulation", "temporal cascade (decision→actors→agents)", "brain.cascade", BUILT,
     "(нет нативно)"),
    ("simulation", "strategy resolver (query→levers)", "intake.resolver", BUILT,
     "(нет нативно)"),
    # -- Домены -------------------------------------------------------------
    ("domain_apps", "financial intelligence / AML", "finint", BUILT, "Foundry finance"),
    ("domain_apps", "law-enforcement link analysis", "linkgraph", BUILT, "Gotham"),
    ("domain_apps", "healthcare response/allocation", "response", BUILT, "Foundry health"),
    ("domain_apps", "industry maintenance/SCM", "industry", BUILT, "Foundry manufacturing"),
    ("domain_apps", "procurement/allocation integrity", "integrity", BUILT,
     "Foundry investigations"),
    # -- Приложения/воркфлоу/безопасность/деплой (слабые/пробелы) -----------
    ("workflows", "pipeline orchestration", "pipeline", PARTIAL, "Foundry pipelines"),
    ("workflows", "no/low-code workflow builder", "-", PLANNED, "Foundry workflows"),
    ("applications", "app-building for non-engineers + UI", "-", PLANNED, "Foundry apps"),
    ("security", "mandate-gate + immutable audit", "finint.audit", PARTIAL,
     "Foundry access controls"),
    ("security", "RBAC / purpose-based access / certs", "-", PLANNED, "FedRAMP/IL, RBAC"),
    ("deployment", "air-gapped/on-prem continuous deploy", "-", PLANNED, "Apollo"),
    ("deployment", "multi-tenant scale/HA", "-", PLANNED, "Foundry infra"),
    # -- Инвариант ----------------------------------------------------------
    ("platform", "deterministic + byte-invariant + offline", "config flags", BUILT,
     "(частично — уникальная дисциплина)"),
    ("platform", "unified SDK/facade", "platform", BUILT, "Foundry SDK/APIs"),
]


def catalog() -> List[Dict[str, Any]]:
    return [{"area": a, "capability": c, "module": m, "status": s,
             "palantir_analog": p} for (a, c, m, s, p) in CAPABILITIES]


def coverage() -> Dict[str, Any]:
    """Прозрачное покрытие по областям и в целом (built=1, partial=0.5, planned=0)."""
    by_area: Dict[str, List[float]] = {}
    for (a, _c, _m, s, _p) in CAPABILITIES:
        by_area.setdefault(a, []).append(_W[s])
    area_cov = {a: round(sum(v) / len(v), 3) for a, v in by_area.items()}
    overall = round(sum(_W[s] for (_a, _c, _m, s, _p) in CAPABILITIES) / len(CAPABILITIES), 3)
    counts = {st: sum(1 for (*_x, s, _p) in CAPABILITIES if s == st)
              for st in (BUILT, PARTIAL, PLANNED)}
    return {"overall_coverage": overall, "by_area": area_cov, "counts": counts,
            "note": ("покрытие ФУНКЦИОНАЛЬНОЙ широты, НЕ зрелости/масштаба/трек-рекорда; "
                     "built≠production-ready — см. честные оговорки")}


__all__ = ["catalog", "coverage", "CAPABILITIES", "BUILT", "PARTIAL", "PLANNED"]
