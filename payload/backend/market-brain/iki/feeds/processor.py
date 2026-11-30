# -*- coding: utf-8 -*-
"""Очистка, нормализация, сущности и события — из сырой страницы в один сигнал.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Пришедшую страницу надо очистить от меню, рекламы и
обвязки, оставить текст статьи и помеченные временем комментарии; свести русский,
английский и узбекский к общему виду; вытащить имена (политики, компании, регионы,
инфраструктура) и пометить тип события (экономика, закон, настроение, инцидент).

ЧЕСТНЫЕ ГРАНИЦЫ. Сущности и события размечаются СЛОВАРЁМ и правилами, а не обученной
моделью: это ловит известные имена и явные слова-маркеры, но пропускает новые имена и
иносказания. Тональность — по словарю полярных слов, тоже лексическая. Всё это помечено
в выходе и годится как ПРИЗНАК для корреляции, а не как истина. Имена частных лиц не
собираются: справочник — страны, крупные организации, регионы, инфраструктура.

Только стандартная библиотека.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .memory import fold

_DROP_TAGS = {"script", "style", "nav", "aside", "footer", "header", "form", "noscript", "svg",
              "button", "iframe", "figure"}
_BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "article", "section", "blockquote"}
_VOID = {"br", "img", "meta", "link", "input", "hr", "source", "col", "area", "base", "embed", "wbr", "track"}
_NOISE_CLASS = re.compile(r"(^|[-_ ])(nav|menu|ad|ads|advert|banner|promo|sidebar|footer|header|cookie|"
                          r"share|social|related|comment-form|subscribe|newsletter|breadcrumb|widget)",
                          re.I)
_TIME = re.compile(r"\b(\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?|\d\d\.\d\d\.\d{4}(?: \d\d:\d\d)?)\b")


class _Extractor(HTMLParser):
    """Достаёт из HTML блоки текста, помечая возможные комментарии. Держит СТЕК открытых
    элементов, поэтому внутренние теги (вложенный <a> в <nav>) не сбивают область пропуска."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: List[Tuple[str, bool]] = []
        self._buf: List[str] = []
        self._stack: List[Tuple[str, bool, bool]] = []    # (тег, пропускать, комментарий)

    @staticmethod
    def _is_comment(attrs: Dict[str, str]) -> bool:
        blob = (attrs.get("class", "") + " " + attrs.get("id", ""))
        return bool(re.search(r"comment|коммент|izoh|отзыв|reply", blob, re.I))

    def _skipping(self) -> bool:
        return any(s for _, s, _ in self._stack)

    def _in_comment(self) -> bool:
        return any(c for _, _, c in self._stack)

    def handle_starttag(self, tag: str, attrs_list: List[Tuple[str, Optional[str]]]) -> None:
        if tag in _VOID:
            if tag == "br" and not self._skipping():
                self._flush()
            return
        attrs = {k: v or "" for k, v in attrs_list}
        is_skip = tag in _DROP_TAGS or bool(_NOISE_CLASS.search(attrs.get("class", "") + " " + attrs.get("id", "")))
        if tag in _BLOCK and not self._skipping():
            self._flush()
        self._stack.append((tag, is_skip, self._is_comment(attrs)))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        idx = next((i for i in range(len(self._stack) - 1, -1, -1) if self._stack[i][0] == tag), None)
        if idx is None:
            return
        was_block = tag in _BLOCK
        del self._stack[idx:]
        if was_block and not self._skipping():
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skipping() and data.strip():
            self._buf.append(data)

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if text:
            self.blocks.append((text, self._in_comment()))
        self._buf = []

    def close(self) -> None:
        self._flush()
        super().close()


@dataclass
class Clean:
    title: str
    text: str                          # чистый текст статьи
    comments: List[Dict[str, Any]]     # [{text, time}]
    dropped_blocks: int


def sanitize_html(raw: str) -> Clean:
    """HTML → заголовок, чистый текст статьи, комментарии с метками времени. Обвязка отброшена."""
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    if m:
        title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.I | re.S)
    if h1:
        title = html.unescape(re.sub(r"<[^>]+>|\s+", " ", h1.group(1))).strip() or title
    p = _Extractor()
    try:
        p.feed(raw)
        p.close()
    except Exception:                                     # noqa: BLE001 — битый HTML не должен ронять приём
        pass
    article, comments, dropped = [], [], 0
    for text, is_comment in p.blocks:
        if len(text) < 2:
            continue
        if is_comment:
            t = _TIME.search(text)
            comments.append({"text": _TIME.sub("", text).strip(" —·|"), "time": t.group(1) if t else None})
        elif len(text.split()) >= 4 or text.endswith((".", "!", "?", "…", ":")):
            article.append(text)
        else:
            dropped += 1                                  # короткие обрывки — вероятно обвязка
    return Clean(title, "\n".join(article), comments, dropped)


# ── язык ─────────────────────────────────────────────────────────────────────

_UZ_HINT = re.compile(r"\b(va|uchun|bo['ʻ]?lgan|haqida|hamda|bilan|yoki|emas|ushbu|bugun)\b", re.I)
_RU_STOP = set("и в не на с что по для как это а но из к у же от о та все при".split())


def detect_lang(text: str) -> str:
    """Язык по письму и частым словам: ru | uz | en (грубо, без словарей-моделей)."""
    cyr = len(re.findall(r"[а-яё]", text, re.I))
    lat = len(re.findall(r"[a-zöğşç]", text, re.I))
    if cyr > lat:
        return "ru"
    low = text.lower()
    if _UZ_HINT.search(low) or re.search(r"[öğşç]|o['ʻ]|g['ʻ]", low):
        return "uz"
    return "en"


def normalize(text: str) -> str:
    """Свести к общему виду (см. :func:`iki.feeds.memory.fold`) — для поиска и сравнения."""
    return re.sub(r"\s+", " ", fold(text)).strip()


# ── сущности ───────────────────────────────────────────────────────────────

# Имена стран в справочнике Атласа — русские; текст же бывает на английском и узбекском и в
# косвенных падежах («Узбекистана»). Поэтому к русским именам добавлены псевдонимы на трёх
# языках, а совпадение ищется ПО ОСНОВЕ (stem), чтобы падежи и суффиксы не мешали.
ALIASES: Dict[str, str] = {
    "uzbekistan": "UZB", "ozbekiston": "UZB", "russia": "RUS", "rossiya": "RUS",
    "kazakhstan": "KAZ", "qozogiston": "KAZ", "kyrgyzstan": "KGZ", "qirgiziston": "KGZ",
    "tajikistan": "TJK", "tojikiston": "TJK", "turkmenistan": "TKM", "turkmaniston": "TKM",
    "afghanistan": "AFG", "afgoniston": "AFG", "china": "CHN", "xitoy": "CHN",
    "turkey": "TUR", "turkiya": "TUR", "iran": "IRN", "eron": "IRN", "pakistan": "PAK",
    "india": "IND", "hindiston": "IND", "ukraine": "UKR", "ukraina": "UKR",
    "usa": "USA", "unitedstates": "USA", "qoshmashtatlar": "USA",
}


def _country_tables() -> Tuple[Dict[str, str], List[Tuple[str, str]], set]:
    """(точные свёрнутые имена → код, список основ (stem, код), множество кодов-аббревиатур)."""
    exact: Dict[str, str] = dict(ALIASES)
    stems: Dict[str, str] = {}
    codes: set = set()
    try:
        from ..геостратегия import имена
        for code, name in {**имена.СТРАНЫ, **имена.РЕГИОНЫ}.items():
            codes.add(code)
            base = fold(name.split(" (")[0])
            if " " in base:
                exact[base] = code                        # многословные имена — точно
            elif len(base) >= 5:
                stems.setdefault(base[: max(5, len(base) - 2)], code)
    except Exception:                                     # noqa: BLE001
        pass
    for name, code in ALIASES.items():
        if len(name) >= 5:
            stems.setdefault(name[: max(5, len(name) - 2)], code)
    ordered = sorted(stems.items(), key=lambda kv: -len(kv[0]))
    return exact, ordered, codes


COUNTRIES, _STEMS, _CODES = _country_tables()


def _match_country(token: str) -> Optional[str]:
    for stem, code in _STEMS:
        if token.startswith(stem):
            return code
    return None

#: Крупные организации, регионы, инфраструктура — расширяемые списки (не частные лица).
GAZETTEER: Dict[str, List[str]] = {
    "организация": ["ООН", "ОДКБ", "ЕАЭС", "ШОС", "НАТО", "МВФ", "Всемирный банк", "ЕС", "ОПЕК",
                    "Центробанк", "Минфин", "Газпром", "Роснефть", "Узбекнефтегаз", "Узавтосаноат"],
    "регион": ["Ташкент", "Самарканд", "Бухара", "Фергана", "Андижан", "Наманган", "Хорезм",
               "Каракалпакстан", "Сурхандарья", "Кашкадарья"],
    "инфраструктура": ["ГЭС", "АЭС", "ТЭС", "водохранилище", "газопровод", "нефтепровод", "ЛЭП",
                       "аэропорт", "железная дорога", "магистраль", "насосная станция", "подстанция"],
}
_GAZ_FOLDED = {cat: [(fold(n), n) for n in names] for cat, names in GAZETTEER.items()}
_CAP = re.compile(r"\b([A-ZА-ЯЁ][\w’'-]+(?:\s+[A-ZА-ЯЁ][\w’'-]+){0,2})")


@dataclass
class Entities:
    countries: List[str] = field(default_factory=list)     # коды
    orgs: List[str] = field(default_factory=list)
    regions: List[str] = field(default_factory=list)
    infrastructure: List[str] = field(default_factory=list)
    other: List[str] = field(default_factory=list)         # прочие имена собственные (эвристика)

    def flat(self) -> List[str]:
        return sorted(set(self.countries + self.orgs + self.regions + self.infrastructure))


def tag_entities(text: str) -> Entities:
    """Имена из текста: страны/регионы/организации/инфраструктура по справочнику (на любом из
    трёх языков через свёртку), плюс прочие заглавные последовательности как кандидаты."""
    clean = re.sub(r"\s+", " ", re.sub(r"[^0-9a-z ]+", " ", fold(text)))
    tokens = clean.split()
    f = " " + clean + " "
    e = Entities()
    found: set = set()
    for key, code in COUNTRIES.items():                   # многословные/точные имена — как целые
        if " " in key and f" {key} " in f:
            found.add(code)
    for tok in tokens:                                    # одиночные имена — по основе (с падежами)
        c = _match_country(tok)
        if c:
            found.add(c)
    for code in re.findall(r"\b[A-Z]{3}\b", text):        # явное упоминание кода (RUS, UZB)
        if code in _CODES:
            found.add(code)
    e.countries = sorted(found)
    for cat, items in _GAZ_FOLDED.items():
        bucket = {"организация": e.orgs, "регион": e.regions, "инфраструктура": e.infrastructure}[cat]
        for folded, name in items:                        # по целым словам: короткое «ЕС» не ловится из «протЕСт»
            if f" {folded} " in f and name not in bucket:
                bucket.append(name)
    known = {fold(x) for names in GAZETTEER.values() for x in names}
    for m in _CAP.findall(text):
        toks = fold(m).split()
        if len(m) > 3 and not m.isupper() and not any(
                t in known or _match_country(t) or fold(m) in COUNTRIES for t in toks):
            e.other.append(m)
    e.other = sorted(set(e.other))[:20]
    return e


# ── события ──────────────────────────────────────────────────────────────────

EVENT_LEXICON: Dict[str, List[str]] = {
    "экономика": ["инфляц", "курс", "ставк", "ввп", "бюджет", "экспорт", "импорт", "дефолт", "цен", "обвал цен",
                  "тариф", "нефт", "газ", "инвестиц", "inflation", "gdp", "export", "narx", "soliq", "иқтисод"],
    "закон": ["закон", "указ", "постановлен", "законопроект", "парламент", "кодекс", "регулир", "норматив",
              "law", "decree", "qonun", "farmon", "парлам"],
    "настроение": ["протест", "митинг", "забастовк", "возмущен", "недовольств", "паник", "слух", "петиц",
                   "protest", "rally", "norozilik", "ish tashlash"],
    "инцидент": ["взрыв", "пожар", "авари", "наводнен", "землетрясен", "отключен", "обрушен", "атак",
                 "теракт", "blast", "flood", "portlash", "yong'in", "halokat", "toshqin"],
}
_POS = set("рост выгод улучш подъ стабил успех поддержк соглашен развит growth gain profit "
           "o'sim foyda yaxshi".split())
_NEG = set("паден спад кризис дефицит убыт обвал санкц угроз конфликт war crisis loss sanction "
           "inqiroz zarar tahdid urush".split())


_EVENT_FOLDED = {cat: [fold(k) for k in keys] for cat, keys in EVENT_LEXICON.items()}
_POS_FOLDED = {fold(w) for w in _POS}
_NEG_FOLDED = {fold(w) for w in _NEG}


def tag_events(text: str) -> List[str]:
    f = fold(text)      # и текст, и слова-маркеры свёрнуты к одному виду — иначе кириллица
    return sorted(cat for cat, keys in _EVENT_FOLDED.items() if any(k in f for k in keys))


def sentiment(text: str) -> float:
    """Лексическая тональность [-1; 1] по корням полярных слов. Грубая, лексическая."""
    f = fold(text)
    pos = sum(f.count(w) for w in _POS_FOLDED)
    neg = sum(f.count(w) for w in _NEG_FOLDED)
    return 0.0 if pos + neg == 0 else round((pos - neg) / (pos + neg), 3)


# ── экономические показатели (ТЗ 12.11.2026, «Entity & Metric Extraction») ───────────────

_NUM = r"(?<![\w.,])(?P<int>\d{1,3}(?:[   ]\d{3})+|\d+)(?:(?P<sep>[.,])(?P<frac>\d+))?"
_SCALE = (r"(трлн|триллион\w*|млрд|миллиард\w*|млн|миллион\w*|тыс\.?|тысяч\w*|trillion|trln|billion|bn|"
          r"mlrd|million|mln|thousand|ming)")
_UNIT = (r"(%|процент\w*|percent|foiz|USD|долл\w*|dollar\w*|\$|€|EUR|евро|euro|UZS|сум\w*|so[ʻ'’`]?m\b|"
         r"RUB|руб\w*|₽|KZT|тенге|баррел\w*|barrel\w*|bbl|тонн\w*|tonn?e?s?\b)")
_METRIC_RE = re.compile(r"(?P<pre>\$|€|₽)?\s?" + _NUM + r"\s?(?P<scale>" + _SCALE + r")?\.?\s?(?P<unit>" + _UNIT + r")?",
                        re.I)
_SCALE_MUL = [("трлн", 1e12), ("триллион", 1e12), ("trillion", 1e12), ("trln", 1e12),
              ("млрд", 1e9), ("миллиард", 1e9), ("billion", 1e9), ("bn", 1e9), ("mlrd", 1e9),
              ("млн", 1e6), ("миллион", 1e6), ("million", 1e6), ("mln", 1e6),
              ("тыс", 1e3), ("тысяч", 1e3), ("thousand", 1e3), ("ming", 1e3)]
_UNIT_CANON = [("%", "%"), ("процент", "%"), ("percent", "%"), ("foiz", "%"),
               ("usd", "USD"), ("долл", "USD"), ("dollar", "USD"), ("$", "USD"),
               ("€", "EUR"), ("eur", "EUR"), ("евро", "EUR"), ("euro", "EUR"),
               ("uzs", "UZS"), ("сум", "UZS"), ("so", "UZS"),
               ("rub", "RUB"), ("руб", "RUB"), ("₽", "RUB"), ("kzt", "KZT"), ("тенге", "KZT"),
               ("баррел", "bbl"), ("barrel", "bbl"), ("bbl", "bbl"), ("тонн", "t"), ("ton", "t")]
INDICATORS: Dict[str, List[str]] = {
    "инфляция": ["инфляц", "inflation", "inflyatsiya", "narxlar o'sishi"],
    "ВВП": ["ввп", "gdp", "yalpi ichki mahsulot", "yaim"],
    "ставка": ["ставк", "policy rate", "interest rate", "key rate", "stavka"],
    "курс": ["курс", "exchange rate", "kurs"],
    "экспорт": ["экспорт", "export", "eksport"],
    "импорт": ["импорт", "import"],
    "бюджет": ["бюджет", "budget", "byudjet"],
    "дефицит": ["дефицит", "deficit", "taqchil"],
    "долг": ["госдолг", "внешний долг", "долг", "debt", "qarz"],
    "безработица": ["безработиц", "unemployment", "ishsizlik"],
    "инвестиции": ["инвестиц", "investment", "fdi", "investitsiya"],
    "резервы": ["резерв", "reserves", "zaxira"],
    "переводы": ["денежные переводы", "remittance", "pul o'tkazma"],
    "цена": ["цен", "price", "narx", "стоимост", "тариф", "tariff"],
    "рост": ["рост", "growth", "o'sish", "прирост"],
}
_IND_FOLDED = {name: [fold(k) for k in keys] for name, keys in INDICATORS.items()}
_GENERIC_IND = {"рост", "цена"}


@dataclass
class Metric:
    """Число с единицей и индикатором рядом. ``value`` уже умножено на масштаб (млн, млрд…)."""
    indicator: Optional[str]
    value: float
    unit: Optional[str]
    raw: str


def _to_float(intpart: str, sep: Optional[str], frac: Optional[str]) -> float:
    whole = re.sub(r"[   ]", "", intpart)
    if sep and frac is not None:
        if sep == "," and len(frac) == 3 and " " not in intpart:   # 1,250 → тысячи (англ. запись)
            return float(whole + frac)
        return float(f"{whole}.{frac}")
    return float(whole)


def _canon(token: Optional[str], table: List[Tuple[str, Any]]) -> Any:
    if not token:
        return None
    t = token.lower()
    return next((v for k, v in table if t.startswith(k)), None)


def extract_metrics(text: str, *, window: int = 70, limit: int = 50) -> List[Metric]:
    """Найти показатели вида «инфляция 9,8%», «экспорт $2.4 млрд», «GDP grew 6.5 percent».

    Берутся только числа с единицей или масштабом — голые числа (годы, номера) отбрасываются.
    Индикатор — ближайшее ключевое слово слева в окне ``window`` символов (на ru/en/uz).
    Это словарная эвристика: она не понимает, к чему относится число в сложной фразе."""
    out: List[Metric] = []
    seen: set = set()
    for m in _METRIC_RE.finditer(text or ""):
        unit = _canon(m.group("unit") or m.group("pre"), _UNIT_CANON)
        mul = _canon(m.group("scale"), _SCALE_MUL)
        if unit is None and mul is None:
            continue
        try:
            val = _to_float(m.group("int"), m.group("sep"), m.group("frac")) * (mul or 1.0)
        except ValueError:
            continue
        left = fold(text[max(0, m.start() - window): m.start()])
        best, pos, generic, gpos = None, -1, None, -1
        for name, keys in _IND_FOLDED.items():
            for k in keys:
                p = left.rfind(k)
                if name in _GENERIC_IND:                  # «рост», «цена» — только если нет конкретного
                    if p > gpos:
                        generic, gpos = name, p
                elif p > pos:
                    best, pos = name, p
        key = (best or generic, val, unit)
        if key in seen:                                   # заголовок часто повторён в тексте
            continue
        seen.add(key)
        out.append(Metric(best or generic, val, unit, m.group(0).strip()))
        if len(out) >= limit:
            break
    return out


@dataclass
class Signal:
    """Один переработанный сигнал — то, что уходит в память и корреляцию."""
    source: str
    url: str
    ts: Optional[float]
    published: Optional[str]
    lang: str
    title: str
    text: str
    comments: List[Dict[str, Any]]
    entities: Entities
    events: List[str]
    sentiment: float
    metrics: List[Metric] = field(default_factory=list)

    def to_memory_kwargs(self) -> Dict[str, Any]:
        return {"source": self.source, "url": self.url, "ts": self.ts, "lang": self.lang,
                "entities": self.entities.flat(), "events": self.events, "sentiment": self.sentiment,
                "title": self.title}


def process(raw_html: str, *, source: str = "", url: str = "", published: Optional[str] = None,
            ts: Optional[float] = None, is_html: bool = True) -> Signal:
    """Сырьё → сигнал: очистка (если HTML), язык, сущности, события, тональность."""
    if is_html:
        c = sanitize_html(raw_html)
        title, text, comments = c.title, c.text, c.comments
    else:
        text = re.sub(r"\s+", " ", raw_html or "").strip()
        title, comments = text[:120], []
    body = f"{title}\n{text}"
    lang = detect_lang(body)
    return Signal(source, url, ts, published, lang, title, text, comments, tag_entities(body),
                  tag_events(body), sentiment(body), extract_metrics(body))


__all__ = ["Clean", "sanitize_html", "detect_lang", "normalize", "Entities", "tag_entities",
           "tag_events", "sentiment", "Signal", "process", "COUNTRIES", "GAZETTEER", "EVENT_LEXICON",
           "Metric", "INDICATORS", "extract_metrics"]
