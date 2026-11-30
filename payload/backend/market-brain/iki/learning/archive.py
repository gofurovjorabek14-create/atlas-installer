# -*- coding: utf-8 -*-
"""Универсальный исторический архив 2000-01-01 … 2026-09-01 и срез «на момент».

Зачем архив. Обучение на живых исходах упирается в календарь: горизонт в
квартал проверяется через квартал. Архив снимает это ограничение — прошлое уже
случилось, и прогноз на 2003 год можно проверить немедленно. Двадцать шесть лет
опыта набираются не за двадцать шесть лет.

Зачем УНИВЕРСАЛЬНЫЙ. Атлас должен обслуживать государство, банк, завод,
клинику, перевозчика, энергетику — и одинаково понимать, что события связаны
поверх границ отраслей и стран. Поэтому архив не «финансовые ряды», а всё, что
способно повлиять на организацию: макро-показатели, рынки, отчётность,
госрешения, законы, политика, международные отношения, войны, санкции,
торговая политика, логистика, демография, технологии, наука, здравоохранение,
эпидемии, климат, катастрофы, сырьё, решения ЦБ, валюты, статистика,
промышленное производство, энергетика, социальные сдвиги, инфраструктура.

Зачем ГЛОБАЛЬНЫЙ КОНТЕКСТ. Событие в одной точке мира меняет положение дел в
другой — через цепочки поставок, финансовые рынки, геополитическую реакцию,
цены на сырьё и поведение инвесторов. Поэтому срез «на момент» НЕ фильтруется
по региону: локальный взгляд на историю учит неверной модели мира, где
далёкое неважно. Фильтрует только время.

==========================================================================
ГЛАВНАЯ ГАРАНТИЯ: БУДУЩЕЕ НЕДОСТУПНО
==========================================================================

Симуляция бессмысленна, если модель в 2003 году «знает» про 2008-й. Утечка
будущего даёт блестящие метрики и никакого настоящего умения. Здесь она
исключена структурно:

* у каждой записи ДВЕ метки времени: ``occurred_at`` (когда произошло) и
  ``known_at`` (когда стало публично известно). Отчёт за квартал публикуется
  позже конца квартала, пересмотренная статистика — ещё позже;
* :meth:`HistoricalArchive.as_of` отдаёт только записи, у которых **обе** метки
  не позже запрошенного момента. Одной ``occurred_at`` мало: событие могло
  случиться, но быть неизвестным — и модель, «узнавшая» о нём раньше срока,
  училась бы на невозможном;
* :class:`PointInTimeView` — единственный интерфейс, который получает движок
  прогноза. Полного архива он не видит вовсе, и попытка заглянуть вперёд
  падает с ошибкой, а не возвращает пустоту (тихая пустота выглядела бы как
  «событий не было»).
"""

from __future__ import annotations

import json
import time
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .. import config

#: границы охвата, заданные владельцем продукта
ARCHIVE_START = "2000-01-01"
ARCHIVE_END = "2026-09-01"

#: длина отрезка обучения. Пять лет — не круглое число ради красоты: это
#: типичная длина полного делового цикла, поэтому внутри отрезка модель видит
#: и подъём, и спад, а не учится на одной фазе.
SEGMENT_YEARS = 5

#: категории архива. Список ЗАКРЫТ намеренно: свободные ярлыки расползаются, и
#: через год «energy», «энергетика» и «power» лежат тремя разными темами.
CATEGORIES = (
    "macro",            # ВВП, инфляция, безработица, платёжный баланс
    "markets",          # фондовые, долговые, товарные рынки
    "central_bank",     # ставки, эмиссия, валютные интервенции
    "currency",         # курсы, девальвации, режимы
    "commodity",        # нефть, газ, металлы, зерно, удобрения
    "energy",           # генерация, тарифы, поставки, аварии
    "corporate",        # отчётность, банкротства, слияния
    "government",       # решения, бюджеты, госпрограммы
    "legislation",      # законы, нормативные акты
    "politics",         # выборы, смены власти, кризисы
    "international",    # договоры, союзы, дипломатия
    "conflict",         # войны, вооружённые конфликты
    "sanctions",        # ограничения, эмбарго, экспортный контроль
    "trade",            # пошлины, соглашения, торговые войны
    "logistics",        # маршруты, порты, границы, перевозки
    "demography",       # население, миграция, урбанизация
    "technology",       # внедрения, стандарты, инфраструктура связи
    "science",          # открытия, публикации, прорывы
    "health",           # системы здравоохранения, лекарства
    "epidemic",         # эпидемии и пандемии
    "climate",          # климатические сдвиги, аномалии
    "disaster",         # природные и техногенные катастрофы
    "statistics",       # официальная статистика, переписи
    "industry",         # промышленное производство
    "social",           # социальные сдвиги, протесты, реформы
    "infrastructure",   # стройки, транспортные и энергетические объекты
)

#: сила события 0..1 — насколько широко оно способно распространиться.
#: Не «важность для истории», а РАДИУС влияния: локальный запрет на вылов рыбы
#: и мировой финансовый кризис отличаются именно им.
SEVERITY_LOCAL = 0.25
SEVERITY_REGIONAL = 0.5
SEVERITY_GLOBAL = 0.85


def to_ts(date_str: str) -> float:
    """«ГГГГ-ММ-ДД» → метка времени UTC. Единая точка разбора дат архива."""
    return datetime.strptime(date_str, "%Y-%m-%d").replace(
        tzinfo=timezone.utc).timestamp()


def to_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


class FutureLeak(Exception):
    """Попытка заглянуть за горизонт симулированного момента.

    Отдельный тип исключения, а не пустой результат: молчаливая пустота
    неотличима от «в это время ничего не происходило», и ошибка проектирования
    выглядела бы как свойство истории.
    """


@dataclass
class HistoricalEvent:
    """Одно историческое событие с двумя метками времени и провенансом."""

    event_id: str
    occurred_at: float           # когда произошло
    known_at: float              # когда стало публично известно
    category: str
    headline: str
    summary: str = ""
    #: страны/регионы в канонических ключах архива (см. iki.macro.extract)
    geos: List[str] = field(default_factory=list)
    commodities: List[str] = field(default_factory=list)
    currencies: List[str] = field(default_factory=list)
    #: направленное воздействие по каналам платформы (iki.macro.extract.IMPACT_CHANNELS)
    impact: Dict[str, float] = field(default_factory=dict)
    severity: float = SEVERITY_REGIONAL
    #: откуда факт. Пусто — недопустимо: непроверяемая запись в архиве хуже,
    #: чем её отсутствие, потому что на ней будут учиться.
    source_ref: str = ""
    #: числовое значение, если событие — это показатель (ставка, индекс, цена)
    metric: str = ""
    value: Optional[float] = None
    unit: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "HistoricalEvent":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def is_valid(self) -> bool:
        """Запись годится, если её можно проверить и она не «узнана» до того,
        как произошла."""
        return (bool(self.event_id) and bool(self.source_ref)
                and self.category in CATEGORIES
                and self.known_at >= self.occurred_at)


def _scope_key(scope: Any) -> str:
    """Канонический ключ разреза: без регистра и краевых пробелов."""
    return str(scope or "").strip().lower()


def _event_scopes(event: "HistoricalEvent") -> List[str]:
    """Разрезы, к которым относится запись.

    Событие без гео принадлежит ЕДИНСТВЕННОМУ разрезу — пустому. Оно не
    «подходит ко всем»: мировая цена нефти не является инфляцией Узбекистана,
    и подстановка одного вместо другого была бы тихой подменой ряда.
    """
    keys = [_scope_key(g) for g in (event.geos or [])]
    return [k for k in keys if k] or [""]


class PointInTimeView:
    """Окно в прошлое НА КОНКРЕТНЫЙ МОМЕНТ. Единственный вход для прогноза.

    Отдаёт только то, что к этому моменту уже произошло И уже было известно.
    Любой запрос за горизонт — :class:`FutureLeak`, а не пустой ответ.
    """

    def __init__(self, events: Sequence[HistoricalEvent], now: float):
        self._now = float(now)
        self._events = sorted(
            (e for e in events
             if e.occurred_at <= self._now and e.known_at <= self._now),
            key=lambda e: (e.known_at, e.event_id))

    @property
    def now(self) -> float:
        return self._now

    @property
    def now_date(self) -> str:
        return to_date(self._now)

    def _guard(self, ts: Optional[float]) -> None:
        if ts is not None and ts > self._now:
            raise FutureLeak(
                f"запрошено {to_date(ts)}, а симулированный момент — "
                f"{self.now_date}: будущее недоступно по построению")

    def all(self) -> List[HistoricalEvent]:
        return list(self._events)

    def since(self, ts: float, until: Optional[float] = None
              ) -> List[HistoricalEvent]:
        self._guard(until)
        hi = self._now if until is None else float(until)
        return [e for e in self._events if ts <= e.known_at <= hi]

    def recent(self, days: int) -> List[HistoricalEvent]:
        """Свежая повестка на этот момент — то, чем оперировал бы аналитик."""
        return self.since(self._now - max(1, int(days)) * 86400.0)

    def by_category(self, category: str) -> List[HistoricalEvent]:
        return [e for e in self._events if e.category == category]

    def latest_metric(self, metric: str, scope: str = ""
                      ) -> Optional[HistoricalEvent]:
        """Последнее ИЗВЕСТНОЕ на этот момент значение показателя в разрезе.

        Именно известное, а не последнее случившееся: пересмотренная статистика
        публикуется задним числом, и модель в моменте её ещё не видела.

        ``scope`` — разрез ряда, ключ страны/региона из :attr:`HistoricalEvent.geos`.
        Пустой ``scope`` означает ряд БЕЗ привязки к стране (цена нефти, мировой
        индекс), а не «любой». Разница принципиальна: без неё «последнее значение
        инфляции» вернуло бы узбекскую цифру там, где спрашивали немецкую, —
        показатель сошёлся бы по имени и разошёлся по смыслу, а проверка прогноза
        молча сравнивала бы две разные экономики.
        """
        want = _scope_key(scope)
        found = [e for e in self._events
                 if e.metric == metric and e.value is not None
                 and want in _event_scopes(e)]
        return found[-1] if found else None

    def global_context(self, days: int = 180, min_severity: float = SEVERITY_REGIONAL
                       ) -> List[HistoricalEvent]:
        """Крупные события мира за окно — ВНЕ ЗАВИСИМОСТИ от региона.

        Фильтра по гео здесь нет намеренно. Отсечь «далёкое» значило бы учить
        модель тому, что далёкое не влияет, — а оно влияет через цепочки
        поставок, рынки, цены на сырьё и реакцию инвесторов.
        """
        return [e for e in self.recent(days) if e.severity >= min_severity]


class HistoricalArchive:
    """Хранилище истории: append-only NDJSON, тот же стиль, что у остальных.

    Полный архив держит ВСЁ, включая будущее относительно любой симуляции.
    Поэтому наружу он отдаёт себя только через :meth:`view_at` — движок
    прогноза не получает архив никогда.
    """

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else (config.data_dir() / "history")
        self._path = self.root / "events.ndjson"
        self._events: List[HistoricalEvent] = []
        self._ids: set = set()
        self._loaded = False
        self._index: Optional[Dict[tuple, tuple]] = None

    # -- запись -----------------------------------------------------------
    def add(self, event: HistoricalEvent) -> bool:
        """Добавить событие. Идемпотентно по ``event_id``. Невалидное — отказ."""
        self._ensure_loaded()
        if not event.is_valid or event.event_id in self._ids:
            return False
        self._index = None                  # индекс устарел
        self.root.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
        self._events.append(event)
        self._ids.add(event.event_id)
        return True

    def add_many(self, events: Iterable[HistoricalEvent]) -> int:
        return sum(1 for e in events if self.add(e))

    # -- чтение -----------------------------------------------------------
    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._path.exists():
            return
        for line in self._path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = HistoricalEvent.from_dict(json.loads(line))
            except (json.JSONDecodeError, TypeError, KeyError):
                continue
            if ev.is_valid and ev.event_id not in self._ids:
                self._events.append(ev)
                self._ids.add(ev.event_id)
        self._events.sort(key=lambda e: (e.occurred_at, e.event_id))

    def all(self) -> List[HistoricalEvent]:
        self._ensure_loaded()
        return list(self._events)

    def __len__(self) -> int:
        self._ensure_loaded()
        return len(self._events)

    # -- индекс числовых рядов --------------------------------------------
    def _metric_index(self) -> Dict[tuple, tuple]:
        """``(показатель, разрез) → (метки известности, записи)``, по возрастанию.

        Нужен ради скорости проверки. Валидатор спрашивает «значение на момент»
        десятки тысяч раз за прогон; без индекса каждый вопрос — линейный проход
        по всему архиву, и наполнение архива настоящими рядами сделало бы
        обучение медленнее ровно в той мере, в какой оно стало осмысленнее.

        Индексируются ТОЛЬКО записи со значением: событие без числа рядом не
        стоит, и подмешивать его в ряд нельзя.
        """
        if self._index is not None:
            return self._index
        self._ensure_loaded()
        buckets: Dict[tuple, List[HistoricalEvent]] = {}
        for e in self._events:
            if not e.metric or e.value is None:
                continue
            for scope in _event_scopes(e):
                buckets.setdefault((e.metric, scope), []).append(e)
        index: Dict[tuple, tuple] = {}
        for key, evs in buckets.items():
            evs.sort(key=lambda e: (e.known_at, e.event_id))
            index[key] = ([e.known_at for e in evs], evs)
        self._index = index
        return index

    def latest_metric_at(self, metric: str, moment: Any, scope: str = ""
                         ) -> Optional[HistoricalEvent]:
        """Последнее известное на момент значение ряда — через индекс.

        Отвечает ровно то же, что :meth:`PointInTimeView.latest_metric`, но за
        логарифм вместо линейного прохода. Полного архива наружу по-прежнему не
        отдаёт: возвращается одна запись, уже прошедшая отсечку по известности.
        """
        self._ensure_loaded()
        ts = to_ts(moment) if isinstance(moment, str) else float(moment)
        found = self._metric_index().get((metric, _scope_key(scope)))
        if not found:
            return None
        stamps, events = found
        i = bisect_right(stamps, ts)
        return events[i - 1] if i else None

    def available_series(self, min_points: int = 3) -> List[tuple]:
        """Ряды ``(показатель, разрез)``, по которым вообще можно прогнозировать.

        Меньше ``min_points`` точек — ряда нет: две величины за двадцать шесть
        лет не позволяют ни установить факт, ни отличить движение от пробела.
        Симуляция берёт список отсюда, а не из зашитой константы: чем больше
        настоящих данных загрузил клиент, тем больше платформа умеет проверить —
        и наоборот, пустой архив честно даёт пустой список вместо прогнозов,
        которые нечем судить.
        """
        return sorted(k for k, (_s, evs) in self._metric_index().items()
                      if len(evs) >= max(1, int(min_points)))

    def view_at(self, moment: Any) -> PointInTimeView:
        """Срез архива на момент. Принимает и дату «ГГГГ-ММ-ДД», и метку."""
        self._ensure_loaded()
        ts = to_ts(moment) if isinstance(moment, str) else float(moment)
        return PointInTimeView(self._events, ts)

    def coverage(self) -> Dict[str, Any]:
        """Честная сводка охвата: где густо, где пусто. Нужна, чтобы видеть,
        каким периодам и темам архива доверять нельзя — в них просто мало
        записей, и «модель ничего не заметила» будет означать пробел в данных,
        а не спокойное время."""
        self._ensure_loaded()
        by_year: Dict[str, int] = {}
        by_category: Dict[str, int] = {}
        for e in self._events:
            by_year[to_date(e.occurred_at)[:4]] = by_year.get(
                to_date(e.occurred_at)[:4], 0) + 1
            by_category[e.category] = by_category.get(e.category, 0) + 1
        years = sorted(by_year)
        return {
            "events": len(self._events),
            "first": years[0] if years else "",
            "last": years[-1] if years else "",
            "by_year": {y: by_year[y] for y in years},
            "by_category": dict(sorted(by_category.items())),
            "empty_years": [str(y) for y in range(2000, 2027)
                            if str(y) not in by_year],
        }


def segments(start: str = ARCHIVE_START, end: str = ARCHIVE_END,
             years: int = SEGMENT_YEARS) -> List[tuple]:
    """Разбить период на последовательные отрезки ``(начало, конец)``.

    Последний отрезок обрезается по ``end``, а не продлевается: обучение не
    имеет права зайти за 1 сентября 2026 — дальше начинается настоящее, где
    исход ещё не наступил.
    """
    out: List[tuple] = []
    s = datetime.strptime(start, "%Y-%m-%d")
    e = datetime.strptime(end, "%Y-%m-%d")
    while s < e:
        try:
            nxt = s.replace(year=s.year + years)
        except ValueError:                     # 29 февраля
            nxt = s.replace(year=s.year + years, day=28)
        if nxt > e:
            nxt = e
        out.append((s.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d")))
        s = nxt
    return out


def load_from_records(records: Iterable[Dict[str, Any]],
                      *, source_ref: str = "") -> List[HistoricalEvent]:
    """Собрать события из внешнего источника (JSON/CSV/выгрузка).

    Основной путь наполнения архива: настоящие данные приходят отсюда, а не
    выдумываются. Запись без провенанса и без обеих меток времени отбрасывается
    — в архиве, на котором учатся, непроверяемой строке места нет.
    """
    out: List[HistoricalEvent] = []
    for i, r in enumerate(records):
        occurred = r.get("occurred_at") or r.get("date")
        if not occurred:
            continue
        occ = to_ts(occurred) if isinstance(occurred, str) else float(occurred)
        known = r.get("known_at") or occurred
        kn = to_ts(known) if isinstance(known, str) else float(known)
        ev = HistoricalEvent(
            event_id=str(r.get("event_id") or f"h_{int(occ)}_{i}"),
            occurred_at=occ, known_at=max(kn, occ),
            category=str(r.get("category", "")),
            headline=str(r.get("headline", "")),
            summary=str(r.get("summary", "")),
            geos=list(r.get("geos", [])),
            commodities=list(r.get("commodities", [])),
            currencies=list(r.get("currencies", [])),
            impact={k: float(v) for k, v in (r.get("impact") or {}).items()},
            severity=float(r.get("severity", SEVERITY_REGIONAL)),
            source_ref=str(r.get("source_ref") or source_ref),
            metric=str(r.get("metric", "")),
            value=(float(r["value"]) if r.get("value") is not None else None),
            unit=str(r.get("unit", "")))
        if ev.is_valid:
            out.append(ev)
    return out


__all__ = ["HistoricalEvent", "HistoricalArchive", "PointInTimeView", "FutureLeak",
           "segments", "load_from_records", "to_ts", "to_date",
           "ARCHIVE_START", "ARCHIVE_END", "SEGMENT_YEARS", "CATEGORIES",
           "SEVERITY_LOCAL", "SEVERITY_REGIONAL", "SEVERITY_GLOBAL"]
