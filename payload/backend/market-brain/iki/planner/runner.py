# -*- coding: utf-8 -*-
"""Исполнение плана. Считает движок; план только назначает порядок.

Здесь модели нет вообще — ни строчки. Это главное свойство контура: что бы
модель ни спланировала, посчитано будет детерминированным кодом, и результат
шага — это то, что вернул код, а не то, что модель про него сказала.

Каждый шаг протоколируется отдельно: выполнен, пуст или сорвался. Пустой шаг
не прячется — «разрезов с перекосом не нашлось» это ответ, и отличать его от
«шаг не выполнялся» обязательно, иначе по итогам разбора невозможно понять,
чего в нём нет и почему.

Срыв одного шага не роняет разбор: остальные считаются, а сорвавшийся честно
помечен. Разбор, который целиком пропадает из-за недоступного архива, хуже
разбора без архива.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .catalog import BY_KEY
from .spec import Plan

#: сколько секунд ждать один шаг, прежде чем признать его несостоявшимся.
#: Не жёсткое прерывание — отметка в протоколе: тяжёлый шаг, съевший минуту,
#: должен быть виден, иначе разбор «просто долгий» без объяснимой причины.
SLOW_STEP_SECONDS = 20.0


@dataclass
class StepResult:
    """Что вышло из одного шага."""

    key: str
    #: ``сделано`` | ``пусто`` | ``сорвался``
    status: str
    seconds: float = 0.0
    note: str = ""
    value: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {"шаг": self.key, "итог": self.status,
                "секунд": round(self.seconds, 2), "примечание": self.note}


@dataclass
class RunReport:
    """Протокол исполнения плана целиком."""

    plan: Plan
    results: List[StepResult] = field(default_factory=list)

    @property
    def produced(self) -> Dict[str, Any]:
        """Только то, что реально посчиталось."""
        return {r.key: r.value for r in self.results if r.status == "сделано"}

    def to_dict(self) -> Dict[str, Any]:
        done = [r for r in self.results if r.status == "сделано"]
        return {
            "план": self.plan.to_dict(),
            "шаги": [r.to_dict() for r in self.results],
            "посчитано шагов": len(done),
            "всего шагов": len(self.results),
            "секунд": round(sum(r.seconds for r in self.results), 2),
        }


def _empty(value: Any) -> bool:
    """Пуст ли результат шага. ``0`` и ``False`` — не пустота, а значения."""
    if value is None:
        return True
    if isinstance(value, (list, tuple, dict, set, str)):
        return len(value) == 0
    return False


def run(plan: Plan, runners: Dict[str, Callable[[], Any]]) -> RunReport:
    """Выполнить план шаг за шагом.

    Args:
        plan: проверенный план.
        runners: исполнители по ключу шага. Ключа нет — шаг помечается
            сорвавшимся, а не пропускается молча: назначенный и не
            выполненный шаг обязан быть виден.

    Returns:
        Протокол: что посчиталось, что оказалось пустым, что сорвалось.
    """
    report = RunReport(plan=plan)
    for step in plan.steps:
        fn = runners.get(step.key)
        t0 = time.time()
        if fn is None:
            report.results.append(StepResult(
                key=step.key, status="сорвался",
                note="исполнителя для этого шага не передали"))
            continue
        try:
            value = fn()
        except Exception as e:                          # noqa: BLE001
            report.results.append(StepResult(
                key=step.key, status="сорвался",
                seconds=time.time() - t0,
                note=f"{type(e).__name__}: {e}"))
            continue
        dt = time.time() - t0
        if _empty(value):
            kind = BY_KEY.get(step.key)
            report.results.append(StepResult(
                key=step.key, status="пусто", seconds=dt, value=value,
                note="посчитано, но искомого не нашлось — это ответ, а не пробел"
                     if kind else ""))
            continue
        note = ("шаг занял {:.0f} с".format(dt)) if dt >= SLOW_STEP_SECONDS else ""
        report.results.append(StepResult(
            key=step.key, status="сделано", seconds=dt, value=value, note=note))
    return report


def method_text(report: RunReport) -> str:
    """Как разбирали — одной строкой для ответа.

    Метод показывается человеку намеренно. Разбор, про который неизвестно, из
    чего он собран, приходится принимать на веру целиком; здесь же видно, что
    считали, чего не нашли и кто выбрал порядок.
    """
    done = [r.key for r in report.results if r.status == "сделано"]
    empty = [r.key for r in report.results if r.status == "пусто"]
    failed = [r.key for r in report.results if r.status == "сорвался"]
    names = {k: (BY_KEY[k].short or k) for k in BY_KEY}
    parts = [f"Как разбирали ({report.plan.author}): "
             + ", ".join(names.get(k, k) for k in done) + "."]
    if empty:
        parts.append("Считалось, но не нашлось: "
                     + ", ".join(names.get(k, k) for k in empty) + ".")
    if failed:
        parts.append("Не удалось выполнить: "
                     + ", ".join(names.get(k, k) for k in failed) + ".")
    if report.plan.wants:
        parts.append("Чтобы ответить точнее, не хватает: "
                     + "; ".join(report.plan.wants) + ".")
    return " ".join(parts)


__all__ = ["StepResult", "RunReport", "run", "method_text", "SLOW_STEP_SECONDS"]
