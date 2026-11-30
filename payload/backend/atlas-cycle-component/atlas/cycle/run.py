"""Прогон — единица регулярной работы и предмет воспроизводимости (К1, CONCEPT §2).

``run_id`` = контент-хэш от **(версия регламента × период × срез входных данных)**.
В него НЕ входят ни время, ни результат. Из этого следуют три свойства:

1. **Тождество работы.** Повторный запуск того же регламента за тот же период на
   тех же данных даёт тот же ``run_id`` — это одна и та же работа, а не вторая.
   Неудачный прогон и последующий удачный делят ``run_id``: леджер append-only,
   обе записи сохраняются, актуальным считается последний по времени.
2. **Проверяемость.** Результат вынесен в отдельное поле ``outputs_digest``.
   Совпал ``run_id``, но разошёлся ``outputs_digest`` — значит код недетерминирован.
   Разошёлся ``inputs_digest`` — значит под нами поехали данные. Это РАЗНЫЕ
   диагнозы, и ``Cycle.replay`` их различает.
3. **Честность статуса.** ``FAILED`` — полноценная запись со своей причиной, а не
   отсутствие записи. Непройденное не выдаётся за пройденное (инвариант 3).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Dict

from .._hash import content_hash


class RunStatus(str, Enum):
    """Итог прогона. Промежуточных состояний в P0 нет — прогон синхронный."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class ExecutionResult:
    """То, что возвращает исполнитель прогона.

    В P0 исполнитель ИНЪЕКТИРУЕТСЯ (как recon в QUANT): контур цикла проверяем
    офлайн и без движка. Контуры СВОД/ЯДРО/НОРМА/ЛИСТ подставят сюда реальные
    дайджесты собранных данных и выпущенных документов.

    ``inputs_digest`` — отпечаток среза входных данных; без него прогон
    невоспроизводим по определению, поэтому пустое значение запрещено.
    """

    inputs_digest: str
    outputs_digest: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        if not str(self.inputs_digest).strip():
            raise ValueError(
                "inputs_digest пуст: прогон без отпечатка входных данных "
                "невоспроизводим (инвариант 5 CONCEPT)")


@dataclass(frozen=True)
class Run:
    """Запись одного прогона регламента за один период."""

    regulation_slug: str
    regulation_id: str
    period_key: str
    inputs_digest: str
    status: RunStatus
    outputs_digest: str = ""
    reason: str = ""            # основание итога (обязательно для FAILED)
    started_at: float = 0.0     # аудит-время, в run_id НЕ входит
    finished_at: float = 0.0    # аудит-время, в run_id НЕ входит
    run_id: str = ""

    def __post_init__(self) -> None:
        if not self.run_id:
            object.__setattr__(self, "run_id", "arun_" + content_hash(
                self.regulation_id, self.period_key, self.inputs_digest)[:14])
        object.__setattr__(self, "status", RunStatus(self.status))

    @property
    def ok(self) -> bool:
        return self.status is RunStatus.SUCCEEDED

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass(frozen=True)
class ReplayVerdict:
    """Итог переигрывания прогона — воспроизводим ли он.

    ``reason`` различает два принципиально разных диагноза:
    ``inputs_changed`` (сместились данные) и ``nondeterministic`` (при тех же
    входах разошёлся выход — дефект кода).
    """

    run_id: str
    reproducible: bool
    reason: str = "match"
    expected_inputs: str = ""
    actual_inputs: str = ""
    expected_outputs: str = ""
    actual_outputs: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


__all__ = ["RunStatus", "ExecutionResult", "Run", "ReplayVerdict"]
