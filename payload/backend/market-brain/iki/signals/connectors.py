# -*- coding: utf-8 -*-
"""Загрузка опережающих рядов из ОТКРЫТЫХ источников. Без ключей и без обхода.

==========================================================================
ПОЧЕМУ ИМЕННО ЭТИ ИСТОЧНИКИ
==========================================================================

Отбор шёл по трём условиям сразу, и каждое отсекало кандидатов:

* **бесплатно и без регистрации** — источник, требующий ключа, у клиента не
  заработает: ключ надо получить, вписать и продлевать, а платформа ставится
  на чужую машину без интернета и без администратора;
* **условия использования разрешают автоматический сбор** — то, что технически
  достижимо, но запрещено правилами, здесь не появится ни под каким видом;
* **машиночитаемо и с датами** — таблица в PDF или страница, которую надо
  разбирать по вёрстке, ломается при первой же смене оформления и делает это
  молча.

Что прошло: Викимедиа (интерес по темам), Hacker News через Algolia
(профессиональное обсуждение), Eurostat (промышленность, цены, перевозки),
ЕЦБ (курсы и ставки), Open-Meteo (погода как драйвер сырья и логистики).

Что не прошло и почему — объявлено в :mod:`iki.signals.sources`.

==========================================================================
СЕТЬ — ПО ТРЕБОВАНИЮ, НЕ ВТИХУЮ
==========================================================================

Ни один загрузчик не ходит наружу сам. Транспорт передаётся аргументом
``fetch_fn``; в тестах он подставной, и ни один тест не делает сетевого
запроса. Это не удобство для тестов, а свойство продукта: платформа обязана
работать на машине без интернета и говорить об этом прямо, а не висеть.

==========================================================================
ДВЕ МЕТКИ ВРЕМЕНИ У КАЖДОЙ ТОЧКИ
==========================================================================

``occurred_at`` — к какому периоду относится значение, ``known_at`` — когда
оно стало доступно. Второе считается ЧЕСТНО, с запасом в сторону «узнали
позже»: ошибиться здесь можно только в одну безопасную сторону. Сдвинь метку
в другую — и модель получит число, которого в тот день не существовало, а
метрики обучения станут блестящими и бессмысленными.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Sequence

from .timeline import Observation, Series

Fetch = Callable[[str], str]

#: запас на публикацию: сколько прибавить к концу периода, чтобы получить
#: момент, когда значение реально стало доступно. Всегда в бо́льшую сторону.
LAG_DAY = 86400.0


def _day_ts(day: str) -> float:
    """``2026-08-07`` или ``20260807`` → отметка времени начала суток UTC."""
    import datetime as _dt

    s = day.strip().replace("-", "")
    return _dt.datetime(int(s[0:4]), int(s[4:6]), int(s[6:8])).timestamp()


def _period_ts(period: str) -> float:
    """Период Eurostat/ЕЦБ (``2026``, ``2026-08``, ``2026-Q3``) → его КОНЕЦ.

    Именно конец, а не начало: значение за август относится ко всему августу и
    раньше 31-го числа полным не бывает. Взять начало периода значит подарить
    ряду месяц несуществующего опережения.
    """
    import datetime as _dt

    p = period.strip().upper()
    if "Q" in p:
        y, q = p.split("Q")[0].strip("-"), int(p.split("Q")[1])
        end_month = q * 3
        y = int(y)
    elif "-" in p:
        y, m = p.split("-")[:2]
        y, end_month = int(y), int(m)
    elif len(p) == 4:
        y, end_month = int(p), 12
    else:
        raise ValueError(f"непонятный период: {period}")
    if end_month == 12:
        nxt = _dt.datetime(y + 1, 1, 1)
    else:
        nxt = _dt.datetime(y, end_month + 1, 1)
    return nxt.timestamp() - 1.0


# ══════════════════════════════════════════ цифровые прокси

WIKI_API = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
            "{lang}.wikipedia/all-access/user/{article}/daily/{start}/{end}")


def wikipedia_interest(article: str, start: str, end: str, *,
                       lang: str = "ru", fetch_fn: Optional[Fetch] = None
                       ) -> Series:
    """Интерес к теме по обращениям к статье Викимедиа. Ежедневно.

    Законная замена поисковому интересу. Официальный открытый API Викимедиа,
    без ключа и без регистрации, данные под CC0 — то есть их можно и собирать,
    и поставлять клиенту. Запаздывание около суток.

    Что это меряет на самом деле: не спрос, а ВНИМАНИЕ. Всплеск обращений к
    статье о материале означает, что о нём заговорили, — а заговорить могут и
    из-за аварии, и из-за запрета, и из-за рекламы. Поэтому ряд идёт в
    измерение опережения наравне с прочими, а не объявляется предвестником.

    Args:
        article: название статьи как в адресе (пробелы — подчёркиваниями).
        start: начало периода, ``ГГГГММДД``.
        end: конец периода, ``ГГГГММДД``.
        lang: языковой раздел.
        fetch_fn: транспорт. ``None`` — сети не будет, вернётся пустой ряд.

    Returns:
        Ряд обращений по суткам. Пустой — значит источник не отвечал; это
        видно, а не подменяется нулями.
    """
    metric = f"внимание:{article}"
    s = Series(metric=metric, unit="обращений")
    if fetch_fn is None:
        return s
    url = WIKI_API.format(lang=lang, article=article, start=start, end=end)
    try:
        raw = json.loads(fetch_fn(url))
    except Exception:                                   # noqa: BLE001
        return s
    for item in (raw.get("items") or []):
        ts = str(item.get("timestamp") or "")[:8]
        views = item.get("views")
        if len(ts) != 8 or views is None:
            continue
        occurred = _day_ts(ts)
        s.add(Observation(metric=metric, occurred_at=occurred,
                          known_at=occurred + 2 * LAG_DAY, value=float(views),
                          unit="обращений",
                          source_ref=f"wikimedia:{lang}:{article}"))
    return s


HN_API = ("https://hn.algolia.com/api/v1/search_by_date?query={q}"
          "&tags=story&numericFilters=created_at_i>{since},created_at_i<{until}"
          "&hitsPerPage=1000")


def community_activity(query: str, since: float, until: float, *,
                       fetch_fn: Optional[Fetch] = None) -> Series:
    """Динамика обсуждения темы в профессиональном сообществе. По суткам.

    Открытый API поиска по Hacker News (Algolia), без ключа. Считается не
    тональность, а ЧАСТОТА: сколько публикаций по теме появилось за сутки.
    Тональность здесь считать нечем — для неё нужен разбор смысла, а он либо
    внешний сервис (запрещён), либо языковая модель (её слово в числовой ряд
    не попадает).

    Всплеск обсуждения профессионалами обычно опережает и статистику, и
    новости широкого круга — но это гипотеза, и она проверяется измерением,
    а не принимается на веру.
    """
    metric = f"обсуждение:{query}"
    s = Series(metric=metric, unit="публикаций")
    if fetch_fn is None:
        return s
    url = HN_API.format(q=query, since=int(since), until=int(until))
    try:
        raw = json.loads(fetch_fn(url))
    except Exception:                                   # noqa: BLE001
        return s
    import datetime as _dt

    per_day: Dict[float, int] = {}
    for hit in (raw.get("hits") or []):
        created = hit.get("created_at_i")
        if created is None:
            continue
        d = _dt.datetime.utcfromtimestamp(float(created))
        key = _dt.datetime(d.year, d.month, d.day).timestamp()
        per_day[key] = per_day.get(key, 0) + 1
    for day, n in sorted(per_day.items()):
        # известно сразу: публикация видна в тот же день, когда появилась
        s.add(Observation(metric=metric, occurred_at=day,
                          known_at=day + LAG_DAY, value=float(n),
                          unit="публикаций", source_ref=f"hn:{query}"))
    return s


# ══════════════════════════════════════════ сырьё и перевозки

EUROSTAT_API = ("https://ec.europa.eu/eurostat/api/dissemination/statistics/"
                "1.0/data/{dataset}?format=JSON&lang=en{filters}")

#: наборы Eurostat, годные как ранние ряды. Ключ — наш, значение — их код,
#: подпись, единица и обычное запаздывание публикации в днях.
EUROSTAT_SETS: Dict[str, tuple] = {
    "производство": ("sts_inpr_m", "промышленное производство", "индекс", 45),
    "цены_производителей": ("sts_inppd_m", "цены производителей", "индекс", 40),
    "грузоперевозки": ("road_go_ta_tott", "автомобильные грузоперевозки",
                       "тонно-км", 120),
    "морские_грузы": ("mar_go_qm", "перевалка в морских портах", "тонн", 120),
}


def eurostat_series(dataset_key: str, *, geo: str = "EU27_2020",
                    fetch_fn: Optional[Fetch] = None,
                    extra: str = "") -> Series:
    """Ряд Eurostat: промышленность, цены производителей, перевозки, порты.

    Открытый REST без ключа и без регистрации, официальная статистика
    Евросоюза. Быстрее Всемирного банка на порядок — месяц против года, — и
    потому годится и как ранний ряд, и как опорный, с которым сравнивают.

    Разбор идёт по описанию измерений из самого ответа (``dimension`` →
    ``time`` → ``index``), а не по позиции в массиве: позиции меняются при
    смене состава выборки, и разбор по ним ломается молча, выдавая сдвинутые
    на год значения.
    """
    if dataset_key not in EUROSTAT_SETS:
        raise KeyError(f"неизвестный набор Eurostat: {dataset_key}")
    code, label, unit, lag_days = EUROSTAT_SETS[dataset_key]
    metric = f"eurostat:{dataset_key}"
    s = Series(metric=metric, unit=unit)
    if fetch_fn is None:
        return s
    url = EUROSTAT_API.format(dataset=code,
                              filters=f"&geo={geo}{extra}")
    try:
        raw = json.loads(fetch_fn(url))
    except Exception:                                   # noqa: BLE001
        return s

    values = raw.get("value") or {}
    dim = ((raw.get("dimension") or {}).get("time") or {})
    index = ((dim.get("category") or {}).get("index") or {})
    if not values or not index:
        return s
    # позиция → период
    by_pos = {int(pos): period for period, pos in index.items()}
    for pos_str, val in values.items():
        try:
            pos = int(pos_str)
        except (TypeError, ValueError):
            continue
        period = by_pos.get(pos)
        if period is None or val is None:
            continue
        try:
            occurred = _period_ts(period)
        except ValueError:
            continue
        s.add(Observation(metric=metric, occurred_at=occurred,
                          known_at=occurred + lag_days * LAG_DAY,
                          value=float(val), unit=unit,
                          source_ref=f"eurostat:{code}:{geo}:{period}"))
    return s


ECB_API = ("https://data-api.ecb.europa.eu/service/data/{flow}/{key}"
           "?format=csvdata&detail=dataonly")

#: ряды ЕЦБ без ключа. Курс и ставка — драйверы стоимости сырья и фрахта.
ECB_SERIES: Dict[str, tuple] = {
    "курс_usd": ("EXR", "D.USD.EUR.SP00.A", "USD за EUR", 1),
    "ставка": ("FM", "D.U2.EUR.4F.KR.MRR_FR.LEV", "%", 1),
}


def ecb_series(key: str, *, fetch_fn: Optional[Fetch] = None) -> Series:
    """Ежедневный ряд ЕЦБ: курс или ставка. Открыто, без ключа.

    Ответ приходит таблицей с заголовком; разбор идёт по ИМЕНАМ колонок, а не
    по их порядку — порядок у статистических выгрузок меняется между версиями
    сервиса, и разбор по позиции однажды подставит дату вместо значения.
    """
    if key not in ECB_SERIES:
        raise KeyError(f"неизвестный ряд ЕЦБ: {key}")
    flow, series_key, unit, lag_days = ECB_SERIES[key]
    metric = f"ecb:{key}"
    s = Series(metric=metric, unit=unit)
    if fetch_fn is None:
        return s
    try:
        text = fetch_fn(ECB_API.format(flow=flow, key=series_key))
    except Exception:                                   # noqa: BLE001
        return s
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return s
    head = [h.strip().strip('"') for h in lines[0].split(",")]
    try:
        i_period = head.index("TIME_PERIOD")
        i_value = head.index("OBS_VALUE")
    except ValueError:
        return s
    for ln in lines[1:]:
        cells = [c.strip().strip('"') for c in ln.split(",")]
        if len(cells) <= max(i_period, i_value):
            continue
        try:
            occurred = _day_ts(cells[i_period])
            value = float(cells[i_value])
        except (ValueError, IndexError):
            continue
        s.add(Observation(metric=metric, occurred_at=occurred,
                          known_at=occurred + lag_days * LAG_DAY, value=value,
                          unit=unit, source_ref=f"ecb:{flow}:{series_key}"))
    return s


METEO_API = ("https://archive-api.open-meteo.com/v1/archive?latitude={lat}"
             "&longitude={lon}&start_date={start}&end_date={end}"
             "&daily=temperature_2m_mean&timezone=UTC")


def weather_driver(lat: float, lon: float, start: str, end: str, *,
                   name: str = "погода", fetch_fn: Optional[Fetch] = None
                   ) -> Series:
    """Погода в узловой точке — драйвер сырья и логистики. Открыто, без ключа.

    Не «прогноз по приметам». Температура в районе добычи, порта или
    сельхозрегиона двигает и потребление энергоносителей, и сроки перевозки, и
    урожай — раньше, чем это отразится в любой статистике. Опережает ли она
    ИМЕННО ВАШ показатель — вопрос измерения, а не веры.
    """
    metric = f"погода:{name}"
    s = Series(metric=metric, unit="°C")
    if fetch_fn is None:
        return s
    url = METEO_API.format(lat=lat, lon=lon, start=start, end=end)
    try:
        raw = json.loads(fetch_fn(url))
    except Exception:                                   # noqa: BLE001
        return s
    daily = raw.get("daily") or {}
    days = daily.get("time") or []
    temps = daily.get("temperature_2m_mean") or []
    for day, t in zip(days, temps):
        if t is None:
            continue
        try:
            occurred = _day_ts(str(day))
        except (ValueError, IndexError):
            continue
        s.add(Observation(metric=metric, occurred_at=occurred,
                          known_at=occurred + 2 * LAG_DAY, value=float(t),
                          unit="°C", source_ref=f"open-meteo:{lat},{lon}"))
    return s


__all__ = ["wikipedia_interest", "community_activity", "eurostat_series",
           "ecb_series", "weather_driver", "EUROSTAT_SETS", "ECB_SERIES"]
