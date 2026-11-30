# -*- coding: utf-8 -*-
"""Самые ранние сигналы — собственные данные клиента. Запаздывание ноль.

==========================================================================
ПОЧЕМУ ЭТО ГЛАВНЫЙ ИСТОЧНИК, А НЕ ЗАПАСНОЙ
==========================================================================

Внешние ряды дают широту: они видят весь рынок. Но у них есть запаздывание —
день у быстрых, месяц у Eurostat, полтора года у Всемирного банка. Данные
самого клиента запаздывания не имеют вовсе: заказ появился в системе в тот
момент, когда его сделали.

Из этого следует неочевидное. Сколько внешних источников ни подключай, самым
ранним сигналом останется собственный поток заказов — просто потому, что он
первый по времени. Внешние нужны, чтобы понять, ваше это движение или общее;
но заметить движение раньше всех можно только у себя.

==========================================================================
ЧТО ИМЕННО СЧИТАЕТСЯ
==========================================================================

**Паттерн B2B-заказов** — не сумма выручки, а СТРУКТУРА потока: сколько
заказов в сутки, каков средний размер, какова доля повторных. Сумма реагирует
на один крупный контракт и молчит о том, что мелких заказов стало вдвое
меньше; структура это показывает.

**Частота запросов на замену комплектующих** — признак износа парка и
приближающихся простоев. Растёт раньше, чем падает выпуск, и намного раньше,
чем это увидит любая статистика.

==========================================================================
ЧЕГО ЗДЕСЬ НЕТ
==========================================================================

Нет догадок о смысле колонок клиента. Разбор идёт по тем же правилам, что и
везде (:mod:`iki.derive`): дата — по форме значений, признак замены — по
закрытому словарю. Колонка, которую распознать не удалось, не заполняется
предположением: ряд просто не строится, и это видно.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .timeline import Observation, Series

#: слова, которыми в учётных выгрузках называют ЗАМЕНУ комплектующих.
#: Закрытый список: свободные ярлыки расползаются, и через месяц «ремонт»,
#: «замена» и «сервис» окажутся тремя разными признаками.
_SPARE_WORDS = (
    "замен", "запчаст", "комплектующ", "деталь", "детал", "ремонт",
    "сервисн", "техобслуж", "то ", "износ", "поломк", "неисправн",
    "spare", "replace", "repair", "maintenance", "part",
)


def _is_spare(text: str) -> bool:
    low = str(text or "").lower()
    return any(w in low for w in _SPARE_WORDS)


def _day_key(ts: float) -> float:
    import datetime as _dt

    d = _dt.datetime.utcfromtimestamp(float(ts))
    return _dt.datetime(d.year, d.month, d.day).timestamp()


def order_flow(records: Sequence[Dict[str, Any]], *,
               time_field: str = "fetched_at",
               source_ref: str = "клиент:леджер приёма") -> Series:
    """Поток заказов по суткам: сколько их было.

    Args:
        records: записи леджера приёма или строки выгрузки клиента.
        time_field: поле с отметкой времени.
        source_ref: откуда данные — попадёт в каждое наблюдение.

    Returns:
        Ряд «заказов в сутки». ``known_at`` совпадает с ``occurred_at``:
        собственные данные известны в момент появления, запаздывания нет.
    """
    metric = "свои:поток заказов"
    s = Series(metric=metric, unit="заказов в сутки")
    per_day: Dict[float, int] = {}
    for r in records:
        ts = r.get(time_field)
        if ts is None:
            continue
        try:
            per_day[_day_key(float(ts))] = per_day.get(_day_key(float(ts)), 0) + 1
        except (TypeError, ValueError):
            continue
    for day, n in sorted(per_day.items()):
        s.add(Observation(metric=metric, occurred_at=day, known_at=day,
                          value=float(n), unit="заказов в сутки",
                          source_ref=source_ref))
    return s


def order_size(records: Sequence[Dict[str, Any]], *,
               time_field: str = "fetched_at",
               amount_field: str = "amount",
               source_ref: str = "клиент:леджер приёма") -> Series:
    """Средний размер заказа по суткам.

    Отдельно от количества намеренно. Выручка может держаться на одном крупном
    контракте, пока мелкий поток сохнет; два ряда показывают это, один — нет.
    """
    metric = "свои:средний заказ"
    s = Series(metric=metric, unit="на заказ")
    sums: Dict[float, float] = {}
    counts: Dict[float, int] = {}
    for r in records:
        ts, amount = r.get(time_field), r.get(amount_field)
        if ts is None or amount is None:
            continue
        try:
            day = _day_key(float(ts))
            val = float(amount)
        except (TypeError, ValueError):
            continue
        sums[day] = sums.get(day, 0.0) + val
        counts[day] = counts.get(day, 0) + 1
    for day in sorted(sums):
        if counts[day] <= 0:
            continue
        s.add(Observation(metric=metric, occurred_at=day, known_at=day,
                          value=sums[day] / counts[day], unit="на заказ",
                          source_ref=source_ref))
    return s


def spare_part_requests(records: Sequence[Dict[str, Any]], *,
                        time_field: str = "fetched_at",
                        text_fields: Sequence[str] = (),
                        source_ref: str = "клиент:леджер приёма") -> Series:
    """Частота запросов на замену комплектующих по суткам.

    Признак ищется в текстовых полях записи по закрытому словарю. Если поля не
    указаны, просматриваются все строковые значения — но только они: числа и
    даты под словарь не попадают, иначе «деталь» нашлась бы в артикуле.

    Returns:
        Ряд «запросов в сутки». Пустой ряд означает, что признак не встретился
        ни разу, — это ответ, а не пробел.
    """
    metric = "свои:замена комплектующих"
    s = Series(metric=metric, unit="запросов в сутки")
    per_day: Dict[float, int] = {}
    for r in records:
        ts = r.get(time_field)
        if ts is None:
            continue
        if text_fields:
            blob = " ".join(str(r.get(f) or "") for f in text_fields)
        else:
            blob = " ".join(str(v) for v in r.values() if isinstance(v, str))
        if not _is_spare(blob):
            continue
        try:
            day = _day_key(float(ts))
        except (TypeError, ValueError):
            continue
        per_day[day] = per_day.get(day, 0) + 1
    for day, n in sorted(per_day.items()):
        s.add(Observation(metric=metric, occurred_at=day, known_at=day,
                          value=float(n), unit="запросов в сутки",
                          source_ref=source_ref))
    return s


def from_ingest_ledger(store: Any = None) -> List[Series]:
    """Все внутренние ряды из леджера приёма интеграций.

    Леджер накапливается сам при каждом проходе синхронизации — отдельной
    выгрузки от клиента не требуется. Нет леджера или он пуст — вернётся
    пустой список, и это видно в отчёте контура.
    """
    try:
        if store is None:
            from ..integrations.store import IntegrationStore
            store = IntegrationStore()
        rows = store.ingest_log()
    except Exception:                                   # noqa: BLE001
        return []
    if not rows:
        return []
    out = [order_flow(rows), spare_part_requests(rows)]
    sized = order_size(rows)
    if sized.points:
        out.append(sized)
    return [s for s in out if s.points]


__all__ = ["order_flow", "order_size", "spare_part_requests",
           "from_ingest_ledger"]
