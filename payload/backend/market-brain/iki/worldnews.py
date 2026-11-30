"""Новостной RSS-коннектор -- лента мировых/отраслевых событий (контур 24/7).

По той же схеме, что коннекторы OSINT-разведки канонического iki-platform
(regex-парсер RSS/Atom без внешних зависимостей, сеть инъецируется через
``fetch_fn`` -- офлайн-тестируемо, детерминированно) — но для обычных
новостей (ЦБ/госстат/деловые СМИ), а не бюллетеней утечек. Тот пакет
(``iki.osint``) в этот форк не переносился (часть надзорного контура
Метатрона); этот модуль самостоятельный и business-only.

Один HTTP-запрос на источник, стандартная библиотека, стандартные вызовы
``fetch_fn(url) -> str`` (внедряется вызывающим кодом -- продакшен передаёт
реальный HTTP-клиент, тесты передают фикстуру).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence

_ITEM = re.compile(r"<(?:item|entry)\b(.*?)</(?:item|entry)>", re.S | re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_DESC = re.compile(r"<(?:description|summary|content)[^>]*>(.*?)</", re.S | re.I)
#: Atom кладёт URL в атрибут href самозакрывающегося тега (`<link href=".."/>`),
#: RSS -- в текстовое содержимое (`<link>..</link>`). Проверяются оба вида
#: отдельными регэксами -- одна попытка на оба случая давала пустые группы
#: на самозакрытой форме (было: '' вместо href на реальном Atom-фиде).
_LINK_HREF = re.compile(r'<link\b[^>]*\bhref="([^"]*)"', re.I)
_LINK_TEXT = re.compile(r"<link[^>]*>(.*?)</link>", re.S | re.I)
_DATE = re.compile(r"<(?:pubDate|published|updated|dc:date)[^>]*>(.*?)</", re.S | re.I)
_TAGS = re.compile(r"<!\[CDATA\[|\]\]>|<[^>]+>")
_WS = re.compile(r"\s+")

#: потолок находок из одной ленты за один сбор (детерминированная отсечка)
_MAX_ITEMS = 25


def _clean(s: str) -> str:
    # HTML-мнемоники раскодируются, иначе клиент читает «RXO&#8217;s curve
    # freight market forecast&#8230;» и «BMO Trucking &#124; FreightWaves» —
    # так эти ленты и отдают апострофы, тире и вертикальную черту. Дважды:
    # часть лент экранирует амперсанд повторно (&amp;#8217;).
    import html as _html
    s = _html.unescape(_html.unescape(s or ""))
    return _WS.sub(" ", _TAGS.sub("", s)).strip()


@dataclass
class NewsSource:
    """Одна настроенная новостная лента."""

    key: str                    # стабильный ключ ("uz.cbu.press")
    name: str                   # человекочитаемое имя
    url: str                    # RSS/Atom feed URL
    category: str = "international"   # категория для каденции (wde/scheduler.py)
    #: Применять ли фильтр релевантности (is_business_relevant) к находкам
    #: этой ленты. По умолчанию ДА -- общие/смешанные ленты (деловые СМИ,
    #: агрегаторы) несут наравне с деловыми и посторонние темы (кино,
    #: спорт, шоу-бизнес). False -- только для источников, которые УЖЕ по
    #: своей природе однотемные (пресс-релизы центробанка и т.п.): там
    #: фильтр по ключевым словам скорее ОШИБОЧНО отбросит легитимную
    #: новость, не содержащую ни одного из слов списка, чем отсеет шум.
    topic_filter: bool = True


@dataclass
class NewsItem:
    """Одна запись из RSS/Atom-ленты."""

    source_key: str
    title: str
    summary: str = ""
    link: str = ""
    published_raw: str = ""
    fetched_at: float = field(default_factory=time.time)

    def dedup_key(self) -> str:
        """Стабильный ключ для дедупликации: источник + ссылка (или заголовок,
        если ссылки нет -- некоторые Atom-ленты кладут её в атрибут href)."""
        return f"{self.source_key}::{self.link or self.title}"

    def to_dict(self) -> dict:
        return {"source_key": self.source_key, "title": self.title,
                "summary": self.summary, "link": self.link,
                "published_raw": self.published_raw, "fetched_at": self.fetched_at}


def parse_feed(xml_text: str, source_key: str, max_items: int = _MAX_ITEMS
              ) -> List[NewsItem]:
    """RSS/Atom -> список находок. Не бросает исключений на кривой XML --
    просто не находит совпадений (репутация источника решается вызывающим
    кодом, не здесь)."""
    out: List[NewsItem] = []
    for m in list(_ITEM.finditer(xml_text or ""))[:max_items]:
        block = m.group(1)
        t = _TITLE.search(block)
        d = _DESC.search(block)
        dt = _DATE.search(block)
        href_m = _LINK_HREF.search(block)
        text_m = _LINK_TEXT.search(block)
        link = (href_m.group(1) if href_m else "") or (text_m.group(1) if text_m else "")
        out.append(NewsItem(
            source_key=source_key,
            title=_clean(t.group(1)) if t else "",
            summary=_clean(d.group(1)) if d else "",
            link=_clean(link),
            published_raw=_clean(dt.group(1)) if dt else ""))
    return [it for it in out if it.title]


# --------------------------------------------------------------------------
# Дата публикации — отдельно от времени скачивания
# --------------------------------------------------------------------------
#
# ДЕФЕКТ, КОТОРЫЙ ЭТО ЗАКРЫВАЕТ (05.09.2026, живой экран «Мировые
# показатели»). Событие получало время СКАЧИВАНИЯ, а дата публикации из ленты
# разбиралась здесь и дальше не шла никуда. Замер по 13 лентам банковского
# профиля: у ФРС медиана возраста пункта 32 дня, у БМР 19, у ЦБ России 8–9, у
# lex.uz 12 — и все они входили в «за двое суток в потоке», потому что за
# двое суток были СКАЧАНЫ. Сценарий «к чему готовиться» опирался на отчёты от
# 12 и 25 августа как на свежие. Владелец: даже месячной давности новость —
# старая; она годится поправить вектор, но не строить на ней сегодняшний ход.
#
# Разбор один на платформу: `добор_истории` зовёт его же.

_МЕСЯЦЫ_RFC = {м: н for н, м in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}

_RFC822 = re.compile(
    r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?"
    r"\s*(Z|GMT|UTC|[+-]\d{4})?")
_ISO = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?"
    r"(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?")
#: Дата в самом заголовке — так подписывает отчёты ЦБ России: «…(25.08.2026)».
_В_ЗАГОЛОВКЕ = re.compile(r"(?<![\d.])(\d{2})\.(\d{2})\.(\d{4})(?![\d.])")
#: Дата в адресе — так строят ссылки uz.gazeta, spot, podrobno: /2026/09/04/.
_В_ССЫЛКЕ = re.compile(r"/(20\d{2})[/-](\d{2})[/-](\d{2})(?=[/\-?#]|$)")


def _смещение_секунд(зона: Optional[str]) -> int:
    """«+0500» / «+05:00» → секунды; Z, GMT, UTC и пустое → 0."""
    з = (зона or "").strip().upper()
    if not з or з in ("Z", "GMT", "UTC"):
        return 0
    знак = -1 if з[0] == "-" else 1
    цифры = з[1:].replace(":", "")
    try:
        return знак * (int(цифры[:2]) * 3600 + int(цифры[2:4]) * 60)
    except ValueError:
        return 0


def _момент(год: int, мес: int, день: int, ч: int = 0, мин: int = 0,
            с: int = 0, зона: Optional[str] = None) -> Optional[float]:
    """Секунды от эпохи по UTC. Несуществующая дата (31 февраля) — None, а
    не «ближайшая похожая»: выдуманная дата хуже отсутствующей."""
    import datetime as _dt
    try:
        т = _dt.datetime(год, мес, день, ч, мин, с, tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    return т.timestamp() - _смещение_секунд(зона)


def дата_публикации(сырое: str) -> Optional[float]:
    """Дата публикации из pubDate / published / updated ленты, в секундах UTC.

    Возвращать «сейчас» при неудаче нельзя ни в каком виде: именно так
    история и превращается в один сегодняшний день. Часовой пояс учитывается:
    без него «10:00 +0500» читалось бы как 10:00 UTC — пять часов ошибки, и
    новость, вышедшая утром, «опережала» бы курс, назначенный днём.
    """
    т = str(сырое or "").strip()
    if not т:
        return None
    м = _RFC822.search(т)
    if м:
        мес = _МЕСЯЦЫ_RFC.get(м.group(2).title())
        if мес:
            return _момент(int(м.group(3)), мес, int(м.group(1)),
                           int(м.group(4) or 0), int(м.group(5) or 0),
                           int(м.group(6) or 0), м.group(7))
    м = _ISO.search(т)
    if м:
        return _момент(int(м.group(1)), int(м.group(2)), int(м.group(3)),
                       int(м.group(4) or 0), int(м.group(5) or 0),
                       int(м.group(6) or 0), м.group(7))
    return None


def дата_из_текста(заголовок: str, ссылка: str = "") -> Optional[float]:
    """Дата из заголовка «(25.08.2026)» или из адреса «/2026/09/04/» — для
    лент без pubDate и для записей журнала, сделанных до того, как дата
    публикации стала полем события. Нет ни того, ни другого — None."""
    for м in _В_ЗАГОЛОВКЕ.finditer(заголовок or ""):
        когда = _момент(int(м.group(3)), int(м.group(2)), int(м.group(1)))
        if когда is not None:
            return когда
    м = _В_ССЫЛКЕ.search(ссылка or "")
    if м:
        return _момент(int(м.group(1)), int(м.group(2)), int(м.group(3)))
    return None


#: Явный allow-list деловых/экономических тем (RU+EN, границы слова -- та же
#: защита от ложных совпадений по подстроке, что и _ROOT_KEYWORDS в events.py:
#: "рынок" не должен ловить "прирынок" и т.п.). Смешанные ленты несут наравне
#: с деловыми новостями кино/спорт/шоу-бизнес -- лента обязана быть "по делу",
#: не всем подряд, что попало в RSS агрегатора.
_BUSINESS_WORDS = [
    r"эконом\w*", r"финанс\w*", r"банк\w*", r"ставк\w*", r"инфляц\w*",
    r"рынок", r"рынк\w*", r"бизнес\w*", r"компани\w*", r"инвестиц\w*",
    r"экспорт\w*", r"импорт\w*", r"налог\w*", r"бюджет\w*", r"ввп",
    r"валют\w*", r"курс\w*", r"кредит\w*", r"торгов\w*", r"акци[а-я]*",
    # «цен[а-я]*» ЛОВИЛО «ЦЕНтр». На живой ленте из-за этого проходило
    # «Центр современного искусства готовится к открытию», а следом липло к
    # ключевой ставке. Тот же класс, что «выставка» под «ставка»: корень
    # слишком короткий. Нужны формы слова «цена», а не всё на «цен».
    r"бирж\w*", r"тариф\w*", r"цен[аыуе]\b", r"ценам?и?\b", r"ценах\b",
    r"подорожа\w*", r"подешеве\w*", r"доход\w*", r"прибыл\w*",
    r"убыт\w*", r"санкци\w*", r"промышленност\w*", r"производств\w*",
    r"предприят\w*", r"сделк[аи]", r"ipo", r"аналитик\w*", r"ввп",
    r"econom\w*", r"financ\w*", r"\bbank\w*", r"market\w*", r"business\w*",
    r"invest\w*", r"\btrade\b", r"trading", r"tariff\w*", r"export\w*",
    r"import\w*", r"\btax\w*", r"budget\w*", r"\bgdp\b", r"currenc\w*",
    r"\brate\b", r"rates\b", r"inflation\w*", r"\bstock\w*", r"\bshare\w*",
    r"\bipo\b", r"analyst\w*", r"compan\w*", r"industr\w*", r"revenue\w*",
    r"profit\w*", r"\bloss\b", r"sanction\w*",
    # ЛОГИСТИКА И ЦЕПОЧКА ПОСТАВОК. Словарь писался под МФО, и торговые ленты
    # им отсеивались: «Port congestion in Ningbo delays container shipments» не
    # содержало ни одного «делового» слова из списка выше. Для купли-продажи
    # товаров порт, контейнер, фрахт и таможня — это и есть деловые новости.
    r"порт\w*", r"контейнер\w*", r"фрахт\w*", r"таможн\w*", r"груз\w*",
    r"логистик\w*", r"перевозк\w*", r"поставк\w*", r"поставщик\w*",
    r"склад\w*", r"судн[оа]", r"суда\b", r"танкер\w*", r"пошлин\w*",
    r"квот\w*", r"эмбарго", r"дефицит\w*", r"погранпереход\w*",
    r"\bport\b", r"ports\b", r"container\w*", r"freight\w*", r"cargo\w*",
    r"shipping", r"shipment\w*", r"vessel\w*", r"tanker\w*", r"customs\b",
    r"logistic\w*", r"supply chain", r"supplier\w*", r"warehouse\w*",
    r"congestion", r"embargo", r"shortage\w*", r"terminal\w*", r"berth\w*",
    r"quota\w*", r"duty\b", r"duties\b", r"transit\w*", r"corridor\w*",
    # ФИНАНСЫ И МАКРО (05.09.2026). На размеченной выборке лент профиля
    # «банки и финансы» фильтр отбрасывал 19 заголовков из 54 с воздействием:
    # «деловая активность продолжила рост», «рост цен замедлился», «ипотечные
    # каникулы», «Fitch повысило прогноз» — ни одного слова из списка выше.
    # Слова ниже — те, что стояли в отброшенных, плюс лексика кредитора.
    r"активност\w*", r"цен\b", r"ипотек\w*", r"ипотечн\w*", r"рейтинг\w*",
    r"за[её]мщик\w*", r"займ\w*", r"микрозайм\w*", r"мфо", r"микрофинанс\w*",
    r"авторын\w*", r"продаж\w*", r"законодательн\w*", r"норматив\w*",
    r"лимит\w*", r"ликвидност\w*", r"депозит\w*", r"резерв\w*", r"платеж\w*",
    r"платёж\w*", r"перевод\w*", r"мигрант\w*", r"зарплат\w*", r"пенси\w*",
    r"регулятор\w*", r"\bцб\b", r"центробанк\w*", r"просроч\w*", r"долг\w*",
    r"каникул\w*", r"lending", r"\bloans?\b", r"credit\w*", r"mortgage\w*",
    r"rating\w*", r"central bank", r"monetary", r"\bbond\w*", r"\bdebt\b",
    r"default\w*", r"deposit\w*", r"liquidity", r"remittance\w*",
]
# "контракт"/"deal"/"contract" сознательно НЕ в списке: на живых лентах ловили
# в основном спортивные контракты игроков ("продлил контракт с «Манчестер
# Сити»"), а не деловые сделки -- слишком общее слово для обоих доменов сразу.
_BUSINESS_PATTERN = re.compile(r"\b(?:" + "|".join(_BUSINESS_WORDS) + r")\b",
                               re.IGNORECASE | re.UNICODE)


def is_business_relevant(title: str, summary: str = "") -> bool:
    """По делу (экономика/финансы/бизнес) или мимо кассы (кино, спорт,
    шоу-бизнес и прочее, что попадает в общие ленты СМИ наравне с деловыми
    новостями). Явный allow-list словами, не модель -- прозрачно и
    детерминировано, как и весь остальной матчинг в этом контуре.

    СМОТРИМ ЗАГОЛОВОК, А НЕ ТЕЛО. Раньше искали в «title + summary», и фильтр
    пропускал 78 новостей из 78: у любой заметки в теле найдётся «компания»,
    «рынок» или «цены», даже если она про открытие выставки. Заголовок —
    единственное, что видит клиент в ленте, он и решает."""
    return bool(_BUSINESS_PATTERN.search(title or ""))


def collect_news(sources: Sequence[NewsSource],
                 fetch_fn: Callable[[str], str],
                 on_error: Optional[Callable[[NewsSource, Exception], None]] = None
                 ) -> List[NewsItem]:
    """Собрать находки со всех источников. Ошибка одного источника (сеть,
    таймаут, битый ответ) не должна ронять сбор остальных -- поймана и
    передана в ``on_error`` (по умолчанию тихо пропускается, как это принято
    у остальных коннекторов широкой развёртки А4)."""
    out: List[NewsItem] = []
    for s in sources:
        try:
            xml_text = fetch_fn(s.url)
        except Exception as e:            # сеть недоступна/таймаут/DNS -- не фатально
            if on_error:
                on_error(s, e)
            continue
        items = parse_feed(xml_text, s.key)
        if s.topic_filter:
            items = [it for it in items if is_business_relevant(it.title, it.summary)]
        out.extend(items)
    return out


#: Стартовый набор — реальные, проверенные вживую RSS-ленты (не угаданные
#: пути: у каждой снят HTTP 200 + разобран реальным parse_feed() на живом
#: содержимом перед тем, как попасть сюда, см. диагностику 2026-07-26).
#: Дальнейшие ленты подключаются конфигурацией, не хардкодом -- см.
#: events_store.NewsWatchConfig.
DEFAULT_SOURCES: List[NewsSource] = [
    # ВСЕ источники фильтруются -- проверка на живых данных 2026-07-26
    # опровергла исходное допущение "деловая секция публикатора = само по
    # себе по теме": в ленте BBC "business" реально были ADHD на рабочем
    # месте, свадебное законодательство, аренда жилья с животными. Раз
    # даже "деловой" раздел крупного издания несёт постороннее -- узды
    # topic_filter=False достойна только пустая лента (её тут нет).
    NewsSource(key="uz.cbu.press", name="Центральный банк РУз — пресс-релизы",
              url="https://cbu.uz/ru/press_center/news/rss/", category="central_bank"),
    NewsSource(key="uz.gazeta", name="Gazeta.uz — новости Узбекистана",
              url="https://www.gazeta.uz/ru/rss/", category="international"),
    NewsSource(key="uz.spot", name="Spot.uz — бизнес Узбекистана",
              url="https://www.spot.uz/ru/rss/", category="international"),
    # ТОРГОВЛЯ И ЛОГИСТИКА ВМЕСТО БИРЖЕВОЙ ЛЕНТЫ.
    #
    # Здесь стояли WSJ World, BBC Business и Investing.com «новости фондового
    # рынка». На живой проверке 26.08.2026 они дали ровно то, чего клиенту не
    # нужно: «AI-picked small-cap stocks are both up +41% MTD», «Domino's Pizza
    # swings to FY loss», «Back to school: how to save on uniform costs». Для
    # купли-продажи товаров решают суда, порты, фрахт и пошлины — их и слушаем.
    # Каждый адрес проверен живым запросом; не ответивший в список не попал.
    NewsSource(key="intl.gcaptain", name="gCaptain — судоходство",
              url="https://gcaptain.com/feed/", category="logistics"),
    NewsSource(key="intl.loadstar", name="The Loadstar — контейнерная логистика",
              url="https://theloadstar.com/feed/", category="logistics"),
    NewsSource(key="intl.freightwaves", name="FreightWaves — грузоперевозки и фрахт",
              url="https://www.freightwaves.com/feed", category="logistics"),
    NewsSource(key="intl.joc", name="JOC — морская торговля",
              url="https://www.joc.com/rss.xml", category="trade"),
    NewsSource(key="intl.supplychaindive", name="Supply Chain Dive — цепочки поставок",
              url="https://www.supplychaindive.com/feeds/news/", category="logistics"),
    NewsSource(key="intl.wto", name="ВТО — пошлины и торговые споры",
              url="https://www.wto.org/library/rss/latest_news_e.xml", category="trade"),
]

__all__ = ["NewsSource", "NewsItem", "parse_feed", "collect_news", "DEFAULT_SOURCES",
           "is_business_relevant"]
