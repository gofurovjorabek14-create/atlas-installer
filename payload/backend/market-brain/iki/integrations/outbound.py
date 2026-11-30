"""Исходящие интеграции — Iki → внешние системы (интеграционная готовность в обе стороны).

Симметрично governed-приёму: результаты Iki (флаги, прогнозы, лиды) выталкиваются во
внешние системы через инъектируемый транспорт (вебхук/файл/очередь) с провенансом.
Транспорт инъектируется — офлайн-тестируемо; реальные драйверы подключаются в тот же
интерфейс. Детерминированно.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional

from ..wde.model import content_hash


class Sink(ABC):
    """Контракт исходящего приёмника: отправить пакет записей наружу."""

    @abstractmethod
    def emit(self, records: List[Dict[str, Any]], topic: str = "") -> Dict[str, Any]:
        ...


class WebhookSink(Sink):
    """Push во внешний вебхук/API: ``transport(url, payload_json)`` инъектится."""

    def __init__(self, url: str, transport: Callable[[str, str], Any]):
        self.url = url
        self._transport = transport

    def emit(self, records: List[Dict[str, Any]], topic: str = "") -> Dict[str, Any]:
        payload = json.dumps({"topic": topic, "records": records},
                             ensure_ascii=False, separators=(",", ":"))
        self._transport(self.url, payload)
        return {"sent": len(records), "topic": topic, "url": self.url,
                "batch_id": "ob_" + content_hash(topic, records)[:14]}


class CallableSink(Sink):
    """Внутренний приёмник: вызвать функцию (для тестов/встроенных пайплайнов)."""

    def __init__(self, fn: Callable[[List[Dict[str, Any]], str], Any]):
        self._fn = fn

    def emit(self, records: List[Dict[str, Any]], topic: str = "") -> Dict[str, Any]:
        self._fn(records, topic)
        return {"sent": len(records), "topic": topic}


class Publisher:
    """Публикация результатов Iki в набор приёмников (fan-out) с провенансом."""

    def __init__(self, sinks: Optional[List[Sink]] = None):
        self.sinks: List[Sink] = list(sinks or [])

    def add(self, sink: Sink) -> None:
        self.sinks.append(sink)

    def publish(self, records: List[Dict[str, Any]], topic: str = "",
                provenance: str = "iki") -> Dict[str, Any]:
        stamped = [{**r, "_source": provenance} for r in records]
        results = [s.emit(stamped, topic) for s in self.sinks]
        return {"topic": topic, "n_records": len(records),
                "sinks": len(self.sinks), "results": results}


__all__ = ["Sink", "WebhookSink", "CallableSink", "Publisher"]
