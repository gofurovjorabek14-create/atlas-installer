"""Единый фасад платформы Iki — одна точка входа во все способности (SDK).

Композиция подсистем с ленивыми импортами: рассуждение/симуляция, приём/масштаб,
онтология, домены, прозрачность, исходящие интеграции. Делает Iki интеграционно-
готовой: внешняя система работает с одним стабильным SDK, не зная внутренней структуры.
Ничего не меняет в потоке — только компонует существующее за флагами.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class Platform:
    """Единый SDK Iki: рассуждение, симуляция, приём, домены, интеграции, объяснение."""

    # -- Рассуждение и симуляция ------------------------------------------
    def reason(self, query: str, consent: bool, **kw) -> Dict[str, Any]:
        """Автопилот: запрос+согласие → авто-параметры, прогноз, инсайт."""
        from ..autopilot import answer
        return answer(query, consent, **kw)

    def explain(self, brain_report: Dict[str, Any], mechanisms=None) -> Dict[str, Any]:
        """Стеклянный ящик: полный лайндж рассуждения (механизмы→каскад→мосты)."""
        from ..explain import build_trace
        return build_trace(brain_report, mechanisms).to_dict()

    def brain_report(self, agents, scenario, product, **kw) -> Dict[str, Any]:
        from ..brain import build_brain_report
        return build_brain_report(agents, scenario, product, **kw)

    # -- Приём и масштаб ---------------------------------------------------
    def ingest(self, source, dataset: str, key_field: str, n_shards: int = 16,
               store_root: Optional[str] = None, **kw) -> Dict[str, Any]:
        """Партиционированный приём грязных данных с ограниченной памятью."""
        from ..scale import (LocalObjectStore, HashPartitioner, IngestChannel, Catalog)
        store = LocalObjectStore(store_root)
        ch = IngestChannel(store, HashPartitioner(key_field, n_shards),
                           catalog=Catalog(store_root))
        return ch.ingest(source, dataset, **kw)

    def process(self, dataset: str, store_root: Optional[str] = None):
        from ..scale import LocalObjectStore, PartitionedProcessor
        return PartitionedProcessor(LocalObjectStore(store_root))

    # -- Домены ------------------------------------------------------------
    def finint_scan(self, graph, operator: str, mandate: str, case_ref: str, **kw):
        from ..finint.engine import FinIntEngine
        return FinIntEngine().scan(graph, operator, mandate, case_ref, **kw)

    def investigate(self, linkgraph, operator: str, mandate: str, case_ref: str, **kw):
        from ..linkgraph.engine import InvestigationEngine
        return InvestigationEngine().scan(linkgraph, operator, mandate, case_ref, **kw)

    def forecast_demand(self, region, horizon: int = 7) -> Dict[str, Any]:
        from ..response.plan import forecast_demand
        return forecast_demand(region, horizon)

    def allocate(self, supply: int, regions, resource: str = "beds") -> Dict[str, Any]:
        from ..response.plan import allocate
        return allocate(supply, regions, resource)

    def predict_asset(self, asset) -> Dict[str, Any]:
        from ..industry.predict import failure_risk
        return failure_risk(asset)

    def supplier_drift(self, supplier) -> Dict[str, Any]:
        from ..industry.predict import supplier_drift
        return supplier_drift(supplier)

    # -- Исходящие интеграции ---------------------------------------------
    def publisher(self, sinks=None):
        from ..integrations.outbound import Publisher
        return Publisher(sinks)

    # -- Самоописание платформы -------------------------------------------
    def capabilities(self) -> List[Dict[str, Any]]:
        from .capabilities import catalog
        return catalog()

    def coverage(self) -> Dict[str, Any]:
        from .capabilities import coverage
        return coverage()


__all__ = ["Platform"]
