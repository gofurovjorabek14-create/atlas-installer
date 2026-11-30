"""Обратная калибровка (уровень 2) — наблюдения уточняют синтетическую популяцию Iki.

Замыкает контур взаимного наполнения: обезличенные распределения из накопителя
подстраивают параметры синтетической популяции, чтобы её предсказания сходились
с реальностью (наблюдение → мозг → уточнение модели → лучше наблюдение).
"""

from iki_core.calibration.model import (
    PopulationModel,
    SimplePopulationModel,
    build_population_model,
)
from iki_core.calibration.calibrate import (
    CalibrationReport,
    Calibrator,
    mape,
    observed_from_signals,
)
from iki_core.calibration.iki_population import (
    IkiPopulationBackend,
    IkiPopulationModel,
    PopulationBackend,
)

__all__ = [
    "PopulationModel", "SimplePopulationModel", "build_population_model",
    "CalibrationReport", "Calibrator", "mape", "observed_from_signals",
    # уровень 2: настоящая популяция Iki на месте заглушки
    "PopulationBackend", "IkiPopulationBackend", "IkiPopulationModel",
]
