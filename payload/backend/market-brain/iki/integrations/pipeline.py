"""Конвейер приёма → онтология → авто-симуляция.

Замыкает цепочку слоёв: данные из авторизованной платформы принимаются
(governance), проецируются в объекты онтологии и — если задано авто-действие —
СРАЗУ пересчитывают прогноз каскад-симуляцией и пишут его обратно в объект.
Приём данных клиента моментально обновляет прогнозы.

Детерминированно; симулятор инъектируется (тесты — стаб, прод — движок+«Мозг»).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from .runtime import IntegrationHub
from .schema import IntegrationBinding


class IngestPipeline:
    """Приём по биндингу → объекты онтологии → (опц.) авто-действие с симуляцией."""

    def __init__(self, hub: IntegrationHub, ontology,
                 simulator: Optional[Callable] = None):
        self.hub = hub
        self.ontology = ontology
        self.simulator = simulator

    def _ensure_object_type_registered(self, binding: IntegrationBinding) -> None:
        """Зарегистрировать тип объекта из авто-маппинга, если он ещё не известен
        онтологии этого рантайма.

        ``autobind.infer_binding`` синтезирует ``target_object_type`` (например,
        "LoanRecord" для кредитного портфеля) через ``induce_object_type``, но
        сам его нигде не регистрирует. До этой правки biнding с любым типом,
        кроме предзасеянных Asset/CreditMarket/Portfolio (см. ontology/seed.py),
        падал в ``Ontology.create_object`` с ``ValueError: неизвестный тип
        объекта`` — приём авто-маппленных данных клиента не работал вообще,
        независимо от языка."""
        type_key = binding.target_object_type
        if not type_key or type_key in self.ontology.object_types:
            return
        from .autobind import induce_object_type
        fields = [
            (m.target_prop, "number" if m.transform == "to_number" else "string",
             m.is_pii)
            for m in binding.field_map
        ]
        self.ontology.register_object_type(induce_object_type(type_key, fields))

    def run(self, binding: IntegrationBinding, transport: Any,
            auto_action: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_object_type_registered(binding)
        # Проекция в онтологию читает записи отчёта — просим их явно.
        report = self.hub.sync(binding, transport, собирать_записи=True)
        objs = self.hub.to_ontology_objects(
            report, self.ontology, binding.target_object_type, binding.pk_field)

        forecasts: List[Dict[str, Any]] = []
        if auto_action and objs:
            at = self.ontology.action_types.get(auto_action)
            if at is None:
                raise ValueError(f"неизвестное авто-действие '{auto_action}'")
            for obj in objs:
                if at.target_type != obj.type_key:
                    continue
                res = self.ontology.apply_action(
                    auto_action, obj.oid, simulator=self.simulator)
                o = res["object"]
                forecasts.append({
                    "oid": o.oid, "pk": o.pk,
                    "forecast_yes_rate": o.props.get("forecast_yes_rate"),
                    "health_score": o.props.get("health_score"),
                    "consensus": o.props.get("consensus"),
                    "diff": res["diff"]})

        return {
            "binding_id": binding.binding_id,
            "ingest": {"accepted": report.accepted, "rejected": report.rejected,
                       "reasons": report.reasons,
                       "pii_fields": sorted(set(report.pii_fields_seen)),
                       "note": report.note},
            "objects": [{"oid": o.oid, "pk": o.pk, "type": o.type_key} for o in objs],
            "auto_action": auto_action,
            "forecasts": forecasts,
        }


def ingest_and_forecast(binding: IntegrationBinding, rows: Any,
                        simulator: Optional[Callable] = None,
                        store_root: Optional[str] = None,
                        n: int = 800) -> Dict[str, Any]:
    """Удобная связка для API: принять rows → CreditMarket-объекты → UpdateForecast.

    Строит типизированную онтологию (типы seed) во временном сторе, принимает данные,
    проецирует в объекты и пересчитывает прогноз. ``simulator`` по умолчанию —
    движок+«Мозг» (требует ``IKI_BRAIN``); тесты подставляют стаб.
    """
    import tempfile
    from ..ontology.kinetic import Ontology
    from ..ontology.store import OntologyStore
    from ..ontology.seed import register_types
    from .store import IntegrationStore

    if simulator is None:
        from ..ontology import default_simulator
        simulator = default_simulator(n=n)

    onto = Ontology(store=OntologyStore(store_root or tempfile.mkdtemp()),
                    simulator=simulator)
    register_types(onto)
    hub = IntegrationHub(store=IntegrationStore(store_root or tempfile.mkdtemp()))
    pipe = IngestPipeline(hub, onto, simulator=simulator)
    auto = "UpdateForecast" if binding.target_object_type == "CreditMarket" else None
    return pipe.run(binding, rows, auto_action=auto)


__all__ = ["IngestPipeline", "ingest_and_forecast"]
