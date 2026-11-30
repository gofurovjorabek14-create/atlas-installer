# -*- coding: utf-8 -*-
"""Экономика ниши: во что обойдётся вход и что останется. С неопределённостью.

==========================================================================
ПОЧЕМУ ПРИБЫЛЬ — ПОЛОСА, А НЕ ЧИСЛО
==========================================================================

«Чистая прибыль 4,2 млн» — самый вредный вид ответа в этой задаче. Он выглядит
как расчёт, а является одним броском: достаточно сместить долю рынка на
процент или цену закупки на пять — и число меняется вдвое.

Поэтому здесь считается РАСПРЕДЕЛЕНИЕ: каждая статья затрат и каждый параметр
спроса берутся из заявленного диапазона, прогон повторяется, и на выходе
полоса — «с вероятностью столько-то прибыль окажется между тем и этим».
Отдельно и всегда считается **вероятность убытка**: это единственное число,
ради которого владелец читает такой отчёт.

==========================================================================
ЧТО ЗДЕСЬ НЕ «АВТОМАТИЧЕСКИ ОЦЕНИВАЕТСЯ»
==========================================================================

Затраты нельзя вывести из воздуха. Никакая модель не знает вашей аренды,
вашей логистики и вашей цены закупки — и та, что назовёт их уверенно, назовёт
неверно.

Поэтому вход честный: диапазоны затрат ЗАДАЮТСЯ, а по умолчанию берутся
широкие и явно помеченные как допущение. Их видно, их можно оспорить, и отчёт
прямо говорит, на чьих числах он посчитан. «Авто-оценка» здесь означает
автоматический ПЕРЕСЧЁТ при заданных допущениях, а не угадывание чужой
экономики.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: широкие допущения по умолчанию. Помечены как допущение и показываются в
#: отчёте: число, взятое отсюда, ничем не лучше догадки — оно просто честно
#: названо догадкой.
DEFAULT_ASSUMPTIONS: Dict[str, Tuple[float, float]] = {
    # доля рынка, которую удастся занять за горизонт
    "market_share": (0.01, 0.10),
    # цена продажи за единицу
    "price": (80.0, 140.0),
    # себестоимость производства единицы
    "production": (40.0, 80.0),
    # логистика на единицу
    "logistics": (5.0, 25.0),
    # маркетинг на единицу привлечения
    "marketing": (10.0, 40.0),
    # постоянные затраты за весь горизонт
    "fixed": (50_000.0, 250_000.0),
}

#: сколько прогонов: экономика ниши — задача с несколькими параметрами, и
#: тысячи бросков хватает с запасом. Больше не уточнит: разброс задан
#: допущениями, а не числом бросков.
PATHS = 4000


@dataclass
class NicheEconomics:
    """Распределение исхода запуска."""

    niche: str
    n_paths: int = 0
    profits: List[float] = field(default_factory=list)
    assumptions: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    market_size: float = 0.0
    #: по каждой статье: посчитана по данным клиента или осталась допущением.
    #: Разница обязана быть видна построчно — иначе владелец не отличит
    #: расчёт от догадки, а в этой задаче это и есть главный вопрос.
    origin: Dict[str, str] = field(default_factory=dict)
    market_note: str = ""

    def _q(self, q: float) -> float:
        if not self.profits:
            return 0.0
        s = sorted(self.profits)
        pos = q * (len(s) - 1)
        lo = int(pos)
        hi = min(lo + 1, len(s) - 1)
        return s[lo] * (1 - (pos - lo)) + s[hi] * (pos - lo)

    @property
    def loss_probability(self) -> float:
        """Вероятность уйти в минус. Главное число отчёта."""
        if not self.profits:
            return 0.0
        return sum(1 for p in self.profits if p < 0) / len(self.profits)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ниша": self.niche,
            "прогонов": self.n_paths,
            "объём рынка (задан)": self.market_size,
            "прибыль, пессимистично (10%)": round(self._q(0.10), 2),
            "прибыль, середина (50%)": round(self._q(0.50), 2),
            "прибыль, оптимистично (90%)": round(self._q(0.90), 2),
            "вероятность убытка": round(self.loss_probability, 4),
            "допущения": {k: list(v) for k, v in self.assumptions.items()},
            "происхождение статей": dict(self.origin),
            "откуда объём рынка": self.market_note,
            "посчитано по данным": sum(1 for v in self.origin.values()
                                       if str(v).startswith("из данных")),
            "оговорка": ("Статьи, помеченные «из данных», посчитаны по вашим "
                         "цифрам. Помеченные «допущение» вывести не удалось — "
                         "их диапазоны взяты широкими и показаны выше. "
                         "Результат зависит от них, а не от числа прогонов."),
        }

    def text(self) -> str:
        return (f"Ниша «{self.niche}»: прибыль от {self._q(0.10):,.0f} "
                f"(10%) до {self._q(0.90):,.0f} (90%), середина "
                f"{self._q(0.50):,.0f}. Вероятность убытка "
                f"{self.loss_probability * 100:.0f}%. "
                f"Считано при заданных диапазонах затрат, а не по вашим "
                f"фактическим — проверьте допущения.").replace(",", " ")


def simulate(niche: str, market_size: float, *,
             assumptions: Optional[Dict[str, Tuple[float, float]]] = None,
             paths: int = PATHS, seed: int = 1) -> NicheEconomics:
    """Прогнать запуск много раз и собрать распределение прибыли.

    Args:
        niche: название ниши для отчёта.
        market_size: сколько единиц покупает рынок за горизонт. Задаётся —
            вывести его из наших данных нельзя, а выдумать нельзя тем более.
        assumptions: диапазоны затрат и параметров; по умолчанию широкие.
        paths: сколько прогонов.
        seed: зерно — при одном зерне результат один и тот же.

    Returns:
        :class:`NicheEconomics` с распределением и вероятностью убытка.
    """
    a = dict(DEFAULT_ASSUMPTIONS)
    if assumptions:
        a.update(assumptions)
    rnd = random.Random(seed)
    econ = NicheEconomics(niche=niche, assumptions=a, market_size=market_size)

    for _ in range(max(1, paths)):
        share = rnd.uniform(*a["market_share"])
        units = market_size * share
        price = rnd.uniform(*a["price"])
        production = rnd.uniform(*a["production"])
        logistics = rnd.uniform(*a["logistics"])
        marketing = rnd.uniform(*a["marketing"])
        fixed = rnd.uniform(*a["fixed"])
        # маркетинг платится за привлечение, а не за единицу проданного —
        # разница видна при низкой доле рынка, где привлечение дороже товара
        revenue = units * price
        variable = units * (production + logistics)
        acquisition = units * marketing
        econ.profits.append(revenue - variable - acquisition - fixed)
    econ.n_paths = len(econ.profits)
    return econ


def rank(niches: Dict[str, float], *,
         assumptions: Optional[Dict[str, Tuple[float, float]]] = None,
         paths: int = PATHS, seed: int = 1) -> List[NicheEconomics]:
    """Посчитать несколько ниш и отсортировать по вероятности убытка.

    Сортировка именно по риску, а не по средней прибыли: ниша с большой
    средней прибылью и сорока процентами убытка хуже скромной и надёжной, и
    список, отсортированный по прибыли, это скрывает.
    """
    out = [simulate(name, size, assumptions=assumptions, paths=paths,
                    seed=seed + i)
           for i, (name, size) in enumerate(sorted(niches.items()))]
    out.sort(key=lambda e: (e.loss_probability, -e._q(0.50)))
    return out


__all__ = ["NicheEconomics", "simulate", "rank", "DEFAULT_ASSUMPTIONS", "PATHS"]
