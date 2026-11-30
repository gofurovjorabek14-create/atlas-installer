"""Обратная калибровка — реальные наблюдения уточняют синтетическую популяцию.

Замыкает контур уровня 2: наблюдение (обезличенные распределения из накопителя) →
сравнение с предсказанием синтетической популяции → корректировка её параметров →
меньше расхождение → точнее модель → лучше следующее предсказание.

Метрика расхождения — MAPE (mean absolute percentage error) по сегментам.
Калибровка итеративная с демпфированием (мягкий шаг), чтобы сходиться устойчиво,
а не осциллировать на шуме. Работает по агрегатам сегментов — не по субъектам.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from iki_core.calibration.model import PopulationModel
from iki_core.fusion.signals import LayerSignal


def mape(model: PopulationModel, observed: Mapping[str, float]) -> float:
    """Mean absolute percentage error предсказаний модели против наблюдений."""
    errs = []
    for seg, obs in observed.items():
        if obs == 0:
            continue
        errs.append(abs(obs - model.predict(seg)) / abs(obs))
    return sum(errs) / len(errs) if errs else 0.0


@dataclass(frozen=True)
class CalibrationReport:
    error_before: float
    error_after: float
    iterations: int
    converged: bool

    @property
    def improvement(self) -> float:
        """Во сколько раз упало расхождение (>1 — стало точнее)."""
        return self.error_before / self.error_after if self.error_after > 0 else float("inf")


class Calibrator:
    """Подстраивает параметры популяции под обезличенные наблюдения."""

    def __init__(self, *, damping: float = 0.5, max_iterations: int = 50, tol: float = 1e-3) -> None:
        # damping<1 — мягкий шаг (factor^damping): устойчивость против шума/осцилляций.
        self._damping = damping
        self._max_iter = max_iterations
        self._tol = tol

    def calibrate(self, model: PopulationModel, observed: Mapping[str, float]) -> CalibrationReport:
        before = mape(model, observed)
        iterations = 0
        for _ in range(self._max_iter):
            iterations += 1
            for seg, obs in observed.items():
                pred = model.predict(seg)
                if pred <= 0 or obs <= 0:
                    continue
                factor = (obs / pred) ** self._damping     # демпфированный шаг к наблюдению
                model.scale(seg, factor)
            err = mape(model, observed)
            if err <= self._tol:
                break
        after = mape(model, observed)
        return CalibrationReport(error_before=round(before, 6), error_after=round(after, 6),
                                 iterations=iterations, converged=after <= self._tol)


def observed_from_signals(signals: list[LayerSignal], *, metric: str) -> dict[str, float]:
    """Извлекает наблюдаемые значения метрики по измерению из сигналов накопителя
    (обезличенный вход для калибровки). Замыкает fusion → calibration."""
    out: dict[str, float] = {}
    for s in signals:
        if metric in s.metrics:
            out[s.dimension] = out.get(s.dimension, 0.0) + s.metrics[metric]
    return out
