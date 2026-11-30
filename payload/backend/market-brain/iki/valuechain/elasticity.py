# -*- coding: utf-8 -*-
"""Матрица эластичности: где потребитель уходит и куда именно.

==========================================================================
ТРИ РАЗНЫХ ВОПРОСА, КОТОРЫЕ ЧАСТО СЧИТАЮТ ОДНИМ
==========================================================================

1. **Насколько падает спрос** при росте цены — собственная эластичность.
   Величина непрерывная: подняли на 10%, потеряли столько-то процентов
   покупателей.
2. **Куда уходят** — перекрёстная эластичность. Спрос не исчезает, он
   переливается в товар-заменитель, и знать, в какой именно, важнее, чем знать
   величину падения: заменитель может быть вашим же другим товаром.
3. **Где обрыв** — порог. Спрос падает не гладко: до какой-то цены уходят
   единицы, после неё уходит сразу треть. Гладкая эластичность этот перелом
   не показывает вовсе, а решение принимается именно по нему.

Третий вопрос — единственный, ради которого стоит вся конструкция.
Эластичность −1,2 не говорит, можно ли поднять цену на 15%. Порог говорит.

==========================================================================
ПОЧЕМУ ПОРОГ НЕЛЬЗЯ ВЫВЕСТИ ИЗ ЭЛАСТИЧНОСТИ
==========================================================================

Эластичность — средний наклон. Она одинакова у товара, теряющего по 2%
покупателей на каждый процент цены, и у товара, не теряющего никого до +14% и
теряющего 30% на +15%. Для первого повышение на 15% — потеря 30% спроса
равномерно, для второго — обрыв. Решения противоположные, а число одно.

Поэтому порог ищется отдельно: как точка, после которой падение резко
ускоряется, — и только если наблюдений хватает, чтобы её отличить от изгиба.

==========================================================================
ЧЕГО ЗДЕСЬ НЕТ
==========================================================================

Нет эластичности, посчитанной по двум точкам. Нет порога, найденного там, где
данных на него не хватает: «порог не обнаружен» — законный и частый ответ, и
он честнее, чем точка, поставленная наугад. Нет положительной эластичности,
принятой молча: если спрос растёт от роста цены, это либо престижный товар,
либо ряды описывают не то — и это помечается.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: меньше этого числа наблюдений эластичность не считаем
MIN_POINTS = 10

#: во сколько раз наклон после точки обязан превысить наклон до неё, чтобы
#: точка называлась ПОРОГОМ, а не изгибом кривой
BREAK_RATIO = 2.0

#: сколько наблюдений обязано остаться по КАЖДУЮ сторону от порога
MIN_SIDE = 4


@dataclass
class Elasticity:
    """Чувствительность спроса на один товар."""

    product: str
    value: Optional[float] = None
    n_points: int = 0
    #: относительный рост цены, после которого падение резко ускоряется
    threshold: Optional[float] = None
    #: во сколько раз круче падает за порогом
    break_ratio: Optional[float] = None
    #: ``измерено`` | ``проверить не на чем`` | ``подозрительно``
    verdict: str = "проверить не на чем"
    note: str = ""

    @property
    def usable(self) -> bool:
        return self.verdict == "измерено"

    def to_dict(self) -> Dict[str, Any]:
        return {"товар": self.product,
                "эластичность": (round(self.value, 3)
                                 if self.value is not None else None),
                "наблюдений": self.n_points,
                "порог, рост цены": (round(self.threshold, 3)
                                     if self.threshold is not None else None),
                "за порогом круче в": (round(self.break_ratio, 2)
                                       if self.break_ratio is not None else None),
                "вывод": self.verdict, "примечание": self.note}


@dataclass
class Substitution:
    """Куда уходит спрос: перекрёстная эластичность к заменителю."""

    product: str
    substitute: str
    value: Optional[float] = None
    n_points: int = 0
    verdict: str = "проверить не на чем"
    note: str = ""

    @property
    def is_substitute(self) -> bool:
        """Заменитель ли это на самом деле.

        Заменитель — тот, спрос на который РАСТЁТ, когда наш товар дорожает.
        Если падает вместе с нашим, это не заменитель, а дополняющий товар, и
        путать их нельзя: на них противоположные решения.
        """
        return self.verdict == "измерено" and (self.value or 0.0) > 0

    def to_dict(self) -> Dict[str, Any]:
        return {"товар": self.product, "заменитель": self.substitute,
                "перекрёстная эластичность": (round(self.value, 3)
                                              if self.value is not None else None),
                "наблюдений": self.n_points,
                "заменитель": self.is_substitute,
                "вывод": self.verdict, "примечание": self.note}


def _pairs(price: Sequence[Optional[float]],
           demand: Sequence[Optional[float]]) -> List[Tuple[float, float]]:
    """Пары относительных изменений цены и спроса, без пропусков."""
    out: List[Tuple[float, float]] = []
    for i in range(1, min(len(price), len(demand))):
        p0, p1 = price[i - 1], price[i]
        d0, d1 = demand[i - 1], demand[i]
        if None in (p0, p1, d0, d1) or not p0 or not d0:
            continue
        dp = (p1 - p0) / abs(p0)
        dd = (d1 - d0) / abs(d0)
        if dp == 0:
            continue
        out.append((dp, dd))
    return out


def own_elasticity(price: Sequence[Optional[float]],
                   demand: Sequence[Optional[float]], *,
                   product: str = "товар") -> Elasticity:
    """Собственная эластичность спроса и порог обрыва.

    Args:
        price: ряд цены на общей шкале.
        demand: ряд спроса на той же шкале.
        product: имя товара для отчёта.

    Returns:
        :class:`Elasticity`. Порог может остаться ``None`` при измеренной
        эластичности — это значит, что обрыва в данных не видно, а не что его
        нет.
    """
    e = Elasticity(product=product)
    pts = _pairs(price, demand)
    e.n_points = len(pts)
    if len(pts) < MIN_POINTS:
        e.note = (f"пар изменений {len(pts)} при минимуме {MIN_POINTS} — "
                  f"наклон определялся бы одним выбросом")
        return e

    sxx = sum(dp * dp for dp, _ in pts)
    if sxx <= 0:
        e.note = "цена не менялась — эластичность считать не по чему"
        return e
    e.value = sum(dp * dd for dp, dd in pts) / sxx

    if e.value > 0:
        e.verdict = "подозрительно"
        e.note = (f"эластичность положительная ({e.value:+.2f}): спрос растёт "
                  f"вместе с ценой. Бывает у престижных товаров, но чаще "
                  f"означает, что ряды описывают не то")
        return e

    e.verdict = "измерено"
    e.note = f"при росте цены на 1% спрос меняется на {e.value:.2f}%"
    _find_threshold(e, pts)
    return e


def _find_threshold(e: Elasticity, pts: Sequence[Tuple[float, float]]) -> None:
    """Найти точку, после которой падение резко ускоряется.

    Перебираются только те точки разреза, по обе стороны которых остаётся
    достаточно наблюдений: порог, опирающийся на две точки справа, — это не
    порог, а последняя пара значений.
    """
    ups = sorted((dp, dd) for dp, dd in pts if dp > 0)
    if len(ups) < 2 * MIN_SIDE:
        return
    best_at: Optional[float] = None
    best_ratio = 0.0
    for cut in range(MIN_SIDE, len(ups) - MIN_SIDE + 1):
        low, high = ups[:cut], ups[cut:]
        s_low = _slope(low)
        s_high = _slope(high)
        if s_low is None or s_high is None or s_low >= 0:
            continue
        ratio = s_high / s_low if s_low != 0 else 0.0
        if ratio > best_ratio:
            best_ratio, best_at = ratio, ups[cut][0]
    if best_at is not None and best_ratio >= BREAK_RATIO:
        e.threshold = best_at
        e.break_ratio = best_ratio
        e.note += (f"; при росте цены свыше {best_at * 100:.0f}% спрос падает "
                   f"в {best_ratio:.1f} раза круче — это обрыв, а не изгиб")


def _slope(pts: Sequence[Tuple[float, float]]) -> Optional[float]:
    sxx = sum(dp * dp for dp, _ in pts)
    if sxx <= 0:
        return None
    return sum(dp * dd for dp, dd in pts) / sxx


def cross_elasticity(price: Sequence[Optional[float]],
                     other_demand: Sequence[Optional[float]], *,
                     product: str = "товар",
                     substitute: str = "другой") -> Substitution:
    """Перекрёстная эластичность: куда переливается спрос.

    Положительная величина означает заменитель — спрос на него растёт, когда
    наш товар дорожает. Отрицательная означает дополняющий товар: он падает
    вместе с нашим, и на него нельзя рассчитывать как на укрытие.
    """
    s = Substitution(product=product, substitute=substitute)
    pts = _pairs(price, other_demand)
    s.n_points = len(pts)
    if len(pts) < MIN_POINTS:
        s.note = f"пар изменений {len(pts)} при минимуме {MIN_POINTS}"
        return s
    sxx = sum(dp * dp for dp, _ in pts)
    if sxx <= 0:
        s.note = "цена не менялась"
        return s
    s.value = sum(dp * dd for dp, dd in pts) / sxx
    s.verdict = "измерено"
    if s.value > 0:
        s.note = (f"при росте нашей цены на 1% спрос на «{substitute}» растёт "
                  f"на {s.value:.2f}% — это заменитель, туда уходят")
    else:
        s.note = (f"спрос на «{substitute}» падает вместе с нашим "
                  f"({s.value:.2f}) — это дополняющий товар, укрытием он не "
                  f"будет")
    return s


def matrix(price: Sequence[Optional[float]],
           demand: Sequence[Optional[float]],
           others: Dict[str, Sequence[Optional[float]]], *,
           product: str = "товар") -> Dict[str, Any]:
    """Матрица эластичности целиком: своя, пороги и все заменители.

    Заменители отсортированы по силе перелива — тот, куда уходят охотнее,
    идёт первым. Дополняющие товары не выбрасываются: без них список
    заменителей выглядел бы шире, чем он есть.
    """
    own = own_elasticity(price, demand, product=product)
    crosses = [cross_elasticity(price, v, product=product, substitute=k)
               for k, v in others.items()]
    subs = sorted([c for c in crosses if c.is_substitute],
                  key=lambda c: -(c.value or 0.0))
    comps = [c for c in crosses if not c.is_substitute]
    return {
        "своя эластичность": own.to_dict(),
        "заменители": [c.to_dict() for c in subs],
        "не заменители": [c.to_dict() for c in comps],
        "порог найден": own.threshold is not None,
    }


__all__ = ["Elasticity", "Substitution", "own_elasticity", "cross_elasticity",
           "matrix", "MIN_POINTS", "BREAK_RATIO", "MIN_SIDE"]
