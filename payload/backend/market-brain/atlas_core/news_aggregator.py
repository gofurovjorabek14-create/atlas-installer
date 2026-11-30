# -*- coding: utf-8 -*-
"""Подсистема В: новостной контур из открытых лент — вместо платного терминала.

ЗАЧЕМ. Терминал продаёт не столько котировки, сколько ЛЕНТУ: кто что сказал и
когда. Половина этой ленты лежит в открытых RSS бесплатно — надо лишь читать
её каждый день и складывать в ряд, а не читать глазами по случаю.

КАКИЕ ЛЕНТЫ ВЗЯТЫ И ПОЧЕМУ ИМЕННО ЭТИ. Список не выдуман — он ЗАМЕРЕН. Из
тринадцати проверенных лент с этой машины ответили шесть:

    Gazeta.uz         20 записей     Spot.uz          20 записей
    ФРС США           20 записей     Investing        10 записей
    Yahoo Finance     50 записей     Nasdaq           15 записей

Остальные отпали и записаны здесь, чтобы их не пробовали заново: Kun.uz и
Интерфакс-Казахстан отдают 404, МВФ — 403, Всемирный банк — битый XML, ЕЦБ —
просроченный сертификат, Podrobno.uz отвечает пустой лентой. Список открыт:
добавить источник — одна строка, и он сам попадёт в отчёт о доступности.

ЧТО ЗДЕСЬ ЧЕСТНО НАЗВАНО ПРАВИЛОМ, А НЕ ИЗМЕРЕНИЕМ.

Индекс напряжения считается по словарю: сколько заголовков за сутки содержат
слова тревоги против слов спокойствия. Это **правило**, а не измерение: никто
не проверял на невиданных данных, что рост индекса предсказывает хоть что-то.
Поэтому сигнал помечается ``ПРАВИЛО``, и на нём нельзя строить обещание.

Разница принципиальная и уже стоила платформе одной способности: предиктор
реакции ЦБ построен по такой же логике и проверку НЕ прошёл — на 512 страно-
годах его попадание совпало с базовой частотой. Здесь заранее сказано, что
это счёт по правилам, а не знание.
"""

from __future__ import annotations

import html
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

TIMEOUT = 15.0
RETRIES = 1

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0.0.0 Safari/537.36"),
    "Accept": "application/rss+xml,application/xml,text/xml,*/*",
    "Accept-Language": "ru,en;q=0.8",
}

#: Ленты, ответившие на замере. Третий элемент — регион: узбекская новость про
#: ставку весит для клиента иначе, чем американская, и смешивать их в один
#: индекс без пометки значило бы считать погоду в среднем по планете.
FEEDS: Tuple[Tuple[str, str, str], ...] = (
    ("Gazeta.uz", "https://www.gazeta.uz/ru/rss/", "UZ"),
    ("Spot.uz", "https://www.spot.uz/ru/rss/", "UZ"),
    ("ФРС США", "https://www.federalreserve.gov/feeds/press_all.xml", "US"),
    ("Investing", "https://www.investing.com/rss/news_285.rss", "WORLD"),
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex", "WORLD"),
    ("Nasdaq", "https://www.nasdaq.com/feed/rssoutbound?category=Markets",
     "WORLD"),
)

#: Триггеры: о чём новость должна быть, чтобы вообще попасть в разбор. Русские
#: и английские вместе — четыре ленты из шести англоязычные, и брать только
#: русские значило бы выбросить две трети потока.
TRIGGERS: Dict[str, Tuple[str, ...]] = {
    "ставка": ("ставк", "rate", "процентн", "refinanc", "key rate"),
    "инфляция": ("инфляц", "inflation", "цены выросли", "cpi", "подорожан"),
    "регулирование": ("регулирован", "норматив", "requirement", "regulat",
                      "постановлен", "закон", "надзор", "supervis"),
    "ликвидность": ("ликвидност", "liquidity", "фондирован", "funding",
                    "рефинансирован", "межбанк"),
    "девальвация": ("девальвац", "devalu", "курс", "exchange rate",
                    "ослабл", "укрепл"),
    "кредит": ("кредит", "заём", "займ", "credit", "loan", "микрофинанс",
               "просрочк", "npl", "default", "дефолт"),
}

#: Слова тревоги и слова спокойствия. Обе стороны нужны: индекс, считающий
#: только плохое, растёт от одного лишь объёма новостей.
#:
#: СПИСКИ РАСШИРЕНЫ ПО ЖИВОЙ ЛЕНТЕ, А НЕ ПО ПАМЯТИ. Первая редакция была
#: написана из головы, и на настоящем обходе тон не определился НИ У ОДНОГО из
#: ста тридцати пяти заголовков: «Gold prices RISE», «ДОЛГИ по зарплатам»,
#: «Board APPROVES application» — ни одного из этих слов в списках не было.
#: Индекс при этом честно отказывался считаться, то есть молчал вместо того,
#: чтобы врать, — но пользы от него не было никакой.
#:
#: Слова добавлены общефинансовые, а не подогнанные под конкретные заголовки
#: того обхода: подгонка под выборку дала бы красивое покрытие сегодня и
#: пустоту завтра.
ALARM = (
    "падени", "упал", "снизил", "обвал", "кризис", "дефолт", "ужесточ",
    "сокращ", "риск", "просрочк", "убыт", "долг", "задолженност", "банкрот",
    "спад", "потер", "штраф", "суд", "осуд", "нелегал", "запрет", "ограничен",
    "девальвац", "дорожа", "подорожа", "тревог", "проблем", "срыв",
    "crisis", "plunge", "slump", "default", "tighten", "restrict", "warn",
    "fear", "fall", "fell", "drop", "decline", "loss", "lose", "cut", "weak",
    "concern", "pressure", "sanction", "probe", "slow", "miss", "debt",
    "delinquen", "downgrade", "risk", "hike",
)
CALM = (
    "рост", "выросл", "вырос", "восстановлен", "смягч", "поддержк",
    "стабильн", "улучшен", "прибыл", "рекорд", "одобр", "запуск", "открыл",
    "расшир", "успех", "льгот", "субсиди",
    "rebound", "rally", "ease", "recover", "stabil", "improve", "boost",
    "rise", "rose", "gain", "grew", "growth", "expand", "approve", "record",
    "strong", "positive", "beat", "surge", "climb", "profit", "support",
    "cool",
)

#: Ниже этого числа отобранных заголовков индекс не считается: на пяти
#: новостях доля тревожных скачет от нуля до единицы и ничего не значит.
MIN_HEADLINES = 12

#: За сколько часов копится окно для индекса.
#:
#: ЗАЧЕМ ВООБЩЕ КОПИТЬ. Замерено на живом обходе: шесть лент отдают 135
#: записей, из них по темам рынка проходят 19, а тон определяется у девяти.
#: Индекс на девяти заголовках — это не индекс. Один обход шести лент не даёт
#: выборки по построению, сколько ни расширяй словари; выборку даёт НАКОПЛЕНИЕ.
#:
#: Двое суток — компромисс: сутки на выходных дают почти пустую ленту, неделя
#: размывает событие, ради которого индекс и нужен.
WINDOW_HOURS = 48.0


def journal_path():
    """Журнал отобранных заголовков. Окно индекса считается по нему."""
    from pathlib import Path

    try:
        from iki import config

        корень = Path(config.data_dir())
    except Exception:                                        # noqa: BLE001
        корень = Path(__file__).resolve().parent.parent / "data"
    return корень / "news" / "headlines.json"

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


# --------------------------------------------------------------------------
# Чтение и очистка
# --------------------------------------------------------------------------

def clean(raw: str) -> str:
    """Убрать разметку и лишние пробелы, развернуть HTML-мнемоники.

    Сначала мнемоники (``&amp;lt;b&amp;gt;``), потом теги — обратный порядок
    оставил бы теги, спрятанные за мнемониками, и они дошли бы до экрана.
    """
    текст = html.unescape(str(raw or ""))
    текст = _TAGS.sub(" ", текст)
    текст = html.unescape(текст)
    return _SPACES.sub(" ", текст).strip()


def _fetch(url: str, timeout: float = TIMEOUT) -> bytes:
    """Скачать ленту с ровно одной повторной попыткой."""
    последняя: Optional[Exception] = None
    for попытка in range(RETRIES + 1):
        try:
            запрос = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(запрос, timeout=timeout) as ответ:
                return ответ.read()
        except Exception as e:                               # noqa: BLE001
            последняя = e
            if попытка < RETRIES:
                time.sleep(1.0)
    raise последняя if последняя else RuntimeError("лента не ответила")


_ATOM = "{http://www.w3.org/2005/Atom}"


def parse_feed(raw: bytes) -> List[Dict[str, str]]:
    """Разобрать RSS или Atom в список записей.

    Оба формата, потому что ленты пишут кто во что горазд: ФРС отдаёт RSS,
    часть источников — Atom. Разбирается стандартным ``ElementTree``; сторонний
    парсер сюда не нужен и добавил бы зависимость ради одного цикла.
    """
    корень = ET.fromstring(raw)
    записи: List[Dict[str, str]] = []
    for узел in корень.findall(".//item"):
        записи.append({
            "title": clean(_текст(узел, "title")),
            "summary": clean(_текст(узел, "description")),
            "link": clean(_текст(узел, "link")),
            "date": clean(_текст(узел, "pubDate")),
        })
    if not записи:
        for узел in корень.findall(f".//{_ATOM}entry"):
            ссылка = узел.find(f"{_ATOM}link")
            записи.append({
                "title": clean(_текст(узел, f"{_ATOM}title")),
                "summary": clean(_текст(узел, f"{_ATOM}summary")),
                "link": (ссылка.get("href") if ссылка is not None else ""),
                "date": clean(_текст(узел, f"{_ATOM}updated")),
            })
    return записи


def _текст(узел, имя: str) -> str:
    н = узел.find(имя)
    return (н.text or "") if н is not None else ""


# --------------------------------------------------------------------------
# Отбор и счёт
# --------------------------------------------------------------------------

def match_triggers(text: str) -> List[str]:
    """Какие темы задевает заголовок. Пусто — новость не про наш рынок."""
    низ = text.lower()
    return [тема for тема, слова in TRIGGERS.items()
            if any(с in низ for с in слова)]


def _tone(text: str) -> int:
    """+1 спокойно, −1 тревожно, 0 — не понять. Счёт по словарю, не измерение."""
    низ = text.lower()
    тревога = sum(1 for с in ALARM if с in низ)
    покой = sum(1 for с in CALM if с in низ)
    if тревога > покой:
        return -1
    if покой > тревога:
        return 1
    return 0


def collect(*, fetch: Optional[Callable[[str], bytes]] = None,
            feeds: Iterable[Tuple[str, str, str]] = FEEDS,
            now: Optional[float] = None,
            path=None) -> Dict[str, Any]:
    """Обойти ленты, отобрать по темам, посчитать индекс напряжения.

    Недоступная лента не роняет обход и не молчит: она попадает в
    ``unavailable`` с причиной, и по числу доступных видно, на скольких лентах
    стоит индекс.
    """
    сейчас = now if now is not None else time.time()
    качать = fetch or _fetch
    отобранные: List[Dict[str, Any]] = []
    доступно: List[str] = []
    недоступно: List[Dict[str, str]] = []
    всего_записей = 0

    for имя, адрес, регион in feeds:
        try:
            записи = parse_feed(качать(адрес))
        except Exception as e:                               # noqa: BLE001
            недоступно.append({"feed": имя, "why": type(e).__name__})
            continue
        if not записи:
            недоступно.append({"feed": имя, "why": "лента пуста"})
            continue
        доступно.append(имя)
        всего_записей += len(записи)
        for з in записи:
            текст = f"{з['title']} {з['summary']}"
            темы = match_triggers(текст)
            if not темы:
                continue
            отобранные.append({
                "feed": имя, "region": регион, "title": з["title"],
                "link": з["link"], "date": з["date"],
                "topics": темы, "tone": _tone(текст),
            })

    # ОКНО КОПИТСЯ МЕЖДУ ОБХОДАМИ. Свежие заголовки складываются с теми, что
    # уже лежат в журнале, дедуплицируются по ссылке и обрезаются по возрасту.
    # Индекс считается по ОКНУ, а не по одному обходу: см. WINDOW_HOURS.
    окно = _merge_window(отобранные, сейчас, path=path)
    индекс = _tension(окно)
    return {
        "headlines": отобранные,
        "window": окно,
        "feeds_ok": доступно,
        "feeds_failed": недоступно,
        "scanned": всего_записей,
        "selected": len(отобранные),
        "in_window": len(окно),
        "tension": индекс,
        "at": сейчас,
        "words": _words(отобранные, доступно, недоступно, индекс, len(окно)),
    }


def _merge_window(fresh: List[Dict[str, Any]], now: float,
                  path=None) -> List[Dict[str, Any]]:
    """Сложить свежие заголовки с журналом, убрать повторы и старьё.

    Повтор ловится по ссылке: одна и та же новость висит в ленте несколько
    обходов подряд, и без дедупликации она голосовала бы в индексе трижды —
    то есть громкость новости подменяла бы их количество.
    """
    import json
    from pathlib import Path

    путь = Path(path or journal_path())
    было: List[Dict[str, Any]] = []
    try:
        with open(путь, "r", encoding="utf-8") as ф:
            данные = json.load(ф)
        если_список = данные if isinstance(данные, list) else []
        было = [з for з in если_список if isinstance(з, dict)]
    except Exception:                                        # noqa: BLE001
        было = []

    по_ссылке: Dict[str, Dict[str, Any]] = {}
    for з in было + [dict(с, seen=с.get("seen", now)) for с in fresh]:
        ключ = str(з.get("link") or z_title(з))
        if ключ and ключ not in по_ссылке:
            по_ссылке[ключ] = з

    предел = now - WINDOW_HOURS * 3600.0

    def _опубликовано(з: Dict[str, Any]) -> Optional[float]:
        # Разбор даты — платформенный, тот же, что у журнала событий; без
        # платформы (голая стандартная библиотека) дата не судится, и окно
        # остаётся по «увидено», как было.
        try:
            from iki.worldnews import дата_публикации
        except Exception:                                    # noqa: BLE001
            return None
        return дата_публикации(str(з.get("date") or ""))

    # Окно — по дате ПУБЛИКАЦИИ, когда она есть: лента, подключённая сегодня,
    # отдаёт и месячной давности пункты, и по «увидено» все они были бы
    # «за 48 часов» — тон и накал считались бы по старью.
    окно = []
    for з in по_ссылке.values():
        if float(з.get("seen") or now) < предел:
            continue
        когда = _опубликовано(з)
        if когда is not None and когда < предел:
            continue
        окно.append(з)
    try:
        from .macro_collector import write_atomic

        write_atomic(путь, окно)
    except Exception:                                        # noqa: BLE001
        pass                        # журнал не условие работы: окно уже в руках
    return окно


def z_title(з: Dict[str, Any]) -> str:
    """Запасной ключ дедупликации, когда ссылки в ленте нет."""
    return str(з.get("title") or "")[:120]


def _tension(headlines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Индекс напряжения: доля тревожных среди тех, у кого тон определён.

    ЭТО ПРАВИЛО, А НЕ ИЗМЕРЕНИЕ, и помечено так намеренно. Никто не проверял
    на невиданных данных, что рост этого индекса предсказывает хоть что-нибудь.
    Он полезен как счётчик — «сегодня тревожных заголовков вдвое больше
    вчерашнего» проверяемо и воспроизводимо, — но строить на нём обещание
    нельзя, и платформа этого не делает.
    """
    с_тоном = [з for з in headlines if з["tone"] != 0]
    if len(с_тоном) < MIN_HEADLINES:
        return {"ok": False, "basis": "отказ",
                "why": (f"заголовков с определённым тоном "
                        f"{len(с_тоном)} — меньше {MIN_HEADLINES}. На такой "
                        f"горстке доля тревожных скачет от нуля до единицы и "
                        f"ничего не значит")}
    тревожных = sum(1 for з in с_тоном if з["tone"] < 0)
    доля = тревожных / len(с_тоном)
    уровень = ("напряжённо" if доля >= 0.66 else
               "спокойно" if доля <= 0.34 else "смешанно")
    return {"ok": True, "basis": "правило", "value": round(доля, 3),
            "level": уровень, "alarm": тревожных, "counted": len(с_тоном),
            "why": ("счёт по словарю тревожных и спокойных слов. Это правило, "
                    "а не измерение: связь индекса с чем-либо на невиданных "
                    "данных не проверялась, и обещаний на нём платформа не "
                    "строит")}


def _words(headlines, ok, failed, tension, in_window: int = 0) -> str:
    части = [f"Прочитано лент: {len(ok)} из {len(ok) + len(failed)}."]
    if failed:
        части.append("Не ответили: "
                     + ", ".join(f"{н['feed']} ({н['why']})" for н in failed)
                     + ".")
    части.append(f"Отобрано по темам рынка: {len(headlines)}; в окне за "
                  f"последние двое суток — {in_window}.")
    if tension.get("ok"):
        части.append(f"Тон ленты — {tension['level']}: тревожных "
                     f"{tension['alarm']} из {tension['counted']}. "
                     f"Это счёт по словарю, а не измеренный прогноз.")
    else:
        части.append(f"Индекс напряжения не считается: {tension.get('why')}.")
    return " ".join(части)


def by_topic(report: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Разложить отобранное по темам — для экрана и для каузального разбора."""
    по_темам: Dict[str, List[Dict[str, Any]]] = {}
    for з in report.get("headlines") or []:
        for т in з["topics"]:
            по_темам.setdefault(т, []).append(з)
    return по_темам
