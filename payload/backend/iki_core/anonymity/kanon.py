"""k-анонимный агрегатор над CanonicalEvent — единый для всех платформ.

Группирует прошедшие consent события по `group_key` (команда/зона/сегмент) и
периоду, считает уникальных субъектов сливаемым скетчем и подавляет группы, где
их меньше k (§13.2), — чтобы по витрине нельзя было «просветить» одного субъекта.

Обезличенные операционные события (видео-подсчёт, аудио-зона, рыночный сигнал)
не имеют субъекта — для них k-анонимность по субъекту не применяется (нечего
деанонимизировать), но группировка/агрегация метрик работает так же.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable

from iki_core.anonymity.sketch import _DEFAULT_EXACT_THRESHOLD, DistinctSketch
from iki_core.events.envelope import CanonicalEvent

DEFAULT_K = 5


def _check_k(k: int) -> None:
    """k-подавление точно только пока k в exact-диапазоне скетча: иначе решение
    «< k?» опёрлось бы на приближённую HLL-оценку и могло бы ошибочно НЕ подавить
    группу чуть меньше k. Реальные k малы (5..1000) — это защита от мисконфига."""
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")
    if k > _DEFAULT_EXACT_THRESHOLD:
        raise ValueError(
            f"k={k} exceeds exact-count range ({_DEFAULT_EXACT_THRESHOLD}); k-anonymity "
            "suppression would rely on an approximate HLL estimate near the threshold")


@dataclass
class GroupAggregate:
    """Накопитель одной группы (key × период)."""

    key: str
    subjects: DistinctSketch
    metric_sums: dict[str, float]
    event_count: int
    has_subjects: bool     # были ли вообще привязанные субъекты (иначе — operational)


@dataclass(frozen=True)
class MartRow:
    key: str
    subject_count: int | None
    metrics: dict[str, float] | None
    event_count: int
    suppressed: bool
    suppressed_reason: str | None = None
    time_bucket: float | None = None    # unix-начало временного окна (None — без бакетирования)


class KAnonymityAggregator:
    """Собирает CanonicalEvent в k-анонимные строки витрин."""

    def __init__(self, *, k: int = DEFAULT_K, metric_fields: Iterable[str] = ()) -> None:
        _check_k(k)
        self.k = k
        self._metric_fields = tuple(metric_fields)
        self._groups: dict[str, GroupAggregate] = {}

    def add(self, event: CanonicalEvent) -> None:
        key = event.group_key or "_ungrouped"
        g = self._groups.get(key)
        if g is None:
            g = GroupAggregate(key, DistinctSketch(), defaultdict(float), 0, False)
            self._groups[key] = g
        subject = event.subject_identifier()
        if subject is not None:
            g.subjects.add(subject)
            g.has_subjects = True
        g.event_count += 1
        for f in self._metric_fields:
            v = event.payload.get(f)
            # единый с sink предикат: числовое, но НЕ bool (bool — подкласс int)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                g.metric_sums[f] += float(v)

    def rows(self) -> list[MartRow]:
        out: list[MartRow] = []
        for key, g in sorted(self._groups.items()):
            # subject-bearing группа < k -> подавляется (§13.2)
            if g.has_subjects and not g.subjects.at_least(self.k):
                out.append(MartRow(key, None, None, g.event_count, True, "k_anonymity"))
                continue
            out.append(MartRow(
                key=key,
                subject_count=g.subjects.count() if g.has_subjects else None,
                metrics=dict(g.metric_sums),
                event_count=g.event_count,
                suppressed=False,
            ))
        return out


def aggregate(events: Iterable[CanonicalEvent], *, k: int = DEFAULT_K,
              metric_fields: Iterable[str] = ()) -> list[MartRow]:
    agg = KAnonymityAggregator(k=k, metric_fields=metric_fields)
    for e in events:
        agg.add(e)
    return agg.rows()
