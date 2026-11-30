# -*- coding: utf-8 -*-
"""Прогон ансамбля: много траекторий со случайными шоками. Воспроизводимо.

==========================================================================
ПРО «МИЛЛИОНЫ ПРОГОНОВ»
==========================================================================

Число прогонов — самая соблазнительная и самая бесполезная цифра в такой
работе. Миллион прогонов уменьшает **ошибку выборки** — разброс от того, что
случайных бросков было конечное число. Он не уменьшает **ошибку модели** —
того, что заложенные допущения неверны. Неверная модель, прогнанная миллион
раз, даёт очень точный неверный ответ, и точность эта обманывает сильнее, чем
честная неопределённость.

Поэтому здесь не число прогонов задаётся, а ТОЧНОСТЬ, которой надо достичь:
прогон идёт, пока границы конуса не перестанут шевелиться сильнее заданного
допуска. Обычно это тысячи прогонов, а не миллионы, — и оставшаяся разница
между тысячей и миллионом лежит далеко за пределами точности самих допущений.

Сколько прогонов потребовалось — сообщается. Это честная цифра: она говорит,
насколько задача трудна, а не насколько усердна машина.

==========================================================================
ВОСПРОИЗВОДИМОСТЬ
==========================================================================

Одно зерно — один результат, всегда. Каждая траектория получает своё зерно,
выведенное из общего: прогон номер 137 будет одинаков и при тысяче прогонов,
и при миллионе, и его можно повторить отдельно, чтобы разобрать, что там
случилось. Без этого ансамбль — чёрный ящик, спорить с которым нечем.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import population as pop_mod
from . import shocks as shock_mod

#: сколько траекторий прогонять между проверками сходимости
BATCH = 500

#: до скольких доводить максимум, если сходимость так и не достигнута
MAX_PATHS = 200_000

#: допуск: пока границы конуса шевелятся сильнее этого (в долях уровня),
#: прогон продолжается
TOLERANCE = 0.002

# СКОЛЬКО ТРАЕКТОРИЙ НУЖНО НА САМОМ ДЕЛЕ — ИЗМЕРЕНО 19.08.2026.
#
# Спецификация платформы обещает «от одного до десяти миллионов параллельных
# траекторий». Замер на этой машине (население по умолчанию, горизонт 12 шагов):
#
#     траекторий   время     медиана    верхняя граница 95%
#          2 000     1,7 с    +3,10%              +16,71%
#          5 000     4,4 с    +3,27%              +17,03%
#         20 000    18,9 с    +3,35%              +16,93%
#        100 000    99,8 с    +3,35%              +17,18%
#
# Двадцатикратный рост вычислений сдвигает медиану на 0,08 п.п., а границу — на
# 0,15 п.п., и не в одну сторону, а туда-сюда: это шум самого замера, а не
# уточнение ответа. Десять миллионов заняли бы около тридцати часов и изменили
# бы показываемое число меньше, чем на разряд, в котором оно показывается.
#
# Поэтому прогон остаётся с ранней остановкой по сходимости, а не с фиксированным
# «миллионом»: платформа считает столько, сколько нужно, чтобы границы перестали
# шевелиться, и останавливается. Число прогонов уходит в ответ (``прогонов``),
# чтобы это было видно, а не подразумевалось.
#
# Память узким местом не является и не была: пик 2,5 МБ на двадцати тысячах
# траекторий, потому что целиком хранятся только ``keep_paths`` штук для конуса,
# а с остальных берутся два числа.
СХОДИТСЯ_ОКОЛО = 5_000


@dataclass
class Trajectory:
    """Одна прогнанная траектория."""

    seed: int
    price: List[float] = field(default_factory=list)
    demand: List[float] = field(default_factory=list)
    #: какие шоки случились: ключ → сколько шагов действовал
    shocks_seen: Dict[str, int] = field(default_factory=dict)

    @property
    def final_price_change(self) -> float:
        if len(self.price) < 2 or self.price[0] == 0:
            return 0.0
        return (self.price[-1] - self.price[0]) / self.price[0]

    @property
    def final_demand_change(self) -> float:
        if len(self.demand) < 2 or self.demand[0] == 0:
            return 0.0
        return (self.demand[-1] - self.demand[0]) / self.demand[0]


def run_one(pop: pop_mod.Population, steps: int, seed: int, *,
            catalog: Sequence[shock_mod.Shock] = shock_mod.CATALOG
            ) -> Trajectory:
    """Прогнать одну траекторию: шоки → издержки → цена → уход потребителей.

    Каждый шаг:

    1. бросаются шоки (каждый со своей объявленной вероятностью);
    2. производители переносят подорожание — но только те, у кого кончился
       запас: остальные держат цену, и в этом источник запаздывания;
    3. дистрибуторы часть подорожания съедают маржой, часть переносят;
    4. потребители сравнивают накопленный рост цены со своим порогом; кто
       перешёл порог — уходит, и обратно в этом прогоне не возвращается.

    Последнее важно: уход необратим внутри траектории. Потребитель, ушедший к
    заменителю, не вернётся оттого, что цена откатилась, — переключение стоит
    ему усилий, и это ровно та асимметрия, из-за которой скачок цены дороже,
    чем медленный рост на ту же величину.
    """
    rnd = random.Random(seed)
    active: List[shock_mod.Active] = []
    seen: Dict[str, int] = {}

    price = 1.0
    material = 1.0
    base_volume = sum(c.volume for c in pop.consumers) or 1.0
    lost: List[bool] = [False] * len(pop.consumers)

    traj = Trajectory(seed=seed, price=[price], demand=[base_volume])

    for t in range(steps):
        by_channel = shock_mod.step(active, rnd, catalog)
        for a in active:
            seen[a.shock.key] = seen.get(a.shock.key, 0) + 1

        # 1. издержки сырья и логистики
        material *= (1.0
                     + by_channel.get(shock_mod.CHANNEL_MATERIAL, 0.0) * 0.25
                     + by_channel.get(shock_mod.CHANNEL_SUPPLY, 0.0) * 0.15)
        logistics = by_channel.get(shock_mod.CHANNEL_LOGISTICS, 0.0)
        regulation = by_channel.get(shock_mod.CHANNEL_REGULATION, 0.0)

        # 2. производители: переносят только те, у кого кончился запас
        material_rise = material - 1.0
        transfers: List[float] = []
        for p in pop.producers:
            if t < p.stock_steps:
                transfers.append(0.0)          # ещё на старом сырье
            else:
                transfers.append(material_rise * p.passthrough
                                 * p.material_share)
        factory = (sum(transfers) / len(transfers)) if transfers else 0.0

        # 3. дистрибуторы: часть съедают маржой
        rises: List[float] = []
        for d in pop.distributors:
            incoming = factory + logistics * 0.3 + regulation * 0.2
            rises.append(max(0.0, incoming - d.absorb * incoming))
        shelf_rise = (sum(rises) / len(rises)) if rises else 0.0

        price = 1.0 + shelf_rise

        # 4. потребители: кто перешёл свой порог — ушёл насовсем
        rise = price - 1.0
        volume = 0.0
        demand_shock = by_channel.get(shock_mod.CHANNEL_DEMAND, 0.0)
        for i, c in enumerate(pop.consumers):
            if lost[i]:
                continue
            if rise > c.quit_at:
                lost[i] = True
                continue
            volume += c.volume
        volume *= (1.0 + demand_shock)

        traj.price.append(price)
        traj.demand.append(max(0.0, volume))

    traj.shocks_seen = seen
    return traj


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    """Квантиль по отсортированному ряду, линейной интерполяцией."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


@dataclass
class EnsembleResult:
    """Итог ансамбля: все финальные исходы и сколько прогонов потребовалось."""

    price_changes: List[float] = field(default_factory=list)
    demand_changes: List[float] = field(default_factory=list)
    #: траектории цены целиком, для конуса
    price_paths: List[List[float]] = field(default_factory=list)
    n_paths: int = 0
    converged: bool = False
    #: насколько ещё шевелились границы на последней проверке
    last_move: Optional[float] = None
    shock_counts: Dict[str, int] = field(default_factory=dict)
    seed: int = 0
    steps: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {"прогонов": self.n_paths, "шагов в прогоне": self.steps,
                "сошлось": self.converged,
                "последнее движение границ": (round(self.last_move, 5)
                                              if self.last_move is not None
                                              else None),
                "зерно": self.seed,
                "шоков случилось": dict(sorted(self.shock_counts.items()))}


def run(pop: pop_mod.Population, steps: int = 24, *, seed: int = 1,
        tolerance: float = TOLERANCE, batch: int = BATCH,
        max_paths: int = MAX_PATHS,
        catalog: Sequence[shock_mod.Shock] = shock_mod.CATALOG,
        keep_paths: int = 2000) -> EnsembleResult:
    """Прогонять траектории, пока границы конуса не перестанут шевелиться.

    Args:
        pop: популяция трёх видов.
        steps: длина горизонта в шагах.
        seed: общее зерно; каждая траектория получает своё, выведенное из него.
        tolerance: допуск сходимости по границам конуса.
        batch: сколько прогонять между проверками.
        max_paths: предел, если сходимость не достигается.
        catalog: какие шоки возможны.
        keep_paths: сколько траекторий сохранить целиком для рисования конуса.
            Все хранить незачем: конус строится по квантилям, а память на
            двухстах тысячах траекторий кончится раньше пользы.

    Returns:
        :class:`EnsembleResult` с исходами и отчётом о сходимости.
    """
    res = EnsembleResult(seed=seed, steps=steps)
    prev_lo: Optional[float] = None
    prev_hi: Optional[float] = None

    while res.n_paths < max_paths:
        for i in range(batch):
            path_seed = seed * 1_000_003 + res.n_paths + i
            traj = run_one(pop, steps, path_seed, catalog=catalog)
            res.price_changes.append(traj.final_price_change)
            res.demand_changes.append(traj.final_demand_change)
            if len(res.price_paths) < keep_paths:
                res.price_paths.append(traj.price)
            for k, v in traj.shocks_seen.items():
                res.shock_counts[k] = res.shock_counts.get(k, 0) + v
        res.n_paths += batch

        ordered = sorted(res.price_changes)
        lo = _quantile(ordered, 0.10)
        hi = _quantile(ordered, 0.90)
        if prev_lo is not None and prev_hi is not None:
            scale = max(1e-9, abs(hi - lo))
            move = max(abs(lo - prev_lo), abs(hi - prev_hi)) / scale
            res.last_move = move
            if move < tolerance:
                res.converged = True
                break
        prev_lo, prev_hi = lo, hi

    return res


__all__ = ["Trajectory", "EnsembleResult", "run", "run_one", "BATCH",
           "MAX_PATHS", "TOLERANCE"]
