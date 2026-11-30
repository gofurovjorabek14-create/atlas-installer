"""АТЛАС — регулярная аналитическая функция для бизнеса (IKI-подсистема).

Не программа, которой задают вопрос, а сотрудник, который сам выходит на работу:
раз в период собирает данные, проверяет, считает, сверяет с нормативами, выпускает
документ и объясняет вывод. Концепция — ``CONCEPT.md``.

P0 реализует контур К1 ЦИКЛ: регламент, период, прогон, архив, воспроизводимость.
Контуры СВОД (P3), НОРМА (P2) и ЛИСТ (P1) встают на инъектируемый ``Executor``.

Флаг ``IKI_ATLAS`` гейтит интеграцию в поток Iki и по умолчанию выключен.
"""

from .config import atlas_default, atlas_dir, data_dir
from .cycle import (Cadence, Cycle, ExecutionResult, Executor, Period,
                    Regulation, ReplayVerdict, Run, RunStatus)
from .ledger import RunLedger

__all__ = ["atlas_default", "atlas_dir", "data_dir", "Cadence", "Cycle",
           "ExecutionResult", "Executor", "Period", "Regulation",
           "ReplayVerdict", "Run", "RunStatus", "RunLedger"]
