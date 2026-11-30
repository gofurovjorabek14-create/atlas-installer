# -*- coding: utf-8 -*-
"""Шоковые факторы: закрытый список, объявленные вероятности и величины.

==========================================================================
ПОЧЕМУ СПИСОК ЗАКРЫТ И ВЕЛИЧИНЫ ОБЪЯВЛЕНЫ
==========================================================================

Метод Монте-Карло даёт ровно то распределение, которое в него заложили. Если
шоки придумывать по ходу прогона, на выходе получится распределение фантазии
автора кода, поданное как вероятность события на рынке.

Поэтому каждый шок объявлен здесь и несёт три числа: с какой вероятностью
случается за шаг, какой силы бывает и по какому каналу бьёт. Все три видны,
все три можно оспорить и заменить своими — и это единственный честный способ
работать с вероятностями, которых никто не знает точно.

==========================================================================
ГЛАВНОЕ ПРЕДУПРЕЖДЕНИЕ КОНТУРА
==========================================================================

Вероятность сценария на выходе — это вероятность ВНУТРИ ЭТОЙ МОДЕЛИ при этих
заложенных шоках. Она не становится вероятностью события в мире оттого, что
прогонов был миллион. Миллион прогонов уменьшает ошибку выборки, а не ошибку
модели: неверная модель, прогнанная миллион раз, даёт очень точный неверный
ответ.

Это написано и в отчёте (:mod:`iki.ensemble.cone`), потому что фраза «мы
посчитали вероятность 23%» без этой оговорки читается как знание о будущем, а
является знанием о собственных допущениях.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: каналы, по которым шок входит в модель
CHANNEL_MATERIAL = "цена сырья"
CHANNEL_LOGISTICS = "стоимость логистики"
CHANNEL_SUPPLY = "доступность компонентов"
CHANNEL_DEMAND = "спрос"
CHANNEL_REGULATION = "регуляторные издержки"


@dataclass(frozen=True)
class Shock:
    """Один шоковый фактор с объявленными вероятностью и силой."""

    key: str
    name: str
    channel: str
    #: вероятность наступления за один шаг
    per_step_probability: float
    #: типичная сила: (минимум, максимум) относительного сдвига
    magnitude: Tuple[float, float]
    #: сколько шагов держится
    duration: Tuple[int, int]
    note: str = ""

    def draw(self, rnd: random.Random) -> Optional[Tuple[float, int]]:
        """Случиться ли на этом шаге, и если да — какой силы и надолго ли."""
        if rnd.random() >= self.per_step_probability:
            return None
        lo, hi = self.magnitude
        d_lo, d_hi = self.duration
        return rnd.uniform(lo, hi), rnd.randint(d_lo, d_hi)


#: Каталог. Значения — не «правда о мире», а объявленные допущения, которые
#: владелец обязан прочитать и при необходимости заменить своими.
CATALOG: Tuple[Shock, ...] = (
    Shock(key="fx_jump", name="резкий скачок курса валют",
          channel=CHANNEL_MATERIAL, per_step_probability=0.04,
          magnitude=(0.08, 0.35), duration=(2, 8),
          note="бьёт по импортному сырью и комплектующим; держится, пока не "
               "перезаключены контракты"),
    Shock(key="component_shortage", name="дефицит компонентов",
          channel=CHANNEL_SUPPLY, per_step_probability=0.03,
          magnitude=(0.10, 0.50), duration=(3, 12),
          note="удлиняет сроки и поднимает цену закупки одновременно"),
    Shock(key="regulation", name="изменение регуляторной политики",
          channel=CHANNEL_REGULATION, per_step_probability=0.02,
          magnitude=(0.03, 0.20), duration=(6, 24),
          note="редкий, но длительный: отменяется гораздо медленнее, чем "
               "вводится"),
    Shock(key="freight_spike", name="скачок стоимости перевозки",
          channel=CHANNEL_LOGISTICS, per_step_probability=0.05,
          magnitude=(0.05, 0.40), duration=(1, 6),
          note="самый частый и самый короткий из шоков"),
    Shock(key="demand_drop", name="провал спроса",
          channel=CHANNEL_DEMAND, per_step_probability=0.03,
          magnitude=(-0.30, -0.05), duration=(2, 10),
          note="единственный шок с отрицательной величиной: он бьёт не по "
               "издержкам, а по объёму"),
)

BY_KEY: Dict[str, Shock] = {s.key: s for s in CATALOG}


@dataclass
class Active:
    """Шок, который сейчас действует."""

    shock: Shock
    magnitude: float
    left: int


def step(active: List[Active], rnd: random.Random,
         catalog: Sequence[Shock] = CATALOG) -> Dict[str, float]:
    """Один шаг: погасить истёкшие, бросить новые, вернуть сумму по каналам.

    Args:
        active: список действующих шоков; изменяется на месте.
        rnd: генератор — передаётся снаружи, чтобы прогон был воспроизводим.
        catalog: какие шоки вообще возможны.

    Returns:
        Сумма воздействий по каналам за этот шаг.
    """
    for a in active:
        a.left -= 1
    active[:] = [a for a in active if a.left > 0]

    for s in catalog:
        # уже действующий шок того же вида заново не бросается: два дефицита
        # компонентов подряд — это один дефицит, а не два независимых
        if any(a.shock.key == s.key for a in active):
            continue
        got = s.draw(rnd)
        if got is not None:
            mag, dur = got
            active.append(Active(shock=s, magnitude=mag, left=dur))

    by_channel: Dict[str, float] = {}
    for a in active:
        by_channel[a.shock.channel] = (by_channel.get(a.shock.channel, 0.0)
                                       + a.magnitude)
    return by_channel


def declared() -> List[Dict[str, Any]]:
    """Каталог как он есть — для отчёта и для спора о допущениях."""
    return [{"шок": s.key, "название": s.name, "канал": s.channel,
             "вероятность за шаг": s.per_step_probability,
             "сила": list(s.magnitude), "длительность": list(s.duration),
             "примечание": s.note} for s in CATALOG]


__all__ = ["Shock", "Active", "CATALOG", "BY_KEY", "step", "declared",
           "CHANNEL_MATERIAL", "CHANNEL_LOGISTICS", "CHANNEL_SUPPLY",
           "CHANNEL_DEMAND", "CHANNEL_REGULATION"]
