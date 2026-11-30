"""Настоящая синтетическая популяция Iki как цель обратной калибровки (уровень 2).

`SimplePopulationModel` (model.py) — беззависимая заглушка (base × множитель). Здесь
её место занимает НАСТОЯЩИЙ движок Iki: `run_analysis(geo, tier, product, decision)`
прогоняет синтетическую популяцию региона через движок решений и возвращает долю
«да» (`Aggregate.yes_rate`) — реальное предсказание реакции рынка, а не константа.

Обратная калибровка (calibrate.py) подстраивает не саму популяцию (она синтетическая
и порождается из гео-данных), а ТОНКИЙ СЛОЙ МНОЖИТЕЛЕЙ поверх её предсказания:

    predict(segment) = raw_iki_predict(segment) × multiplier[segment]

База — настоящий сигнал Iki; множитель — калибруемая поправка, которую наблюдения из
накопителя подтягивают к реальности (и переводят долю «да» в наблюдаемые единицы).
Так контур «наблюдение → модель → уточнение» замыкается на РЕАЛЬНОМ движке.

Iki — тяжёлая опциональная зависимость: импорт ленивый, контур узкий (Protocol
`PopulationBackend`), бэкенд мокается в тестах. Заглушка остаётся дефолтом.

Приватность: калибровка идёт по агрегатам сегментов; популяция синтетическая —
реальных персональных данных здесь нет.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol


class PopulationBackend(Protocol):
    """Ровно то, что нужно калибруемой модели от «популяции»."""

    def raw_predict(self, segment: str) -> float:
        """Сырое предсказание синтетической популяции для сегмента (доля «да» Iki)."""
        ...

    def segments(self) -> list[str]:
        """Известные сегменты (для перечисления/демо)."""
        ...


@dataclass
class IkiPopulationModel:
    """`PopulationModel` поверх настоящего движка Iki + калибруемый слой множителей.

    Реализует тот же интерфейс, что `SimplePopulationModel`, поэтому `Calibrator`
    работает без изменений: `predict` = сырой Iki × множитель, а `scale` двигает
    множитель. Стартовые множители 1.0 — «не откалибровано»."""

    backend: PopulationBackend
    multipliers: dict[str, float] = field(default_factory=dict)

    def predict(self, segment: str) -> float:
        return self.backend.raw_predict(segment) * self.multipliers.get(segment, 1.0)

    def multiplier(self, segment: str) -> float:
        return self.multipliers.get(segment, 1.0)

    def scale(self, segment: str, factor: float) -> None:
        """Шаг калибровки: умножить множитель сегмента (с защитой от выбросов)."""
        cur = self.multipliers.get(segment, 1.0)
        factor = max(0.1, min(10.0, factor))
        self.multipliers[segment] = cur * factor

    def segments(self) -> list[str]:
        return sorted(set(self.multipliers) | set(self.backend.segments()))


# ---------------------------------------------------------------------------
# Реальный бэкенд: обёртка настоящего Iki (ленивый импорт тяжёлой зависимости)
# ---------------------------------------------------------------------------
# segment → параметры прогона Iki (geo, tier, product_ref, decision_text).
Scenario = dict
ScenarioOf = Callable[[str], "Scenario"]


class IkiPopulationBackend:
    """`PopulationBackend` поверх реального `iki.run_analysis`. Импорт Iki ленивый;
    предсказания детерминированы (фиксированный seed) и кэшируются на сегмент —
    `run_analysis` дорогой, повторно один и тот же сегмент не пересчитывается."""

    def __init__(self, scenario_of: ScenarioOf, *, sample_size: int | None = None,
                 seed: int = 0, aggregate_index: int = 0,
                 run_flags: dict | None = None) -> None:
        self._scenario_of = scenario_of
        self._sample_size = sample_size
        self._seed = seed
        self._agg_i = aggregate_index
        # Прокидываемые флаги реального Iki (accuracy/causal/brain/learning/reactive).
        # Для калибровки нужна только доля «да» популяции — тяжёлые подсистемы можно
        # выключить (run_flags={"accuracy":False,"causal":False,"brain":False,...}),
        # чтобы прогон был быстрым. По умолчанию — дефолты самого Iki.
        self._run_flags = dict(run_flags or {})
        self._run_analysis: Callable | None = None
        self._cache: dict[str, float] = {}

    def _load(self) -> None:
        if self._run_analysis is not None:
            return
        try:
            from iki import run_analysis
        except ImportError as exc:      # Iki не установлен — честная ошибка
            raise RuntimeError(
                "Реальная популяция Iki недоступна: пакет `iki` не установлен. "
                "Установите зависимость Iki (extra `iki`) или используйте заглушку "
                "SimplePopulationModel — build_population_model(prefer_iki=False)."
            ) from exc
        self._run_analysis = run_analysis

    def raw_predict(self, segment: str) -> float:
        if segment in self._cache:
            return self._cache[segment]
        self._load()
        spec = self._scenario_of(segment)
        report = self._run_analysis(
            spec["geo"], spec["tier"], spec["product_ref"], spec["decision_text"],
            sample_size=self._sample_size, seed=self._seed, **self._run_flags,
        )
        aggs = getattr(report, "aggregates", None) or []
        value = float(aggs[self._agg_i].yes_rate) if aggs else 0.0
        self._cache[segment] = value
        return value

    def segments(self) -> list[str]:
        return sorted(self._cache)
