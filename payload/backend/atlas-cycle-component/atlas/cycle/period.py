"""Периодичность и период — календарная основа регулярности (К1, CONCEPT §2).

Период — это НЕ момент времени, а закрытый календарный интервал, за который
отчитываются. Отсюда два свойства, на которых держится весь контур:

1. **Канонизация.** Любая дата внутри интервала даёт один и тот же ``Period``:
   19 и 27 июля 2026 → ``2026-M07``. Поэтому ключ периода можно использовать как
   идентификатор в леджере, а прогоны — сравнивать между собой.
2. **Закрытость.** Отчёт за период выпускается ПОСЛЕ его окончания: месячная
   записка за июль готовится в августе. Граница ``end`` — исключающая, и именно
   она определяет, наступил ли срок (``Cycle.due``).

Ноль сети, ноль состояния, ноль обращений к системным часам: время всегда
приходит параметром (как ``Scope.active(now)`` в QUANT).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict


class Cadence(str, Enum):
    """Периодичность регламента. Значение — канонная строка (для JSON и ключей)."""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"

    @classmethod
    def parse(cls, name: str) -> "Cadence":
        return cls(str(name).strip().lower())


def _add_months(d: date, n: int) -> date:
    """Первое число месяца, отстоящего от месяца ``d`` на ``n`` месяцев."""
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _quarter_of(month: int) -> int:
    """Номер квартала (1..4) по номеру месяца."""
    return (month - 1) // 3 + 1


@dataclass(frozen=True)
class Period:
    """Закрытый календарный интервал ``[start, end)``, за который отчитываются.

    Канонизирован: создаётся только через ``Period.of``, поэтому ``start`` всегда
    указывает на начало интервала, а равенство периодов работает по содержанию.
    """

    cadence: Cadence
    start: date

    # ------------------------------------------------------------------ создание
    @classmethod
    def of(cls, cadence: Cadence, moment: date) -> "Period":
        """Период выбранной периодичности, СОДЕРЖАЩИЙ дату ``moment``."""
        cadence = Cadence(cadence)
        if isinstance(moment, datetime):
            moment = moment.date()
        if cadence is Cadence.DAILY:
            start = moment
        elif cadence is Cadence.WEEKLY:
            iso = moment.isocalendar()
            start = date.fromisocalendar(iso[0], iso[1], 1)
        elif cadence is Cadence.MONTHLY:
            start = moment.replace(day=1)
        elif cadence is Cadence.QUARTERLY:
            start = date(moment.year, (_quarter_of(moment.month) - 1) * 3 + 1, 1)
        else:  # YEARLY
            start = date(moment.year, 1, 1)
        return cls(cadence, start)

    @classmethod
    def at(cls, cadence: Cadence, epoch: float) -> "Period":
        """Период, содержащий момент epoch (UTC)."""
        return cls.of(cadence, datetime.fromtimestamp(epoch, tz=timezone.utc).date())

    # ------------------------------------------------------------------ границы
    @property
    def end(self) -> date:
        """Исключающая граница интервала (первый день следующего периода)."""
        c, s = self.cadence, self.start
        if c is Cadence.DAILY:
            return s + timedelta(days=1)
        if c is Cadence.WEEKLY:
            return s + timedelta(days=7)
        if c is Cadence.MONTHLY:
            return _add_months(s, 1)
        if c is Cadence.QUARTERLY:
            return _add_months(s, 3)
        return date(s.year + 1, 1, 1)

    @property
    def start_epoch(self) -> float:
        """Начало периода в epoch UTC (включающее)."""
        return datetime(self.start.year, self.start.month, self.start.day,
                        tzinfo=timezone.utc).timestamp()

    @property
    def end_epoch(self) -> float:
        """Конец периода в epoch UTC (исключающий)."""
        e = self.end
        return datetime(e.year, e.month, e.day, tzinfo=timezone.utc).timestamp()

    def closed_at(self, now: float) -> bool:
        """Закрылся ли период к моменту ``now`` — то есть наступил ли срок отчёта."""
        return now >= self.end_epoch

    # ------------------------------------------------------------------ ключ и обход
    @property
    def key(self) -> str:
        """Канонный ключ периода — идентификатор в леджере и в имени выдачи.

        Форматы: ``2026-07-19`` · ``2026-W29`` · ``2026-M07`` · ``2026-Q3`` · ``2026``.
        Недельный ключ считается по ISO-календарю, поэтому у периода на стыке лет
        год в ключе может отличаться от года ``start`` — это корректно и намеренно."""
        c, s = self.cadence, self.start
        if c is Cadence.DAILY:
            return s.isoformat()
        if c is Cadence.WEEKLY:
            iso = s.isocalendar()
            return f"{iso[0]}-W{iso[1]:02d}"
        if c is Cadence.MONTHLY:
            return f"{s.year}-M{s.month:02d}"
        if c is Cadence.QUARTERLY:
            return f"{s.year}-Q{_quarter_of(s.month)}"
        return str(s.year)

    def next(self) -> "Period":
        """Следующий период той же периодичности."""
        return Period(self.cadence, self.end)

    def prev(self) -> "Period":
        """Предыдущий период той же периодичности."""
        c, s = self.cadence, self.start
        if c is Cadence.DAILY:
            back = s - timedelta(days=1)
        elif c is Cadence.WEEKLY:
            back = s - timedelta(days=7)
        elif c is Cadence.MONTHLY:
            back = _add_months(s, -1)
        elif c is Cadence.QUARTERLY:
            back = _add_months(s, -3)
        else:
            back = date(s.year - 1, 1, 1)
        return Period(c, back)

    def to_dict(self) -> Dict[str, Any]:
        return {"cadence": self.cadence.value, "key": self.key,
                "start": self.start.isoformat(), "end": self.end.isoformat()}

    def __str__(self) -> str:  # pragma: no cover - удобство отладки
        return self.key


__all__ = ["Cadence", "Period"]
