"""Цикл — оркестратор регулярности (К1, CONCEPT §2).

Три операции, вместе дающие то, чего у Iki нет вообще:

- ``due``     — какие периоды ЗАКРЫЛИСЬ и ещё не отработаны (наступил срок);
- ``execute`` — отработать период и записать прогон в архив;
- ``replay``  — переиграть прогон и проверить воспроизводимость.

Исполнитель ``executor`` инъектируется (как recon-функция в QUANT), поэтому весь
контур проверяем офлайн и без движка. Контуры СВОД → ЯДРО → НОРМА → ЛИСТ встанут
на его место, не меняя этот файл.

Системные часы не читаются нигде: ``now`` приходит параметром.
"""

from __future__ import annotations

from datetime import date
from typing import Callable, List, Optional

from ..ledger import RunLedger
from .period import Period
from .regulation import Regulation
from .run import ExecutionResult, ReplayVerdict, Run, RunStatus

#: исполнитель прогона: (регламент, период) → отпечатки входа и выхода
Executor = Callable[[Regulation, Period], ExecutionResult]


class Cycle:
    """Контур регулярности: расписание, прогоны, воспроизводимость, архив."""

    def __init__(self, ledger: Optional[RunLedger] = None) -> None:
        self._ledger = ledger if ledger is not None else RunLedger()

    @property
    def ledger(self) -> RunLedger:
        return self._ledger

    # ------------------------------------------------------------------ срок
    def due(self, reg: Regulation, now: float) -> List[Period]:
        """Периоды, за которые пора отчитаться, в хронологическом порядке.

        Период попадает в очередь, если он ЗАКРЫЛСЯ к моменту ``now`` и не имеет
        успешного прогона. Незакрытый период не берётся никогда: отчитываться за
        неоконченный месяц нечем.

        Догон намеренно не ограничен: регламент с давней ``effective_from`` вернёт
        много периодов — это корректное поведение (пропущенное не растворяется),
        а не разрастание. Вычисление календарное и не ходит ни в сеть, ни на диск
        сверх одного чтения архива.
        """
        done = self._ledger.succeeded_periods(reg.slug)
        out: List[Period] = []
        period = reg.first_period()
        while period.closed_at(now):
            if period.key not in done:
                out.append(period)
            period = period.next()
        return out

    # ------------------------------------------------------------------ прогон
    def execute(self, reg: Regulation, period: Period, executor: Executor,
                *, now: float = 0.0) -> Run:
        """Отработать один период и записать прогон в архив.

        Исключение исполнителя не роняет цикл: прогон записывается со статусом
        ``FAILED`` и причиной. Провал должен быть виден в архиве, а не исчезать
        (инвариант 3 концепции). Отпечаток входа при провале до его получения
        неизвестен — тогда фиксируется маркер ``unavailable``, и такой прогон
        честно непереигрываем.
        """
        try:
            result = executor(reg, period)
        except Exception as exc:  # noqa: BLE001 — провал фиксируется, не глотается
            run = Run(regulation_slug=reg.slug, regulation_id=reg.regulation_id,
                      period_key=period.key, inputs_digest="unavailable",
                      status=RunStatus.FAILED,
                      reason=f"{type(exc).__name__}: {exc}",
                      started_at=now, finished_at=now)
            return self._ledger.append(run)

        run = Run(regulation_slug=reg.slug, regulation_id=reg.regulation_id,
                  period_key=period.key, inputs_digest=result.inputs_digest,
                  status=RunStatus.SUCCEEDED, outputs_digest=result.outputs_digest,
                  reason=result.note, started_at=now, finished_at=now)
        return self._ledger.append(run)

    def run_due(self, reg: Regulation, executor: Executor, *, now: float) -> List[Run]:
        """Отработать все наступившие периоды по порядку (догон пропущенного)."""
        return [self.execute(reg, p, executor, now=now) for p in self.due(reg, now)]

    # ------------------------------------------------------- воспроизводимость
    def replay(self, run: Run, reg: Regulation, executor: Executor) -> ReplayVerdict:
        """Переиграть прогон и вынести вердикт о воспроизводимости.

        Различает два диагноза, которые нельзя смешивать:

        - ``inputs_changed``   — отпечаток входа разошёлся: под нами поехали данные;
        - ``nondeterministic`` — вход тот же, выход другой: дефект кода.

        Прогон, у которого вход не был зафиксирован (провал до сбора), помечается
        ``not_replayable`` — его невоспроизводимость не является дефектом кода.
        """
        if run.inputs_digest == "unavailable":
            return ReplayVerdict(run.run_id, False, "not_replayable")

        period = Period.of(reg.cadence, _period_start(run.period_key))
        try:
            actual = executor(reg, period)
        except Exception as exc:  # noqa: BLE001
            return ReplayVerdict(run.run_id, False,
                                 f"executor_failed: {type(exc).__name__}: {exc}",
                                 expected_inputs=run.inputs_digest)

        if actual.inputs_digest != run.inputs_digest:
            return ReplayVerdict(run.run_id, False, "inputs_changed",
                                 expected_inputs=run.inputs_digest,
                                 actual_inputs=actual.inputs_digest,
                                 expected_outputs=run.outputs_digest,
                                 actual_outputs=actual.outputs_digest)
        if actual.outputs_digest != run.outputs_digest:
            return ReplayVerdict(run.run_id, False, "nondeterministic",
                                 expected_inputs=run.inputs_digest,
                                 actual_inputs=actual.inputs_digest,
                                 expected_outputs=run.outputs_digest,
                                 actual_outputs=actual.outputs_digest)
        return ReplayVerdict(run.run_id, True, "match",
                             expected_inputs=run.inputs_digest,
                             actual_inputs=actual.inputs_digest,
                             expected_outputs=run.outputs_digest,
                             actual_outputs=actual.outputs_digest)


def _period_start(period_key: str) -> "date":
    """Восстановить дату внутри периода по его ключу.

    Ключ канонный (``2026-M07``, ``2026-Q3``, ``2026-W29``, ``2026-07-19``, ``2026``),
    поэтому разбор однозначен и не требует хранить даты в леджере отдельно."""
    k = period_key
    if "-M" in k:
        y, m = k.split("-M")
        return date(int(y), int(m), 1)
    if "-Q" in k:
        y, q = k.split("-Q")
        return date(int(y), (int(q) - 1) * 3 + 1, 1)
    if "-W" in k:
        y, w = k.split("-W")
        return date.fromisocalendar(int(y), int(w), 1)
    if k.count("-") == 2:
        return date.fromisoformat(k)
    return date(int(k), 1, 1)


__all__ = ["Cycle", "Executor"]
