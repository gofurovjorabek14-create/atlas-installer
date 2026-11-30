"""Метрики единого privacy-контура — общая операционная видимость всех платформ.

Один фасад метрик на весь общий скелет: сколько событий прошло контур, сколько
отброшено и по какой причине, в разрезе источника (`DataSource`) и класса
приватности (`PrivacyClass`), сколько псевдонимизаций/проверок согласия/приёмов
в накопитель. Так каждая платформа (телефоны, видео/аудио-локатор, Iki) получает
ОДИНАКОВУЮ операционную видимость, а не свою самодельную — это часть гармонизации
уровня 1 (единый контур → единые метрики контура).

Только стандартная библиотека — никакого prometheus_client. Экспозиция даётся
крошечным текстовым форматом (Prometheus-подобным), чтобы любой экспортёр смог
её отдать, но зависимость не тянется в беззависимостный фундамент.

ПРИВАТНОСТЬ (инвариант этого модуля):
    Метрики ОБЕЗЛИЧЕНЫ — это счётчики/датчики/тайминги в разрезе
    источника/класса/причины/исхода, и НИКОГДА не о конкретных людях. Метки
    уровня субъекта (subject/pseudonym/device_ref/…) отвергаются на входе
    (`IdentityLabelForbidden`) — fail-closed, как и остальной контур. Это не
    даёт метрикам стать каналом реидентификации (высокая кардинальность = утечка).

ПОДКЛЮЧЕНИЕ — follow-up:
    Модуль намеренно самостоятелен. `UnifiedPipeline` / `ConsentGate` / `GlobalSink`
    МОГЛИ БЫ инкрементировать этот фасад (напр. `record_event`, `record_dropped`,
    `record_consent_check`, `record_pseudonymization`, `record_sink_ingest`), но
    проводка НЕ делается здесь и сейчас — чтобы не пересечься с идущей
    оптимизацией горячего пути (sink/pseudonymize/pipeline). Встраивание вызовов —
    отдельный последующий шаг.
"""

from __future__ import annotations

import keyword
import re
from enum import Enum
from threading import Lock
from time import perf_counter

DEFAULT_NAMESPACE = "iki_contour"

#: Метки, выдающие конкретного субъекта. Метрики контура обезличены — такие метки
#: запрещены (fail-closed), иначе метрика становится каналом реидентификации.
_IDENTITY_LABELS = frozenset({
    "subject", "subject_ref", "subject_id", "subjectid", "pseudonym",
    "user", "user_id", "userid", "person", "employee", "employee_no",
    "device_ref", "device_id", "full_name", "email", "phone", "msisdn",
    "badge", "plate", "face", "voice", "biometric",
})

_NON_IDENT = re.compile(r"[^0-9A-Za-z_]")
_UNDERSCORE_RUN = re.compile(r"_+")


class IdentityLabelForbidden(ValueError):
    """Попытка пометить метрику субъект-идентифицирующей меткой (нарушение обезличивания)."""


def _sanitize_label_name(raw: str) -> str:
    """Приводит имя метки к валидному идентификатору экспозиции.

    Обрабатывает «зарезервированные» и неудобные имена, приходящие через
    `**labels` (напр. ключевые слова Python `class`/`for`, дефисы, ведущие цифры,
    зарезервированный в Prometheus префикс `__`). Детерминированно и без падений.
    """
    name = _NON_IDENT.sub("_", raw)          # только [0-9A-Za-z_]
    name = _UNDERSCORE_RUN.sub("_", name)    # схлопнуть подчёркивания (в т.ч. `__`)
    name = name.strip("_")                   # без ведущих/хвостовых `_` (убирает reserved `__`)
    if not name:
        name = "label"
    if name[0].isdigit():
        name = "n_" + name
    if keyword.iskeyword(name):              # `class`, `for`, `def`, ...
        name = name + "_"
    return name


def _coerce_label_value(value: object) -> str:
    """Значение метки → строка. Enum (`DataSource`/`PrivacyClass`) → его `.value`."""
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _escape_value(value: str) -> str:
    """Экранирование значения метки для текстовой экспозиции."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels_snapshot_key(key: tuple[tuple[str, str], ...]) -> str:
    """Канонический строковый ключ набора меток для snapshot (`""` — без меток)."""
    return ",".join(f"{n}={v}" for n, v in key)


def _labels_exposition(key: tuple[tuple[str, str], ...]) -> str:
    """`{n="v",...}` для текстовой экспозиции (`""` — без меток)."""
    if not key:
        return ""
    inner = ",".join(f'{n}="{_escape_value(v)}"' for n, v in key)
    return "{" + inner + "}"


def _fmt(value: float) -> str:
    """Целое печатаем без дробной части, иначе — как float."""
    f = float(value)
    return str(int(f)) if f.is_integer() else repr(f)


class _TimerStat:
    """Сводка тайминга (count/sum/min/max) — гистограмма-лайт без бакетов."""

    __slots__ = ("count", "total", "min", "max")

    def __init__(self) -> None:
        self.count = 0
        self.total = 0.0
        self.min: float | None = None
        self.max: float | None = None

    def add(self, seconds: float) -> None:
        self.count += 1
        self.total += seconds
        self.min = seconds if self.min is None else min(self.min, seconds)
        self.max = seconds if self.max is None else max(self.max, seconds)

    def as_dict(self) -> dict:
        avg = self.total / self.count if self.count else 0.0
        return {
            "count": self.count,
            "sum": self.total,
            "min": self.min if self.min is not None else 0.0,
            "max": self.max if self.max is not None else 0.0,
            "avg": avg,
        }


class LatencyTimer:
    """Контекст-менеджер замера латентности шага контура.

    Пример (проводка — follow-up):
        with metrics.timer("consent_seconds"):
            gate.evaluate(event)
    """

    __slots__ = ("_metrics", "_name", "_labels", "_start", "elapsed")

    def __init__(self, metrics: "ContourMetrics", name: str, labels: dict) -> None:
        self._metrics = metrics
        self._name = name
        self._labels = labels
        self._start = 0.0
        self.elapsed = 0.0

    def __enter__(self) -> "LatencyTimer":
        self._start = perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.elapsed = perf_counter() - self._start
        self._metrics.observe(self._name, self.elapsed, **self._labels)
        return False


class ContourMetrics:
    """Обезличенный фасад метрик единого контура (счётчики/датчики/тайминги).

    Потокобезопасен (общая инфраструктура контура). Хранит семейства
    метрик как {имя: {набор_меток: значение}}; набор меток без меток — пустой
    кортеж. Наружу — `snapshot()` (dict) и `exposition()` (текст).
    """

    def __init__(self, namespace: str = DEFAULT_NAMESPACE) -> None:
        self._namespace = namespace
        self._counters: dict[str, dict[tuple, float]] = {}
        self._gauges: dict[str, dict[tuple, float]] = {}
        self._timers: dict[str, dict[tuple, _TimerStat]] = {}
        self._lock = Lock()

    @property
    def namespace(self) -> str:
        return self._namespace

    # -- ключ набора меток (санитизация + обезличивающий guard) --------------

    def _key(self, labels: dict) -> tuple[tuple[str, str], ...]:
        items: list[tuple[str, str]] = []
        for raw_name, raw_val in labels.items():
            name = _sanitize_label_name(str(raw_name))
            if name.lower() in _IDENTITY_LABELS:
                raise IdentityLabelForbidden(
                    f"label {raw_name!r} is subject-identifying; contour metrics are "
                    f"anonymized — counts/rates by source/class/reason only")
            items.append((name, _coerce_label_value(raw_val)))
        items.sort()
        return tuple(items)

    # -- примитивы -----------------------------------------------------------

    def incr(self, name: str, by: float = 1.0, **labels) -> None:
        """Инкремент счётчика (монотонного) на `by` в разрезе меток."""
        key = self._key(labels)
        with self._lock:
            fam = self._counters.setdefault(name, {})
            fam[key] = fam.get(key, 0.0) + float(by)

    def set_gauge(self, name: str, value: float, **labels) -> None:
        """Установка датчика (может расти и падать) в абсолютное значение."""
        key = self._key(labels)
        with self._lock:
            self._gauges.setdefault(name, {})[key] = float(value)

    def add_gauge(self, name: str, delta: float, **labels) -> None:
        """Сдвиг датчика на `delta` (напр. +1 при входе, -1 при выходе)."""
        key = self._key(labels)
        with self._lock:
            fam = self._gauges.setdefault(name, {})
            fam[key] = fam.get(key, 0.0) + float(delta)

    def observe(self, name: str, seconds: float, **labels) -> None:
        """Наблюдение тайминга (сек) — обновляет count/sum/min/max."""
        key = self._key(labels)
        with self._lock:
            fam = self._timers.setdefault(name, {})
            stat = fam.get(key)
            if stat is None:
                stat = _TimerStat()
                fam[key] = stat
            stat.add(float(seconds))

    def timer(self, name: str, **labels) -> LatencyTimer:
        """Контекст-менеджер замера латентности → пишет в `observe(name)`."""
        return LatencyTimer(self, name, labels)

    # -- словарь контура: record_* (то, чем оперирует единый конвейер) -------

    def record_event(self, *, source, privacy_class) -> None:
        """Событие принято контуром: всего + по источнику + по классу приватности."""
        self.incr("events_processed_total")
        self.incr("events_by_source_total", source=source)
        self.incr("events_by_class_total", privacy_class=privacy_class)

    def record_passed(self, *, source=None) -> None:
        """Событие прошло consent-gate (не отброшено)."""
        self.incr("events_passed_total")
        if source is not None:
            self.incr("events_passed_by_source_total", source=source)

    def record_dropped(self, *, reason: str, source=None) -> None:
        """Событие отброшено: всего + по причине (+ опционально по источнику).

        `reason` — служебная категория (`no_consent`/`revoked`/`class_personal`/…),
        НЕ содержит контента и субъекта.
        """
        self.incr("events_dropped_total")
        self.incr("events_dropped_by_reason_total", reason=reason)
        if source is not None:
            self.incr("events_dropped_by_source_total", source=source)

    def record_pseudonymization(self, n: int = 1) -> None:
        """Выполнена(ы) псевдонимизация(и) субъекта."""
        self.incr("pseudonymizations_total", by=n)

    def record_consent_check(self, *, granted: bool) -> None:
        """Проверка согласия: всего + исход (granted|dropped)."""
        self.incr("consent_checks_total")
        self.incr("consent_checks_by_outcome_total",
                  outcome="granted" if granted else "dropped")

    def record_sink_ingest(self, *, source=None) -> None:
        """Событие принято единым накопителем."""
        self.incr("sink_ingests_total")
        if source is not None:
            self.incr("sink_ingests_by_source_total", source=source)

    def set_events_in_flight(self, n: int) -> None:
        """Датчик: событий «в полёте» в контуре сейчас (пример gauge)."""
        self.set_gauge("events_in_flight", n)

    def record_latency(self, name: str, seconds: float, **labels) -> None:
        """Явная запись латентности шага (сек) без контекст-менеджера."""
        self.observe(name, seconds, **labels)

    # -- вывод ---------------------------------------------------------------

    def snapshot(self) -> dict:
        """Снимок всех метрик.

        Форма::

            {"namespace": str,
             "counters": {name: {label_key: float}},
             "gauges":   {name: {label_key: float}},
             "timers":   {name: {label_key: {count,sum,min,max,avg}}}}

        где `label_key` — канонический `"k=v,..."` (или `""` без меток).
        """
        with self._lock:
            counters = {n: {_labels_snapshot_key(k): v for k, v in fam.items()}
                        for n, fam in self._counters.items()}
            gauges = {n: {_labels_snapshot_key(k): v for k, v in fam.items()}
                      for n, fam in self._gauges.items()}
            timers = {n: {_labels_snapshot_key(k): st.as_dict() for k, st in fam.items()}
                      for n, fam in self._timers.items()}
        return {"namespace": self._namespace, "counters": counters,
                "gauges": gauges, "timers": timers}

    def exposition(self) -> str:
        """Крошечная Prometheus-подобная текстовая экспозиция (для экспортёра)."""
        ns = self._namespace
        lines = [
            "# iki_core unified-contour metrics",
            "# anonymized: counts/rates by source/class/reason only (never per-subject)",
            f"# namespace: {ns}",
        ]
        with self._lock:
            for name in sorted(self._counters):
                fam = self._counters[name]
                for key in sorted(fam):
                    lines.append(f"{ns}_{name}{_labels_exposition(key)} {_fmt(fam[key])}")
            for name in sorted(self._gauges):
                fam = self._gauges[name]
                for key in sorted(fam):
                    lines.append(f"{ns}_{name}{_labels_exposition(key)} {_fmt(fam[key])}")
            for name in sorted(self._timers):
                fam = self._timers[name]
                for key in sorted(fam):
                    lbl = _labels_exposition(key)
                    stat = fam[key]
                    lines.append(f"{ns}_{name}_count{lbl} {stat.count}")
                    lines.append(f"{ns}_{name}_sum{lbl} {_fmt(stat.total)}")
        return "\n".join(lines) + "\n"


__all__ = [
    "ContourMetrics",
    "LatencyTimer",
    "IdentityLabelForbidden",
    "DEFAULT_NAMESPACE",
]
