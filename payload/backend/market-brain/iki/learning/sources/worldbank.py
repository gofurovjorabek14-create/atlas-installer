# -*- coding: utf-8 -*-
"""Загрузка настоящих макро-рядов из открытых данных Всемирного банка.

Зачем. Без числовых рядов ускоренное обучение делает прогнозы, которые нечем
проверить: валидатор честно отвечает «значение в архиве неизвестно», и прогон
даёт видимость работы вместо работы. Опорная хроника закрывает события, но ряды
по ВВП, инфляции, промышленности и курсу она закрыть не может — их нельзя
вспомнить, их можно только взять у источника.

Что берётся. Открытый API Всемирного банка: без ключа, без регистрации,
лицензия CC BY 4.0 — то есть данные можно и загружать, и поставлять клиенту
законно, с указанием источника. Он и указывается: ``source_ref`` каждой записи
несёт код показателя и код страны, по которым число перепроверяется у источника
за минуту.

**Две метки времени.** Годовой показатель за год N относится к 31 декабря года N
(``occurred_at``), но публикуется и пересматривается позже — сводные базы
обновляются в течение следующего года. Поэтому ``known_at`` = 1 июля года N+1.
Запас в полгода взят сознательно в сторону «узнали позже»: ошибиться здесь можно
только в одну безопасную сторону. Сдвинь метку в другую — и модель в симуляции
получит цифру, которой в тот день ещё не существовало, а метрики обучения станут
блестящими и бессмысленными.

**Сеть — по требованию, не втихую.** Загрузчик ходит наружу только когда его
позвали, только по адресам Всемирного банка, и результат кладёт в файл рядом с
архивом: повторный запуск не ходит никуда. Платформа по-прежнему работает без
интернета — просто с более бедным архивом, и это видно в сводке охвата.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from ... import config
from ..archive import HistoricalEvent, SEVERITY_REGIONAL, to_ts

#: базовый адрес открытого API. Ключ не требуется.
API = "https://api.worldbank.org/v2"

#: код показателя → (имя ряда в архиве, единица, категория архива).
#: Имена рядов совпадают с теми, по которым прогнозирует симуляция, — иначе
#: загруженные данные лежали бы мёртвым грузом рядом с вопросом, на который
#: они и есть ответ.
INDICATORS: Dict[str, tuple] = {
    "NY.GDP.MKTP.KD.ZG": ("gdp_growth", "%", "macro"),
    "FP.CPI.TOTL.ZG": ("inflation_rate", "%", "macro"),
    "NV.IND.TOTL.KD.ZG": ("industrial_output", "%", "industry"),
    "PA.NUS.FCRF": ("fx_index", "нац.вал. за USD", "currency"),
}

#: код страны Всемирного банка → ключ гео в архиве. Набор не случаен: мир и
#: крупнейшие экономики как источник глобального контекста, плюс рынки, на
#: которых работают клиенты платформы.
ECONOMIES: Dict[str, str] = {
    "WLD": "мир",
    "USA": "сша",
    "CHN": "китай",
    "EUU": "евросоюз",
    "RUS": "россия",
    "UZB": "узбекистан",
    "KAZ": "казахстан",
    "TUR": "турция",
    "DEU": "германия",
    "IND": "индия",
    "JPN": "япония",
    "GBR": "великобритания",
}

#: запас между концом года и датой, с которой значение считается известным
PUBLICATION_LAG = "-07-01"

#: файл-кэш загруженного. Рядом с архивом, тем же построчным JSON.
CACHE_NAME = "worldbank.ndjson"

_SRC_PREFIX = "worldbank"


def _url(indicator: str, country: str, start: int, end: int) -> str:
    return (f"{API}/country/{country}/indicator/{indicator}"
            f"?format=json&date={start}:{end}&per_page=400")


#: сколько ждать один ответ. Коротко намеренно: источник отвечает за секунды,
#: а долгое ожидание неотличимо от зависания — и оно им и становится.
HTTP_TIMEOUT = 8.0

#: сколько подряд неудачных запросов означает «сети нет».
#: Без этого предела мёртвая сеть превращается в произведение
#: «число рядов × таймаут»: полсотни запросов по восемь секунд — это семь минут
#: тишины на первом запуске у клиента, который просто сидит без интернета.
MAX_FAILURES = 3


def http_get_json(url: str, *, timeout: float = HTTP_TIMEOUT) -> Any:
    """Единственное место, где этот модуль выходит в сеть."""
    req = urllib.request.Request(url, headers={"User-Agent": "Iki/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_series(payload: Any, indicator: str, country: str
                 ) -> List[HistoricalEvent]:
    """Ответ API → записи архива. Сеть сюда не заходит — только разбор.

    Отделено намеренно: разбор проверяется тестами без интернета, а всё, что
    зависит от сети, остаётся одной функцией выше.
    """
    if not isinstance(payload, list) or len(payload) < 2:
        return []
    rows = payload[1]
    if not isinstance(rows, list):
        return []
    metric, unit, category = INDICATORS[indicator]
    geo = ECONOMIES.get(country.upper(), country.lower())
    out: List[HistoricalEvent] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = row.get("value")
        year = str(row.get("date") or "").strip()
        if value is None or not year.isdigit():
            continue
        occurred = f"{year}-12-31"
        known = f"{int(year) + 1}{PUBLICATION_LAG}"
        name = (row.get("country") or {}).get("value") or geo
        ev = HistoricalEvent(
            event_id=f"wb_{indicator}_{country.upper()}_{year}",
            occurred_at=to_ts(occurred), known_at=to_ts(known),
            category=category,
            headline=f"{metric} за {year} год: {value} ({name})",
            summary="", geos=[geo], impact={},
            severity=SEVERITY_REGIONAL,
            source_ref=f"{_SRC_PREFIX}:{indicator}:{country.upper()}",
            metric=metric, value=float(value), unit=unit)
        if ev.is_valid:
            out.append(ev)
    return out


def fetch(*, indicators: Optional[Sequence[str]] = None,
          countries: Optional[Sequence[str]] = None,
          start: int = 2000, end: int = 2026,
          get_json: Optional[Callable[[str], Any]] = None
          ) -> List[HistoricalEvent]:
    """Забрать ряды. ``get_json`` подменяется в тестах — сети там нет.

    Сбой по одному ряду не роняет загрузку целиком: источник может не иметь
    показателя по стране, и это нормальная ситуация, а не отказ.
    """
    getter = get_json or http_get_json
    inds = list(indicators or INDICATORS)
    cs = list(countries or ECONOMIES)
    out: List[HistoricalEvent] = []
    failures = 0
    for indicator in inds:
        if indicator not in INDICATORS:
            continue
        for country in cs:
            if failures >= MAX_FAILURES:
                # сеть недоступна — прекращаем, а не долбимся полсотни раз.
                # Уже забранное остаётся: частичный архив лучше пустого.
                return out
            try:
                payload = getter(_url(indicator, country, start, end))
            except Exception:
                failures += 1
                continue
            failures = 0
            out.extend(parse_series(payload, indicator, country))
    return out


# --------------------------------------------------------------------- кэш
def cache_path(root: Optional[Path] = None) -> Path:
    return (Path(root) if root else config.history_dir()) / CACHE_NAME


def save_cache(events: Iterable[HistoricalEvent],
               root: Optional[Path] = None) -> int:
    path = cache_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            n += 1
    return n


def load_cache(root: Optional[Path] = None) -> List[HistoricalEvent]:
    path = cache_path(root)
    if not path.exists():
        return []
    out: List[HistoricalEvent] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = HistoricalEvent.from_dict(json.loads(line))
        except (json.JSONDecodeError, TypeError, KeyError):
            continue
        if ev.is_valid:
            out.append(ev)
    return out


def install(archive: Any, *, allow_network: bool = True,
            get_json: Optional[Callable[[str], Any]] = None,
            root: Optional[Path] = None) -> Dict[str, Any]:
    """Влить настоящие ряды в архив: сперва кэш, при пустом кэше — источник.

    Возвращает честную сводку. Пустой результат при выключенной сети — не
    ошибка: платформа обязана работать offline, просто архив будет беднее, и
    в сводке охвата это видно.
    """
    events = load_cache(root)
    source = "кэш"
    if not events and allow_network:
        events = fetch(get_json=get_json)
        source = "Всемирный банк"
        if events:
            save_cache(events, root)
    added = archive.add_many(events)
    series = sorted({(e.metric, (e.geos or [""])[0]) for e in events})
    return {
        "source": source if events else "нет данных",
        "fetched": len(events),
        "added": added,
        "series": len(series),
        "note": ("ряды загружены из открытых данных Всемирного банка "
                 "(CC BY 4.0); провенанс каждой записи — в source_ref"
                 if events else
                 "настоящие ряды не загружены: нет кэша и нет сети — "
                 "обучение пойдёт на одной опорной хронике"),
    }


def main() -> None:                                  # pragma: no cover
    """Ручная предзагрузка: ``python -m iki.learning.sources.worldbank``."""
    from ..archive import HistoricalArchive
    arc = HistoricalArchive()
    res = install(arc)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    print(json.dumps(arc.coverage(), ensure_ascii=False, indent=2))


if __name__ == "__main__":                           # pragma: no cover
    main()


__all__ = ["INDICATORS", "ECONOMIES", "API", "fetch", "parse_series",
           "install", "load_cache", "save_cache", "cache_path",
           "http_get_json", "CACHE_NAME"]
