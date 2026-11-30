# -*- coding: utf-8 -*-
"""Авто-оценка затрат: диапазоны выводятся из данных клиента, а не задаются.

==========================================================================
ЧТО ИМЕННО «АВТО»
==========================================================================

Каждая статья затрат ищется в колонках выгрузки по закрытому словарю. Нашлась
— диапазон считается по фактическим значениям. Не нашлась — берётся широкое
допущение, и это ЗАПИСЫВАЕТСЯ по каждой статье отдельно.

Разница между «посчитано по вашим цифрам» и «взято допущением» обязана быть
видна в отчёте построчно. Иначе владелец, увидев одну цифру прибыли, не
отличит расчёт от догадки — а в такой задаче это и есть главный вопрос.

==========================================================================
ПОЧЕМУ СРЕДИННЫЕ 80%, А НЕ МИНИМУМ И МАКСИМУМ
==========================================================================

Один выброс растягивает диапазон так, что тот перестаёт что-либо ограничивать:
после него «цена от 10 до 100000» формально верно и бесполезно. Среднее плюс-
минус отклонение тоже не годится — у затрат распределение перекошено вправо, и
симметричная оценка систематически уводит вниз.

Срединные 80% отбрасывают хвосты с обеих сторон и оставляют то, что
действительно встречается.

==========================================================================
ГЛАВНАЯ СЛАБОСТЬ, КОТОРУЮ НЕЛЬЗЯ ПРЯТАТЬ
==========================================================================

Объём рынка вывести из данных одной организации нельзя: она видит только свои
продажи. Он оценивается через долю рынка, и ошибка в доле входит в объём
ЛИНЕЙНО — занизили долю вдвое, завысили рынок вдвое.

Поэтому доля не прячется внутри расчёта, а возвращается вместе с числом и
печатается в отчёте.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .launch import DEFAULT_ASSUMPTIONS, PATHS, NicheEconomics, simulate

#: словари, по которым статья затрат опознаётся в колонках клиента. Закрытые:
#: свободные ярлыки расползаются, и через месяц «доставка» и «логистика»
#: окажутся двумя разными статьями.
COST_WORDS: Dict[str, Tuple[str, ...]] = {
    "price": ("цена", "price", "тариф", "продажн"),
    "production": ("себестоим", "производств", "закупочн", "закупк", "cogs",
                   "материал"),
    "logistics": ("логистик", "достав", "перевоз", "фрахт", "транспорт",
                  "shipping", "freight"),
    "marketing": ("маркетинг", "реклам", "привлечен", "продвижен", "cac",
                  "acquisition"),
    "fixed": ("аренд", "постоянн", "оклад", "фот", "зарплат", "накладн",
              "overhead", "rent"),
}


def _numeric(rows: Sequence[Dict[str, Any]], column: str) -> List[float]:
    out: List[float] = []
    for r in rows:
        v = r.get(column)
        if v is None or isinstance(v, bool):
            continue
        try:
            out.append(float(str(v).replace(" ", "").replace(",", ".")))
        except (TypeError, ValueError):
            continue
    return out


def _spread(values: Sequence[float]) -> Optional[Tuple[float, float]]:
    """Срединные 80% значений. ``None`` — точек мало, диапазон не считаем."""
    good = [v for v in values if v > 0]
    if len(good) < 4:
        return None
    s = sorted(good)

    def q(p: float) -> float:
        pos = p * (len(s) - 1)
        lo = int(pos)
        hi = min(lo + 1, len(s) - 1)
        return s[lo] * (1 - (pos - lo)) + s[hi] * (pos - lo)

    lo, hi = q(0.10), q(0.90)
    return (lo, hi if hi > lo else lo * 1.2)


def estimate_assumptions(rows: Sequence[Dict[str, Any]], *,
                         fallback: Optional[Dict[str, Tuple[float, float]]] = None
                         ) -> Tuple[Dict[str, Tuple[float, float]],
                                    Dict[str, str]]:
    """Вывести диапазоны затрат из данных клиента.

    Args:
        rows: записи организации.
        fallback: чем закрывать ненайденное; по умолчанию
            :data:`iki.whitespace.launch.DEFAULT_ASSUMPTIONS`.

    Returns:
        Пара «диапазоны, происхождение». Второе — по каждой статье:
        ``из данных: <колонка>`` либо ``допущение``.
    """
    base = dict(fallback or DEFAULT_ASSUMPTIONS)
    origin: Dict[str, str] = {k: "допущение" for k in base}
    if not rows:
        return base, origin

    columns: List[str] = []
    for r in rows[:200]:
        for k in r:
            if k not in columns:
                columns.append(k)

    for item, words in COST_WORDS.items():
        if item == "fixed":
            continue
        for col in columns:
            if not any(w in str(col).lower() for w in words):
                continue
            got = _spread(_numeric(rows, col))
            if got is None:
                continue
            base[item] = got
            origin[item] = f"из данных: {col}"
            break

    # Постоянные затраты лежат построчно, а нужны за весь горизонт: их
    # складывают, а не берут диапазоном одной строки. Взять диапазон значило
    # бы посчитать месячную аренду как расход на весь запуск.
    for col in columns:
        if any(w in str(col).lower() for w in COST_WORDS["fixed"]):
            vals = [v for v in _numeric(rows, col) if v > 0]
            if len(vals) >= 4:
                total = sum(vals)
                base["fixed"] = (total * 0.8, total * 1.2)
                origin["fixed"] = f"из данных: {col} (сумма по всем записям)"
            break
    return base, origin


def estimate_market_size(rows: Sequence[Dict[str, Any]], *,
                         share_of_market: float = 0.05) -> Tuple[float, str]:
    """Оценить объём рынка по собственному обороту.

    Организация видит только свои продажи, поэтому рынок считается через долю:
    продали N при доле D — рынок N/D. Ошибка в доле входит линейно, и потому
    доля возвращается вместе с числом, а не прячется внутри.
    """
    if not rows:
        return 0.0, "данных нет: объём рынка оценить не по чему"
    share = max(1e-6, min(1.0, share_of_market))
    units = float(len(rows))
    return (units / share,
            f"оценка: {int(units)} собственных записей при доле рынка "
            f"{share * 100:.0f}%. Ошибка в доле входит в объём линейно — "
            f"занизили долю вдвое, завысили рынок вдвое")


def simulate_auto(niche: str, rows: Sequence[Dict[str, Any]], *,
                  share_of_market: float = 0.05, paths: int = PATHS,
                  seed: int = 1) -> NicheEconomics:
    """Расчёт без единого заданного вручную числа: всё берётся из данных.

    То, что вывести не удалось, закрывается объявленным допущением — и по
    отчёту видно, какая статья к какому случаю относится.
    """
    assumptions, origin = estimate_assumptions(rows)
    market, note = estimate_market_size(rows, share_of_market=share_of_market)
    econ = simulate(niche, market, assumptions=assumptions, paths=paths,
                    seed=seed)
    econ.origin = origin
    econ.market_note = note
    return econ


__all__ = ["COST_WORDS", "estimate_assumptions", "estimate_market_size",
           "simulate_auto"]
