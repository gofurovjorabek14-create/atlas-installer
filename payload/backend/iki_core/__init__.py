"""iki_core — общий privacy-фундамент единой платформы (уровень 1 гармонизации).

Единый язык событий (events), единый consent, единая псевдонимизация, единая
k-анонимность, единый накопитель (sink), общий bootstrap моделей и общие
privacy-инварианты — от них питаются все платформы (телефоны, видео/аудио
локаторы, Iki), не дублируя эти контуры.
"""
from iki_core.events import CanonicalEvent, DataSource, PrivacyClass
from iki_core.pipeline import PipelineResult, UnifiedPipeline

__all__ = ["CanonicalEvent", "DataSource", "PrivacyClass", "PipelineResult", "UnifiedPipeline"]
