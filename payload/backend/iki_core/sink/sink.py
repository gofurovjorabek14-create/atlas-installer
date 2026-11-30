"""Единый накопитель CanonicalEvent — одно место сбора для всех платформ.

Все платформы (после consent → pseudonymize) пишут CanonicalEvent сюда; накопитель
хранит агрегаты (единый источник истины для витрин) и отвечает на глобальные
k-анонимные запросы. Приватность в центре: принимаются только псевдонимизированные/
обезличенные события — прямые идентификаторы отвергаются на входе (§07/I4).

Производительность: агрегаты по (source, group_key) обновляются ИНКРЕМЕНТАЛЬНО
при приёме, поэтому запрос витрины стоит O(групп), а не O(событий) — без
пересчёта всего потока на каждый запрос. Полный поток событий хранится только
если передан `store` (для детального доступа/retention); для витрин он не нужен.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Iterable, Protocol

from iki_core.anonymity.kanon import MartRow, _check_k
from iki_core.anonymity.sketch import DistinctSketch
from iki_core.events.classes import (
    DIRECT_IDENTIFIERS as _DIRECT_IDENTIFIERS,
    DIRECT_IDENTIFIERS_SET as _DIRECT_IDENTIFIERS_SET,
)
from iki_core.events.envelope import CanonicalEvent


class DirectIdentifierRejected(ValueError):
    """MUST §07/I4: прямые идентификаторы не копятся в центральном накопителе."""


class SinkStore(Protocol):
    def append(self, event: CanonicalEvent) -> None: ...
    def all(self) -> list[CanonicalEvent]: ...
    def __len__(self) -> int: ...
    def purge_groups(self, groups: Iterable[tuple[str, str, int]], *,
                     bucket_seconds: float | None) -> int: ...


def _group_of(event: CanonicalEvent) -> tuple[str, str, float]:
    """Ключ группировки события: (source, group_key, unixtime).

    Единственное определение на весь накопитель — им пользуются и `_accumulate`,
    и журналы. Расхождение означало бы, что память и диск чистят разные группы."""
    return (event.source.value,
            event.group_key or "_ungrouped",
            event.occurred_at.timestamp() if event.occurred_at is not None else 0.0)


class InMemorySinkStore:
    def __init__(self) -> None:
        self._events: list[CanonicalEvent] = []

    def append(self, event: CanonicalEvent) -> None:
        self._events.append(event)

    def all(self) -> list[CanonicalEvent]:
        return list(self._events)

    def __len__(self) -> int:
        return len(self._events)

    def purge_groups(self, groups: Iterable[tuple[str, str, int]], *,
                     bucket_seconds: float | None) -> int:
        """Retention в памяти — та же семантика, что у SQLite-журнала.

        Реализовано и здесь, чтобы тесты на in-memory ловили расхождение поведения,
        а не проходили мимо него (именно так исходный дефект и остался незамеченным)."""
        wanted = set(groups)
        keep: list[CanonicalEvent] = []
        removed = 0
        for event in self._events:
            src, gkey, ts = _group_of(event)
            bucket = 0 if bucket_seconds is None else int(ts // bucket_seconds)
            if (src, gkey, bucket) in wanted:
                removed += 1
            else:
                keep.append(event)
        self._events = keep
        return removed


class _GroupAcc:
    """Инкрементальный агрегат одной группы (source × group_key)."""

    __slots__ = ("subjects", "metric_sums", "event_count", "has_subjects", "last_ts")

    def __init__(self) -> None:
        self.subjects = DistinctSketch()
        self.metric_sums: dict[str, float] = defaultdict(float)
        self.event_count = 0
        self.has_subjects = False
        self.last_ts = 0.0            # unixtime последнего события группы (для retention)


class GlobalSink:
    """Единый канал приёма + инкрементальный накопитель + k-анонимный запрос."""

    def __init__(self, *, store: SinkStore | None = None, k: int = 5,
                 bucket_seconds: float | None = None) -> None:
        _check_k(k)
        self._store = store               # опционально: полный поток (детально/retention)
        self._k = k
        # bucket_seconds задаёт временнóе окно: агрегат ведётся по (group_key, окно),
        # и каждое окно — САМОСТОЯТЕЛЬНАЯ k-анонимная ячейка (нельзя «просветить»
        # субъекта ни по месту, ни по времени). None — без бакетирования (как раньше,
        # одна вечная ячейка на группу) — полная обратная совместимость.
        self._bucket_seconds = bucket_seconds
        self._seq = 0
        self._sources: set[str] = set()
        # инкрементальные агрегаты: source -> (group_key, bucket_id) -> _GroupAcc
        self._agg: dict[str, dict[tuple[str, int], _GroupAcc]] = defaultdict(dict)
        # долговечность: если журнал не пуст, восстанавливаем витрины при старте
        if self._store is not None:
            self._rebuild_from_store()

    def _rebuild_from_store(self) -> None:
        """Восстановить инкрементальные агрегаты из долговечного журнала (при старте).

        Повтор сохранённых событий через тот же `_accumulate` воспроизводит витрины и
        k-анонимность БАЙТ-В-БАЙТ — данные переживают перезапуск, приватность та же."""
        for event in self._store.all():
            self._sources.add(event.source.value)
            self._accumulate(event)
            self._seq += 1

    def _bucket_id(self, event: CanonicalEvent) -> int:
        """Индекс временного окна события (0, если бакетирование выключено или нет
        времени — тогда группа ведёт себя как единая вечная ячейка)."""
        if self._bucket_seconds is None or event.occurred_at is None:
            return 0
        return int(event.occurred_at.timestamp() // self._bucket_seconds)

    def ingest(self, event: CanonicalEvent) -> CanonicalEvent:
        self._reject_direct_identifiers(event)
        self._seq += 1
        self._sources.add(event.source.value)
        if self._store is not None:
            self._store.append(event)
        self._accumulate(event)
        return event

    def ingest_many(self, events: Iterable[CanonicalEvent]) -> int:
        n = 0
        for e in events:
            self.ingest(e)
            n += 1
        return n

    def _accumulate(self, event: CanonicalEvent) -> None:
        key = (_group_of(event)[1], self._bucket_id(event))
        groups = self._agg[event.source.value]
        acc = groups.get(key)
        if acc is None:
            acc = _GroupAcc()
            groups[key] = acc
        subject = event.subject_identifier()
        if subject is not None:
            acc.subjects.add(subject)
            acc.has_subjects = True
        acc.event_count += 1
        if event.occurred_at is not None:
            ts = event.occurred_at.timestamp()
            if ts > acc.last_ts:
                acc.last_ts = ts
        for name, v in event.payload.items():
            # единый с kanon предикат: числовое (в т.ч. Decimal/IntEnum), но НЕ bool
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                acc.metric_sums[name] += float(v)

    def purge(self, *, now: datetime, max_age_seconds: float) -> int:
        """Retention: удаляет группы, чьи данные старше max_age (минимизация данных,
        §15). Возвращает число удалённых групп. Вызывается по расписанию.

        Удаление идёт И в памяти, И в долговечном журнале. Чистить только память
        нельзя: `_rebuild_from_store` при следующем старте переиграет журнал и
        воскресит всё удалённое — обещание об удалении данных оказалось бы ложным."""
        cutoff = now.timestamp() - max_age_seconds
        purged: list[tuple[str, str, int]] = []
        for src in list(self._agg):
            groups = self._agg[src]
            for key in [k for k, acc in groups.items() if acc.last_ts < cutoff]:
                del groups[key]      # key = (group_key, bucket_id) — окно целиком
                purged.append((src, key[0], key[1]))
            if not groups:
                del self._agg[src]
                self._sources.discard(src)
        if purged and self._store is not None:
            purge_groups = getattr(self._store, "purge_groups", None)
            if purge_groups is None:
                raise NotImplementedError(
                    f"{type(self._store).__name__} не умеет purge_groups: срок хранения "
                    "не подействует на диске, и перезапуск вернёт удалённые данные. "
                    "Реализуйте purge_groups (см. SinkStore) — молча переудерживать нельзя.")
            # события журнала уходят вместе с группой; счётчик приёма следует за ними,
            # иначе total() разойдётся с журналом после перезапуска
            self._seq -= purge_groups(purged, bucket_seconds=self._bucket_seconds)
        return len(purged)

    @staticmethod
    def _reject_direct_identifiers(event: CanonicalEvent) -> None:
        ref = event.subject_ref
        if ref is not None and not ref.startswith("u_"):
            raise DirectIdentifierRejected(
                f"subject_ref {ref!r} is not a pseudonym (§07 — центр хранит только псевдонимы)")
        # быстрый путь: обычно прямых идентификаторов в payload нет
        if not _DIRECT_IDENTIFIERS_SET.isdisjoint(event.payload):
            bad = next(f for f in _DIRECT_IDENTIFIERS if f in event.payload)
            raise DirectIdentifierRejected(f"direct identifier {bad!r} forbidden in the sink (§07/I4)")

    # -- запросы -----------------------------------------------------------

    def total(self) -> int:
        return self._seq

    def sources(self) -> set[str]:
        return set(self._sources)

    def query(self, *, source: str | None = None, metric_fields: Iterable[str] = ()) -> list[MartRow]:
        """Глобальная k-анонимная витрина из инкрементальных агрегатов. O(групп)."""
        fields = tuple(metric_fields)
        rows: list[MartRow] = []
        sources = [source] if source is not None else sorted(self._agg)
        bs = self._bucket_seconds
        for src in sources:
            for (gkey, bucket_id), acc in sorted(self._agg.get(src, {}).items()):
                tb = float(bucket_id) * bs if bs is not None else None
                if acc.has_subjects and not acc.subjects.at_least(self._k):
                    rows.append(MartRow(gkey, None, None, acc.event_count, True,
                                        "k_anonymity", tb))
                    continue
                metrics = ({f: acc.metric_sums.get(f, 0.0) for f in fields}
                           if fields else dict(acc.metric_sums))
                rows.append(MartRow(
                    key=gkey,
                    subject_count=acc.subjects.count() if acc.has_subjects else None,
                    metrics=metrics,
                    event_count=acc.event_count,
                    suppressed=False,
                    time_bucket=tb,
                ))
        return rows
