# -*- coding: utf-8 -*-
"""Единая точка входа четырёх контуров сбора: один вектор состояния.

ЗАЧЕМ ОТДЕЛЬНЫЙ УЗЕЛ, А НЕ ЧЕТЫРЕ ВЫЗОВА ПОДРЯД.

Четыре подсистемы дают разнородное: котировки — числа с изменением, сайт ЦБ —
текст, RSS — заголовки, дамп — цитаты. Пока каждый потребитель складывает это
сам, у каждого получается свой способ, и они расходятся. Расхождение двух
описаний одного и того же в этой платформе ловилось четырежды, и каждый раз
дефект был не в том, что описание неполно, а в том, что описаний два.

ГЛАВНОЕ ПРАВИЛО УЗЛА: НЕДОСТУПНЫЙ ИСТОЧНИК НЕ ОСТАНАВЛИВАЕТ НИЧЕГО.

Каждый контур зовётся в своём ``try``, и его отказ становится полем отчёта —
``macro_ok``, ``cbu_ok``, ``rss_ok``, ``dump_ok``, — а не исключением. Ядро
«Атласа» продолжает работать на трёх контурах из четырёх, и в отчёте прямо
написано, какого не хватает и почему.

ЧТО ЗДЕСЬ НЕ ДЕЛАЕТСЯ НАМЕРЕННО. Узел ничего не считает и ничего не решает —
он собирает и приводит к общему виду. Как только сюда переедет хоть одна
формула, у неё появится второй дом: та же величина будет считаться и здесь, и
в своём модуле, и однажды они разойдутся.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

#: Порядок обхода. Первым идёт то, что нужнее и дешевле: котировки отвечают за
#: секунды, обход сайтов ЦБ — за десятки. Порядок важен ровно потому, что
#: обход может быть прерван по времени, и тогда лучше иметь макро, чем ничего.
CONTOURS = ("macro", "cbu", "rss", "dump")


def _safe(name: str, call: Callable[[], Any]) -> Dict[str, Any]:
    """Позвать контур и превратить его отказ в поле отчёта, а не в исключение."""
    начало = time.monotonic()
    try:
        итог = call()
        return {"ok": True, "data": итог,
                "seconds": round(time.monotonic() - начало, 2)}
    except Exception as e:                                   # noqa: BLE001
        return {"ok": False, "data": None,
                "seconds": round(time.monotonic() - начало, 2),
                "why": f"{type(e).__name__}: {e}"}


def _macro(**kw) -> Dict[str, Any]:
    from . import macro_collector

    return macro_collector.collect(**kw)


def _cbu(**kw) -> Dict[str, Any]:
    """Регуляторный контур. Модуль `scraper.py` был здесь ДО этого задания —
    он снимает cbu.uz и regulation.gov.uz с атомарной записью, — поэтому он
    зовётся, а не переписывается: Глава 14 запрещает сносить работающее."""
    from . import scraper

    снято = scraper.снять_всё(**kw)
    return снято


def _rss(**kw) -> Dict[str, Any]:
    from . import news_aggregator

    return news_aggregator.collect(**kw)


def _dump(**kw) -> Dict[str, Any]:
    from . import insider_feed

    return insider_feed.collect(**kw)


def get_unified_vector(*, now: Optional[float] = None,
                       macro_kw: Optional[Dict[str, Any]] = None,
                       cbu_kw: Optional[Dict[str, Any]] = None,
                       rss_kw: Optional[Dict[str, Any]] = None,
                       dump_kw: Optional[Dict[str, Any]] = None,
                       skip: Optional[List[str]] = None) -> Dict[str, Any]:
    """Собрать все четыре контура в один вектор состояния.

    ``skip`` пропускает названные контуры — нужно проверкам и быстрому обходу,
    когда сеть заведомо не нужна. Пропущенный контур помечается ``skipped``, и
    это отличается от ``ok: false``: первое — решение, второе — неудача.
    """
    сейчас = now if now is not None else time.time()
    пропустить = set(skip or ())
    вызовы = {
        "macro": lambda: _macro(**(macro_kw or {})),
        "cbu": lambda: _cbu(**(cbu_kw or {})),
        "rss": lambda: _rss(**(rss_kw or {})),
        "dump": lambda: _dump(**(dump_kw or {})),
    }

    контуры: Dict[str, Dict[str, Any]] = {}
    for имя in CONTOURS:
        if имя in пропустить:
            контуры[имя] = {"ok": False, "skipped": True, "data": None,
                            "why": "пропущен по запросу"}
            continue
        контуры[имя] = _safe(имя, вызовы[имя])

    вектор = _to_series(контуры, сейчас)
    свежесть = _freshness(контуры)
    доступно = sum(1 for и in CONTOURS if свежесть.get(и))
    работавших = sum(1 for к in контуры.values() if not к.get("skipped"))

    # ФЛАГ ЗНАЧИТ «ЕСТЬ СВЕЖИЕ ДАННЫЕ», А НЕ «ВЫЗОВ НЕ УПАЛ».
    #
    # Первая редакция ставила флаг по тому, обошлось ли без исключения. На
    # оборванной сети выходило `rss_ok=True` при нуле ответивших лент: каждый
    # контур честно обработал свой отказ внутри себя, вернул отчёт — и узел
    # объявил это успехом. Потребитель, читающий флаги, принял бы вчерашнее за
    # сегодняшнее.
    #
    # Тот же класс, что ноль вместо прочерка: «обошлось без ошибки» и «есть что
    # показать» — разные вещи, и смешивать их нельзя именно здесь, в точке, где
    # все четыре потока сходятся в одно.
    живьём = свежесть

    return {
        "at": сейчас,
        "macro_ok": живьём["macro"],
        "cbu_ok": живьём["cbu"],
        "rss_ok": живьём["rss"],
        "dump_ok": живьём["dump"],
        "stale": {и: (контуры[и]["ok"] and not живьём[и]) for и in CONTOURS},
        "contours": контуры,
        "series": вектор["series"],
        "gaps": вектор["gaps"],
        "events": вектор["events"],
        "available": доступно,
        "attempted": работавших,
        "words": _words(контуры, вектор, доступно, работавших, живьём),
    }


def _freshness(контуры: Dict[str, Dict[str, Any]]) -> Dict[str, bool]:
    """Дал ли каждый контур СВЕЖИЕ данные, а не просто отработал без падения.

    Про кэш и буфер сказано отдельно, полем ``stale``: значение из кэша лучше
    пустоты, но выдавать его за сегодняшнее нельзя.
    """
    итог: Dict[str, bool] = {}

    м = (контуры.get("macro") or {}).get("data") or {}
    итог["macro"] = bool(контуры.get("macro", {}).get("ok")
                         and (м.get("ok") or 0) > 0)

    ц = (контуры.get("cbu") or {}).get("data") or {}
    живых_страниц = (ц.get("прочитано") or 0) - (ц.get("из_буфера") or 0)
    итог["cbu"] = bool(контуры.get("cbu", {}).get("ok") and живых_страниц > 0)

    н = (контуры.get("rss") or {}).get("data") or {}
    итог["rss"] = bool(контуры.get("rss", {}).get("ok")
                       and (н.get("feeds_ok") or []))

    д = (контуры.get("dump") or {}).get("data") or {}
    итог["dump"] = bool(контуры.get("dump", {}).get("ok") and д.get("ok"))
    return итог


def _to_series(контуры: Dict[str, Dict[str, Any]],
               сейчас: float) -> Dict[str, Any]:
    """Привести разнородное к единому виду: числовые ряды и события.

    Числа и события разделены намеренно. Курс — это ряд, у него есть значение
    и изменение. Заголовок и цитата из чата — события: у них есть время и
    текст, но нет величины. Сложить их в один список значило бы потребовать от
    потребителя догадываться, что с чем можно сравнивать.
    """
    ряды: Dict[str, Dict[str, Any]] = {}
    пропуски: List[Dict[str, str]] = []
    события: List[Dict[str, Any]] = []

    м = (контуры.get("macro") or {}).get("data") or {}
    for тикер, з in (м.get("indicators") or {}).items():
        if з.get("value") is None:
            пропуски.append({"name": з.get("name", тикер),
                             "why": з.get("why", "значения нет")})
            continue
        ряды[тикер] = {
            "name": з.get("name"), "value": з.get("value"),
            "change_pct": з.get("change_pct"),
            "source": з.get("source"), "age_hours": з.get("age_hours"),
            "purpose": з.get("purpose"),
        }

    н = (контуры.get("rss") or {}).get("data") or {}
    напряжение = н.get("tension") or {}
    if напряжение.get("ok"):
        ряды["news.tension"] = {
            "name": "Напряжение новостной ленты",
            "value": напряжение.get("value"),
            "change_pct": None, "source": "rss",
            "basis": "правило",
            "purpose": ("доля тревожных заголовков среди тех, у кого тон "
                        "определён. Счёт по словарю, не измеренный прогноз"),
        }
    elif н:
        пропуски.append({"name": "Напряжение новостной ленты",
                         "why": напряжение.get("why", "не посчитано")})
    for з in (н.get("headlines") or [])[:40]:
        события.append({"kind": "news", "source": з.get("feed"),
                        "region": з.get("region"), "text": з.get("title"),
                        "topics": з.get("topics"), "tone": з.get("tone"),
                        "link": з.get("link"), "date": з.get("date")})

    # Форма ответа scraper.снять_всё прочитана из самого модуля, а не угадана:
    # список «источники», у каждого поля «имя», «слов», «читается»,
    # «из_буфера», «возраст_часов». Угаданные имена полей уже давали в этой
    # платформе тихо пустые экраны — разбор молчал, потому что искал не то.
    ц = (контуры.get("cbu") or {}).get("data") or {}
    for з in (ц.get("источники") or []):
        if not з.get("читается"):
            пропуски.append({"name": з.get("имя", "источник регулятора"),
                             "why": з.get("почему")
                             or "страница не прочитана и буфера нет"})
            continue
        события.append({
            "kind": "regulator", "source": з.get("имя"),
            "text": (з.get("текст") or "")[:200],
            "words": з.get("слов"),
            "from_cache": bool(з.get("из_буфера")),
            "age_hours": з.get("возраст_часов"),
        })

    д = (контуры.get("dump") or {}).get("data") or {}
    for и in (д.get("incidents") or []):
        события.append({"kind": "insider", "source": и.get("from") or "дамп",
                        "text": и.get("quote"), "actors": и.get("actors"),
                        "types": и.get("types"), "date": и.get("date"),
                        "basis": "наблюдение"})

    return {"series": ряды, "gaps": пропуски, "events": события}


def _words(контуры, вектор, доступно: int, работавших: int,
           живьём: Dict[str, bool]) -> str:
    имена = {"macro": "котировки", "cbu": "сайты регулятора",
             "rss": "новостные ленты", "dump": "локальный дамп"}
    части = [f"Контуров дало свежие данные: {доступно} из {работавших}."]
    легли = [имена[и] for и in CONTOURS
             if not живьём.get(и) and not контуры[и].get("skipped")]
    if легли:
        части.append("Свежего нет у: " + ", ".join(легли) +
                     ". Ядро продолжает работать на остальных — платформа не "
                     "останавливается оттого, что кто-то снаружи молчит.")
    из_кэша = [имена[и] for и in CONTOURS
               if контуры[и].get("ok") and not живьём.get(и)
               and not контуры[и].get("skipped")]
    if из_кэша:
        части.append("Показано последнее известное значение, а не сегодняшнее.")
    части.append(f"В векторе {len(вектор['series'])} числовых рядов и "
                 f"{len(вектор['events'])} событий.")
    if вектор["gaps"]:
        части.append(f"Пропусков: {len(вектор['gaps'])} — они названы поимённо, "
                     f"а не заполнены нулями.")
    return " ".join(части)
