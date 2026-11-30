"""Взаимное наполнение (уровень 2) — сигналы слоёв сходятся и обогащают друг друга.

Поверх единого накопителя (уровень 1): витрины → сигналы слоёв (signals) →
кросс-слойная корреляция по общему измерению (correlate) → обогащение мозгом Iki
(enrich) → инсайт. Так компоненты «наполняют друг друга»: физика + цифра + рынок
вместе дают картину, которой нет ни у одного слоя по отдельности. Всё обезличенно.
"""

from iki_core.fusion.signals import LayerSignal, SignalFeed
from iki_core.fusion.correlate import CrossLayerCorrelator, CrossSignal
from iki_core.fusion.temporal import (
    TemporalCorrelator,
    TemporalCrossSignal,
    TemporalLink,
    temporal_correlate,
)
from iki_core.fusion.enrich import BrainEnricher, Insight, RuleBasedEnricher, build_enricher, enrich_all
from iki_core.fusion.iki_brain import (
    BrainBackend,
    IkiBrainBackend,
    IkiBrainEnricher,
    default_roots_of,
)

__all__ = [
    "LayerSignal", "SignalFeed",
    "CrossLayerCorrelator", "CrossSignal",
    # уровень 2: временнáя корреляция (место × время + lead/lag)
    "TemporalCorrelator", "TemporalCrossSignal", "TemporalLink", "temporal_correlate",
    "BrainEnricher", "Insight", "RuleBasedEnricher", "build_enricher", "enrich_all",
    # уровень 2: настоящий мозг Iki на месте заглушки
    "BrainBackend", "IkiBrainBackend", "IkiBrainEnricher", "default_roots_of",
]
