# -*- coding: utf-8 -*-
"""Виртуальные популяции: производители, дистрибуторы, потребители.

==========================================================================
ПОЧЕМУ ТРИ ВИДА, А НЕ ОДИН «РЫНОК»
==========================================================================

Одной кривой спроса недостаточно, потому что шок доходит до трёх видов
по-разному и с разной скоростью:

* **производитель** держит запас сырья и контракты. Подорожание он какое-то
  время не переносит вовсе, а потом переносит сразу;
* **дистрибутор** живёт на марже и оборачиваемости. Он переносит быстрее, но
  частично — часть съедает конкуренция;
* **потребитель** не переносит ничего. Он либо платит, либо уходит к
  заменителю, либо перестаёт покупать. И порог у каждого свой.

Свести их в одну кривую значит потерять именно то, ради чего считается
ансамбль: неопределённость возникает не из-за случайности цен, а из-за того,
что при одном и том же шоке эти трое поведут себя по-разному, и заранее
неизвестно, кто первый сломается.

==========================================================================
РАЗБРОС ВНУТРИ ВИДА — НЕ УКРАШЕНИЕ
==========================================================================

Агенты одного вида отличаются друг от друга: запасом, маржой, порогом ухода.
Если сделать их одинаковыми, вся популяция сломается ровно в один момент, и
конус сценариев выродится в три параллельные линии. Разброс и есть источник
плавного перехода — и он берётся из заданных границ, а не выдумывается на
ходу.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

PRODUCER = "производитель"
DISTRIBUTOR = "дистрибутор"
CONSUMER = "потребитель"


@dataclass
class Producer:
    """Тот, кто делает товар из сырья."""

    #: на сколько шагов хватает запаса сырья по старой цене
    stock_steps: int
    #: доля подорожания сырья, которую он в итоге переносит в отпускную цену
    passthrough: float
    #: доля сырья в себестоимости
    material_share: float


@dataclass
class Distributor:
    """Тот, кто везёт и продаёт дальше."""

    #: наценка к закупочной цене
    margin: float
    #: какую часть подорожания он готов съесть маржой, прежде чем поднять цену
    absorb: float
    #: за сколько шагов оборачивается склад
    turnover_steps: int


@dataclass
class Consumer:
    """Тот, кто платит в конце."""

    #: относительный рост цены, после которого этот покупатель уходит
    quit_at: float
    #: куда уходит: ``заменитель`` или ``совсем``
    goes_to: str
    #: сколько покупает в шаг при нормальной цене
    volume: float


@dataclass
class Population:
    """Три вида вместе — то, по чему идёт прогон."""

    producers: List[Producer] = field(default_factory=list)
    distributors: List[Distributor] = field(default_factory=list)
    consumers: List[Consumer] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.producers) + len(self.distributors) + len(self.consumers)

    def to_dict(self) -> Dict[str, Any]:
        return {"производителей": len(self.producers),
                "дистрибуторов": len(self.distributors),
                "потребителей": len(self.consumers),
                "всего агентов": self.size}


#: границы разброса. Объявлены здесь и одним местом: разбросанные по коду
#: «магические» диапазоны расходятся при первой же правке, и популяция
#: начинает отличаться от той, на которой считали вчера.
DEFAULTS: Dict[str, Tuple[float, float]] = {
    "stock_steps": (0.0, 6.0),
    "passthrough": (0.2, 0.9),
    "material_share": (0.2, 0.7),
    "margin": (0.05, 0.40),
    "absorb": (0.0, 0.5),
    "turnover_steps": (1.0, 5.0),
    "quit_at": (0.03, 0.60),
    "volume": (0.5, 3.0),
}


def build(n_producers: int = 40, n_distributors: int = 60,
          n_consumers: int = 900, *, seed: int = 1,
          bounds: Optional[Dict[str, Tuple[float, float]]] = None
          ) -> Population:
    """Собрать популяцию с воспроизводимым разбросом.

    Args:
        n_producers: сколько производителей.
        n_distributors: сколько дистрибуторов.
        n_consumers: сколько конечных потребителей.
        seed: зерно. При одном зерне популяция всегда одна и та же — иначе
            сравнивать два прогона было бы не с чем.
        bounds: границы разброса; по умолчанию :data:`DEFAULTS`.

    Returns:
        Популяция трёх видов.
    """
    b = dict(DEFAULTS)
    if bounds:
        b.update(bounds)
    rnd = random.Random(seed)

    def u(name: str) -> float:
        lo, hi = b[name]
        return rnd.uniform(lo, hi)

    pop = Population()
    for _ in range(max(0, n_producers)):
        pop.producers.append(Producer(
            stock_steps=int(round(u("stock_steps"))),
            passthrough=u("passthrough"),
            material_share=u("material_share")))
    for _ in range(max(0, n_distributors)):
        pop.distributors.append(Distributor(
            margin=u("margin"), absorb=u("absorb"),
            turnover_steps=max(1, int(round(u("turnover_steps"))))))
    for _ in range(max(0, n_consumers)):
        # доля уходящих «совсем» растёт с порогом: тот, кто терпит долго,
        # уходит уже не к заменителю, а перестаёт покупать вовсе
        quit_at = u("quit_at")
        goes = "совсем" if rnd.random() < min(0.6, quit_at) else "заменитель"
        pop.consumers.append(Consumer(quit_at=quit_at, goes_to=goes,
                                      volume=u("volume")))
    return pop


__all__ = ["Producer", "Distributor", "Consumer", "Population", "build",
           "DEFAULTS", "PRODUCER", "DISTRIBUTOR", "CONSUMER"]
