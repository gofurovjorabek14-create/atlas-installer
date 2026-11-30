"""Наблюдаемость единого privacy-контура — обезличенные метрики для всех платформ.

Один фасад операционных метрик на весь общий скелет (`ContourMetrics`): счётчики
прошедших/отброшенных событий по источнику/классу/причине, псевдонимизации,
проверки согласия, приёмы в накопитель, таймеры латентности. Только stdlib.

Проводка в `UnifiedPipeline`/`ConsentGate`/`GlobalSink` — follow-up (см. docstring
`observability.metrics`), чтобы не пересечься с идущей оптимизацией горячего пути.
"""
from iki_core.observability.metrics import (DEFAULT_NAMESPACE, ContourMetrics,
                                            IdentityLabelForbidden, LatencyTimer)

__all__ = ["ContourMetrics", "LatencyTimer", "IdentityLabelForbidden", "DEFAULT_NAMESPACE"]
