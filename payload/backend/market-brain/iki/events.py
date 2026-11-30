"""Лента мировых событий (контур 24/7) -- Event Store + матчер к причинному графу.

Append-only NDJSON, тот же стиль, что ``decision/store.py``/``api/audit.py``.
Событие рождается из находки новостного коннектора (``iki.worldnews``),
опционально привязывается к корню причинного графа (``iki.causal.graph``,
см. :func:`match_root`), и опционально несёт тактическую рекомендацию,
рассчитанную фоновым демоном (см. ``iki.events_daemon``).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config
from .worldnews import NewsItem

#: категория новостного источника -> ключ корня причинного графа, если
#: заголовок/выдержка содержит одно из ключевых слов. Эвристика, не ML --
#: та же идея, что доменный whitelist iki/intake/sources.py: простое явное
#: правило лучше непрозрачной модели там, где хватает точности.
#:
#: Границы слова ОБЯЗАТЕЛЬНЫ (\\b, не голый substring): "ставк" наивной
#: substring-проверкой ложно ловит "выСТАВКа" -- тот же класс шаблонного шума,
#: от которого предостерегает docstring discovery_engine.py в каноне (широкое
#: совпадение по подстроке маскируется под сигнал, будучи частью другого слова).
_ROOT_KEYWORDS: Dict[str, List[str]] = {
    "central_bank.policy_rate": ["ключев\\w*", "ставк\\w*", "policy rate", "учётн\\w*"],
    "central_bank.inflation_rate": ["инфляц\\w*", "inflation"],
    "market.competitor_rate_rel": ["конкурент\\w*", "снизил ставку", "тариф\\w*"],
    "media.sentiment": ["настроени\\w*", "sentiment"],
}
_ROOT_PATTERNS: Dict[str, "re.Pattern"] = {
    root_key: re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE | re.UNICODE)
    for root_key, words in _ROOT_KEYWORDS.items()
}


def match_root(headline: str, summary: str = "") -> Optional[str]:
    """Текст новости -> ключ корня причинного графа, эвристикой по ключевым
    словам (см. _ROOT_KEYWORDS, с границами слова). None, если совпадений
    нет -- честно, а не подгонка под первый попавшийся корень."""
    text = f"{headline} {summary}"
    for root_key, pattern in _ROOT_PATTERNS.items():
        if pattern.search(text):
            return root_key
    return None


@dataclass
class WorldEvent:
    event_id: str
    ts: float
    headline: str
    summary: str = ""
    source_key: str = ""
    link: str = ""
    root_key: Optional[str] = None
    recommendation: Optional[Dict[str, Any]] = None
    #: КАНАЛЫ ДАВЛЕНИЯ И ГЕОГРАФИЯ — ПРИ РОЖДЕНИИ СОБЫТИЯ, а не потом.
    #: До 05.09.2026 событие несло только `root_key` (четыре корня, 5 событий
    #: из 242 с ключом), а разбор новости в девять каналов воздействия
    #: (`iki/macro/extract.py::extract_event`) жил рядом и до ленты не
    #: доезжал: картина мира видела заголовки, но не знала, по чему они бьют.
    #: Тот же класс, что «готовое русское имя не подхвачено».
    impact: Dict[str, float] = field(default_factory=dict)
    geos: List[str] = field(default_factory=list)
    #: ДАТА ПУБЛИКАЦИИ — ОТДЕЛЬНО ОТ ВРЕМЕНИ, КОГДА ПЛАТФОРМА УЗНАЛА (`ts`).
    #: До 05.09.2026 событие несло только `ts` = время скачивания, и лента,
    #: подключённая сегодня, выкладывала в «за двое суток» всё, что в ней
    #: висело: отчёты ФРС месячной давности, БМР — трёхнедельной. `ts` нужен
    #: следу событий (по дате известности) и поллингу экрана; свежесть
    #: новости судится по `published`. Нет даты ни в ленте, ни в заголовке,
    #: ни в адресе — None, и об этом говорится, а не подставляется «сейчас».
    published: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"event_id": self.event_id, "ts": self.ts, "headline": self.headline,
                "summary": self.summary, "source_key": self.source_key,
                "link": self.link, "root_key": self.root_key,
                "recommendation": self.recommendation,
                "impact": dict(self.impact), "geos": list(self.geos),
                "published": self.published}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "WorldEvent":
        published = d.get("published")
        if published is None:
            # Запись журнала, сделанная до появления поля: дата берётся из
            # заголовка или адреса, если она там есть. Журнал не переписывается.
            from .worldnews import дата_из_текста
            published = дата_из_текста(d.get("headline", ""), d.get("link", ""))
        return cls(event_id=d["event_id"], ts=d["ts"], headline=d["headline"],
                   summary=d.get("summary", ""), source_key=d.get("source_key", ""),
                   link=d.get("link", ""), root_key=d.get("root_key"),
                   recommendation=d.get("recommendation"),
                   impact=dict(d.get("impact") or {}),
                   geos=list(d.get("geos") or []),
                   published=published)

    @staticmethod
    def from_news_item(item: NewsItem) -> "WorldEvent":
        from .worldnews import дата_из_текста, дата_публикации
        eid = hashlib.sha1(item.dedup_key().encode("utf-8")).hexdigest()[:16]
        impact, geos = разобрать_воздействие(item.title, item.summary,
                                             source_key=item.source_key)
        published = дата_публикации(item.published_raw)
        if published is None:
            published = дата_из_текста(item.title, item.link)
        return WorldEvent(event_id=eid, ts=item.fetched_at, headline=item.title,
                          summary=item.summary, source_key=item.source_key,
                          link=item.link, root_key=match_root(item.title, item.summary),
                          impact=impact, geos=geos, published=published)


def когда_случилось(событие: Any) -> float:
    """Момент события для суждения о свежести: дата публикации, а без неё —
    время, когда платформа о нём узнала. Второе — верхняя граница: новость не
    могла выйти позже, чем её скачали."""
    д = событие.to_dict() if hasattr(событие, "to_dict") else (событие or {})
    for ключ in ("published", "ts"):
        з = д.get(ключ)
        if з is None:
            continue
        try:
            return float(з)
        except (TypeError, ValueError):
            continue
    return 0.0


def возраст_дней(событие: Any, now: Optional[float] = None) -> float:
    """Сколько дней событию — по дате публикации, а без неё по скачиванию."""
    момент = float(now if now is not None else time.time())
    return max(0.0, (момент - когда_случилось(событие)) / 86400.0)


def дата_известна(событие: Any) -> bool:
    д = событие.to_dict() if hasattr(событие, "to_dict") else (событие or {})
    return д.get("published") is not None


def разобрать_воздействие(заголовок: str, выдержка: str = "", *,
                          source_key: str = "") -> "tuple[Dict[str, float], List[str]]":
    """Каналы воздействия и география новости — тем же разбором, что у архива.

    Один разбор на платформу: второй словарь каналов рядом с первым разошёлся
    бы с ним. Осечка разбора не имеет права ронять приём ленты — тогда событие
    рождается без каналов, и это видно (пустой словарь), а не молчит.
    """
    try:
        from .macro.extract import extract_event
        # Подсказка географии — от ИСТОЧНИКА, не от догадки: у половины
        # узбекских новостей страна в заголовке не названа («Для бизнеса
        # снизят предоплату за газ»), а лента при этом узбекская. Разбор
        # такую подсказку принимает и отмечает отдельно (см. `unresolved`).
        м = extract_event(заголовок, выдержка, source_key=source_key,
                          scope_hint=_гео_источника(source_key))
        return dict(м.impact or {}), list(м.geos or [])
    except Exception:                                        # noqa: BLE001
        return {}, []


#: Префикс ключа ленты → страна, как её пишет разбор (`macro/extract._GEO_TERMS`).
_ГЕО_ПО_ПРЕФИКСУ = {"uz": "узбекистан", "ru": "россия", "us": "сша", "kz": "казахстан",
                    "cn": "китай", "tr": "турция", "eu": "евросоюз"}


def _гео_источника(source_key: str) -> Optional[List[str]]:
    префикс = str(source_key or "").split(".", 1)[0].lower()
    страна = _ГЕО_ПО_ПРЕФИКСУ.get(префикс)
    return [страна] if страна else None


class EventStore:
    """Append-only журнал мировых событий + очередь пересчёта по корню графа."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.events_dir()
        self._path = self.root / "events.ndjson"
        self._by_id: Dict[str, WorldEvent] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ev = WorldEvent.from_dict(d)
                self._by_id[ev.event_id] = ev   # последняя запись по id побеждает

    def _append(self, ev: WorldEvent) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n")

    def add_if_new(self, ev: WorldEvent) -> bool:
        """Идемпотентно по event_id (= хэш источник+ссылка) -- одна и та же
        новость с нескольких лент или повторный сбор не дублируется."""
        if ev.event_id in self._by_id:
            return False
        self._append(ev)
        self._by_id[ev.event_id] = ev
        return True

    def дописать_дату(self, ev: WorldEvent) -> bool:
        """Уже известному событию — дата публикации, если у записи её нет.

        Журнал до 05.09.2026 даты не хранил, а лента приносит ту же новость
        обход за обходом: как только она приходит с pubDate, запись получает
        дату новой версией строки (леджер append-only, чтения берут последнюю
        по event_id). Так старые записи выправляются сами, без переписывания
        журнала и без отдельного прогона.
        """
        было = self._by_id.get(ev.event_id)
        if было is None or ev.published is None or было.published is not None:
            return False
        было.published = ev.published
        self._append(было)
        return True

    def attach_recommendation(self, event_id: str, recommendation: Dict[str, Any]) -> None:
        """Дописать рекомендацию к уже существующему событию -- новая версия
        строки (леджер append-only, чтения берут последнюю по event_id)."""
        ev = self._by_id.get(event_id)
        if ev is None:
            raise KeyError(event_id)
        ev.recommendation = recommendation
        self._append(ev)

    def recent(self, since: Optional[float] = None, limit: int = 200) -> List[WorldEvent]:
        """Новые первыми; ``since`` -- только события строго позже метки (для
        короткого поллинга ``GET /api/events?since=``)."""
        items = sorted(self._by_id.values(), key=lambda e: e.ts, reverse=True)
        if since is not None:
            items = [e for e in items if e.ts > since]
        return items[:limit]


__all__ = ["WorldEvent", "EventStore", "match_root", "когда_случилось",
           "возраст_дней", "дата_известна"]
