"""Обогащение мозгом — замыкание контура взаимного наполнения (уровень 2).

Кросс-слойный сигнал (физика + цифра + рынок по одному измерению) поступает в
«мозг» (Iki), который добавляет КОНТЕКСТ и ИНСАЙТ — то, чего не даёт ни один слой
в одиночку. Так замыкается контур: наблюдение → накопитель → сигналы → корреляция
→ обогащение мозгом → инсайт (→ обратная калибровка популяции Iki).

`BrainEnricher` — Protocol; `RuleBasedEnricher` — беззависимая reference-реализация
(простые кросс-слойные правила), она же точка подключения реального аналитического
движка Iki (его накопленные «механизмы/методы» обогащают интерпретацию). Всё
обезличенно — инсайт про измерение (объект/сегмент), не про личность.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from iki_core.fusion.correlate import CrossSignal


@dataclass(frozen=True)
class Insight:
    """Результат обогащения: что кросс-слойная картина означает для измерения."""

    dimension: str
    layers: tuple[str, ...]
    findings: tuple[str, ...]
    context: dict = field(default_factory=dict)


class BrainEnricher(Protocol):
    """Мозг обогащает кросс-слойный сигнал контекстом/инсайтом."""

    def enrich(self, cross: CrossSignal) -> Insight: ...


class RuleBasedEnricher:
    """Reference-мозг: простые кросс-слойные правила (без ML). Точка подключения
    реального Iki — замените на его движок, интерфейс сохранится."""

    def enrich(self, cross: CrossSignal) -> Insight:
        layers = tuple(sorted(cross.layers))
        findings: list[str] = []

        physical = cross.by_layer.get("physical", [])
        digital = cross.by_layer.get("digital", [])
        brain = cross.by_layer.get("brain", [])

        # взаимное наполнение: наблюдение, доступное только при сшивке слоёв
        if physical and digital:
            phys_events = sum(s.metrics.get("count", 0.0) or s.metrics.get("event_count", 0.0)
                              for s in physical)
            digital_subj = sum(s.subject_count or 0 for s in digital)
            findings.append(
                f"физическая активность (события≈{phys_events:.0f}) сопоставлена с "
                f"цифровой (субъектов≈{digital_subj}) по «{cross.dimension}»")
        if brain and (physical or digital):
            findings.append(
                f"операционная активность «{cross.dimension}» получила рыночный контекст "
                "от мозга Iki (сопоставление внешнего сигнала и внутренних операций)")
        if len(cross.by_layer) >= 3:
            findings.append("сошлись три слоя (физика+цифра+рынок) — самая полная картина")
        if not findings:
            findings.append(f"сигнал одного слоя ({layers[0]}) — кросс-связи пока нет")

        return Insight(dimension=cross.dimension, layers=layers, findings=tuple(findings),
                       context={"n_layers": len(cross.by_layer)})


def enrich_all(crosses: list[CrossSignal], *, enricher: BrainEnricher | None = None) -> list[Insight]:
    eng = enricher or RuleBasedEnricher()
    return [eng.enrich(c) for c in crosses]


def build_enricher(*, prefer_iki: bool = True, backend=None, **kwargs) -> BrainEnricher:
    """Выбрать обогатитель: настоящий мозг Iki, если он доступен, иначе заглушка.

    - `backend` задан → всегда реальный `IkiBrainEnricher` (в т.ч. фейковый бэкенд
      в тестах);
    - `prefer_iki=True` и пакет `iki` установлен → `IkiBrainEnricher` над реальным
      `IkiBrainBackend`;
    - иначе → беззависимый `RuleBasedEnricher` (дефолт фундамента).

    Так фундамент остаётся stdlib-only: тяжёлый Iki подключается лишь когда реально
    установлен, а проверка идёт через `find_spec` — без импорта самого пакета."""
    from iki_core.fusion.iki_brain import IkiBrainEnricher   # локально: избегаем цикла

    if backend is not None:
        return IkiBrainEnricher(backend=backend, **kwargs)
    if prefer_iki:
        from importlib.util import find_spec
        if find_spec("iki") is not None:
            from iki_core.fusion.iki_brain import IkiBrainBackend
            return IkiBrainEnricher(backend=IkiBrainBackend(), **kwargs)
    return RuleBasedEnricher()
