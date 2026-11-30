"""Социальный граф агентов — связи «как в жизни» для опроса ЧЯ№1.

Агенты связаны друг с другом тремя типами связей (по убыванию силы влияния):

* **работа** — коллеги: один регион и одна профессия;
* **окружение** — соседи и общие занятия: один регион и одна возрастная
  полоса (махалля, двор, секции, родительские чаты);
* **соцсети** — дальние знакомства: случайные связи по всей стране
  (слабые, но дальнобойные — эффект «малого мира»).

Граф полностью детерминирован (seed): внутри каждого круга агенты
перемешиваются и соединяются кольцом с ближайшими K соседями; соцсетевые
связи — дальние «мосты» между кругами. Хранится компактно: плоские списки
рёбер (источник, сосед, вес) в обе стороны — готовый вход для волн влияния.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from ..models import AgentProfile

#: сила влияния по типу связи (работа > окружение > соцсети)
TIE_WEIGHTS = {"work": 1.0, "community": 0.7, "online": 0.4}

#: связей на агента по типам (итоговая степень ≈ сумма×2 из-за симметрии колец)
WORK_NEIGHBORS = 2      # по кольцу: ±1, ±2 → до 4 коллег
COMMUNITY_NEIGHBORS = 2 # до 4 соседей/знакомых по занятиям
ONLINE_TIES = 3         # дальние подписки/чаты


@dataclass
class SocialGraph:
    """Плоское представление графа: рёбра в обе стороны + статистика."""

    n: int
    src: List[int] = field(default_factory=list)
    dst: List[int] = field(default_factory=list)
    weight: List[float] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)

    def degree_avg(self) -> float:
        return len(self.src) / max(self.n, 1)

    def neighbors_of(self, i: int) -> List[Tuple[int, float]]:
        """Соседи агента (для протокола/отладки; медленно, не для волн)."""
        return [(self.dst[e], self.weight[e])
                for e in range(len(self.src)) if self.src[e] == i]


def _ring_ties(members: List[int], k: int, weight: float,
               rng: random.Random, graph: SocialGraph) -> int:
    """Кольцевые связи внутри круга: каждый с K ближайшими по кольцу.

    Перемешивание внутри круга детерминировано (rng) — «кто с кем дружит»
    воспроизводимо от seed, но не зависит от порядка генерации агентов.
    """
    m = len(members)
    if m < 2:
        return 0
    members = list(members)
    rng.shuffle(members)
    added = 0
    for idx, a in enumerate(members):
        for step in range(1, min(k, m - 1) + 1):
            b = members[(idx + step) % m]
            if a == b:
                continue
            graph.src.append(a)
            graph.dst.append(b)
            graph.weight.append(weight)
            graph.src.append(b)
            graph.dst.append(a)
            graph.weight.append(weight)
            added += 1
    return added


def _age_band(age: int) -> int:
    if age < 25:
        return 0
    if age < 35:
        return 1
    if age < 45:
        return 2
    if age < 55:
        return 3
    if age < 65:
        return 4
    return 5


def build_graph(agents: Sequence[AgentProfile], seed: int = 0) -> SocialGraph:
    """Построить детерминированный социальный граф популяции."""
    n = len(agents)
    graph = SocialGraph(n=n)
    rng = random.Random(seed ^ 0x5F3759DF)

    # -- круги по работе: регион × профессия ---------------------------
    work: Dict[Tuple[str, str], List[int]] = {}
    # -- круги окружения: регион × возрастная полоса --------------------
    community: Dict[Tuple[str, int], List[int]] = {}
    for i, a in enumerate(agents):
        work.setdefault((a.region, a.profession), []).append(i)
        community.setdefault((a.region, _age_band(a.age)), []).append(i)

    w_edges = 0
    for key in sorted(work):  # сортировка ключей — детерминизм обхода
        w_edges += _ring_ties(work[key], WORK_NEIGHBORS,
                              TIE_WEIGHTS["work"], rng, graph)
    c_edges = 0
    for key in sorted(community):
        c_edges += _ring_ties(community[key], COMMUNITY_NEIGHBORS,
                              TIE_WEIGHTS["community"], rng, graph)

    # -- соцсети: дальние мосты по всей популяции ------------------------
    o_edges = 0
    for i in range(n):
        for _ in range(ONLINE_TIES):
            j = rng.randrange(n)
            if j == i:
                continue
            graph.src.append(i)
            graph.dst.append(j)
            graph.weight.append(TIE_WEIGHTS["online"])
            graph.src.append(j)
            graph.dst.append(i)
            graph.weight.append(TIE_WEIGHTS["online"])
            o_edges += 1

    graph.stats = {
        "work_ties": w_edges,
        "community_ties": c_edges,
        "online_ties": o_edges,
        "degree_avg": round(graph.degree_avg(), 1),
    }
    return graph
