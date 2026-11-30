"""Кросс-слойная корреляция — сигналы разных слоёв по одному измерению сходятся.

Здесь начинается «наполнение друг друга»: сигнал команды (цифровой слой) +
событие зоны (физический) + рыночный сигнал (мозг) по ОДНОМУ измерению (объект/
сегмент) сшиваются в единый `CrossSignal`. Он показывает картину, которой не даёт
ни один слой в одиночку — и служит входом для обогащения мозгом (enrich.py) и для
обратной калибровки.

Всё обезличенно: сшивка идёт по измерению (site/segment), не по субъектам.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from iki_core.fusion.signals import LayerSignal


@dataclass
class CrossSignal:
    """Сигналы разных слоёв, сошедшиеся по одному измерению."""

    dimension: str
    by_layer: dict[str, list[LayerSignal]] = field(default_factory=lambda: defaultdict(list))

    @property
    def layers(self) -> set[str]:
        return set(self.by_layer)

    @property
    def is_cross_layer(self) -> bool:
        """Присутствует ≥2 слоёв — есть что сопоставлять (реальная кросс-связь)."""
        return len(self.by_layer) >= 2

    def metric_total(self, metric: str) -> float:
        return sum(s.metrics.get(metric, 0.0) for sigs in self.by_layer.values() for s in sigs)


class CrossLayerCorrelator:
    """Группирует сигналы слоёв по общему измерению → кросс-слойные связки."""

    def correlate(self, signals: list[LayerSignal]) -> list[CrossSignal]:
        by_dim: dict[str, CrossSignal] = {}
        for sig in signals:
            cs = by_dim.get(sig.dimension)
            if cs is None:
                cs = CrossSignal(dimension=sig.dimension)
                by_dim[sig.dimension] = cs
            cs.by_layer[sig.layer].append(sig)
        return [by_dim[d] for d in sorted(by_dim)]

    def cross_layer_only(self, signals: list[LayerSignal]) -> list[CrossSignal]:
        """Только те измерения, где сошлись ≥2 слоёв — настоящая взаимная связь."""
        return [cs for cs in self.correlate(signals) if cs.is_cross_layer]
