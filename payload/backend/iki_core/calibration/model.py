"""Синтетическая популяция как калибруемая модель — цель обратной калибровки (уровень 2).

Iki моделирует реакцию рынка через СИНТЕТИЧЕСКУЮ популяцию (не реальных людей).
Чтобы её предсказания сходились с реальностью, модель должна быть калибруемой:
у неё есть параметры (сегментные множители склонности), которые обратная калибровка
(calibrate.py) подстраивает под ОБЕЗЛИЧЕННЫЕ наблюдения из накопителя.

Приватность: калибровка идёт по агрегированным распределениям сегментов, не по
субъектам; сама популяция синтетическая. Реальных персональных данных здесь нет.

`PopulationModel` — Protocol; `SimplePopulationModel` — детерминированная
reference-реализация (предсказание = базовая величина × сегментный множитель).
Реальный движок Iki подключается на месте этой модели, интерфейс сохраняется.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Protocol


class PopulationModel(Protocol):
    """Калибруемая модель синтетической популяции."""

    def predict(self, segment: str) -> float: ...

    def multiplier(self, segment: str) -> float: ...

    def scale(self, segment: str, factor: float) -> None: ...

    def segments(self) -> list[str]: ...


@dataclass
class SimplePopulationModel:
    """Детерминированная популяция: predict(segment) = base × multiplier[segment].

    `base` — известная опорная величина (напр. базовый спрос), `multipliers` —
    калибруемые сегментные склонности (по умолчанию 1.0 — «не откалибровано»).
    """

    base: float = 1.0
    multipliers: dict[str, float] = field(default_factory=dict)

    def predict(self, segment: str) -> float:
        return self.base * self.multipliers.get(segment, 1.0)

    def multiplier(self, segment: str) -> float:
        return self.multipliers.get(segment, 1.0)

    def scale(self, segment: str, factor: float) -> None:
        """Умножить сегментный множитель (шаг калибровки). factor ограничен, чтобы
        один шумный шаг не «выбросил» параметр."""
        cur = self.multipliers.get(segment, 1.0)
        factor = max(0.1, min(10.0, factor))     # защита от выбросов
        self.multipliers[segment] = cur * factor

    def segments(self) -> list[str]:
        return sorted(self.multipliers)

    @classmethod
    def with_segments(cls, base: float, segments: Mapping[str, float]) -> "SimplePopulationModel":
        return cls(base=base, multipliers=dict(segments))


def build_population_model(*, prefer_iki: bool = True, backend=None,
                           base: float = 1.0, segments: Mapping[str, float] | None = None,
                           **kwargs) -> PopulationModel:
    """Выбрать модель популяции: настоящий движок Iki, если доступен, иначе заглушка.

    - `backend` задан → `IkiPopulationModel` над ним (в т.ч. фейковый бэкенд в тестах);
    - `prefer_iki=True` и пакет `iki` установлен → `IkiPopulationModel` над реальным
      `IkiPopulationBackend` (нужна карта `scenario_of` в kwargs);
    - иначе → беззависимый `SimplePopulationModel` (дефолт фундамента).

    Проверка доступности — через `find_spec`, без импорта тяжёлого пакета."""
    if backend is not None:
        from iki_core.calibration.iki_population import IkiPopulationModel
        return IkiPopulationModel(backend=backend, multipliers=dict(segments or {}))
    if prefer_iki and "scenario_of" in kwargs:
        from importlib.util import find_spec
        if find_spec("iki") is not None:
            from iki_core.calibration.iki_population import IkiPopulationBackend, IkiPopulationModel
            be = IkiPopulationBackend(kwargs["scenario_of"],
                                      sample_size=kwargs.get("sample_size"),
                                      seed=kwargs.get("seed", 0))
            return IkiPopulationModel(backend=be, multipliers=dict(segments or {}))
    return SimplePopulationModel(base=base, multipliers=dict(segments or {}))
