"""Сигналы слоёв — обезличенные агрегаты из накопителя как вход для мозга (уровень 2).

Уровень 1 свёл все платформы в один k-анонимный накопитель. Уровень 2 начинается
здесь: витрины накопителя превращаются в унифицированные `LayerSignal`, помеченные
СЛОЕМ (цифровой/физический/мозг), с извлечённым общим ИЗМЕРЕНИЕМ (site/segment/…),
по которому сигналы разных слоёв можно сопоставлять. Это вход для кросс-слойной
корреляции (correlate.py) и обогащения мозгом (enrich.py).

Приватность: сюда попадают ТОЛЬКО обезличенные k-анонимные строки (subject_count,
метрики) — из подавленных групп сигнал не берётся. Идентифицированный контент
(субтитры) в это не входит — он в изолированном контуре.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from iki_core.events.classes import DataSource
from iki_core.sink.sink import GlobalSink


def _default_dimension(source: str, key: str) -> str:
    """Общее измерение из group_key: первая часть до ':' (site/geo/…).
    'site-1:hall' -> 'site-1'; 'UZ:retail' -> 'UZ'; 'team-a' -> 'team-a'."""
    return key.split(":", 1)[0]


@dataclass(frozen=True)
class LayerSignal:
    """Обезличенный сигнал одного слоя по одному измерению за период."""

    layer: str              # digital | physical | brain | content | control
    source: str             # DataSource.value
    key: str                # исходный group_key витрины
    dimension: str          # общее измерение для кросс-слойной сшивки
    subject_count: int | None
    metrics: dict[str, float]
    time_bucket: float | None = None    # unix-начало окна (для временнóй корреляции)


class SignalFeed:
    """Извлекает сигналы слоёв из единого накопителя (вход для мозга уровня 2)."""

    def __init__(self, *, dimension_of: Callable[[str, str], str] = _default_dimension) -> None:
        self._dim = dimension_of

    def from_sink(self, sink: GlobalSink) -> list[LayerSignal]:
        signals: list[LayerSignal] = []
        for src in sorted(sink.sources()):
            layer = DataSource(src).layer()
            for row in sink.query(source=src):
                if row.suppressed:          # из подавленных k-групп сигнал не берём
                    continue
                signals.append(LayerSignal(
                    layer=layer, source=src, key=row.key,
                    dimension=self._dim(src, row.key),
                    subject_count=row.subject_count,
                    metrics=dict(row.metrics or {}),
                    time_bucket=row.time_bucket,
                ))
        return signals
