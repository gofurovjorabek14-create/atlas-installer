"""Алгоритм 2 — анализ агрегированного поведения групп.

Запускается дважды за цикл (после Чёрного ящика №1 и после Чёрного ящика №2,
ТЗ 2/6.1). Принимает решения агентов и обобщает поведение сегментов: общая доля
«да», средняя уверенность, доминирующие ключевые факторы и разбивка по
измерениям (регион, доход, религия, профессия, возраст).

Сетевые эффекты и динамика во времени сюда не входят — это граница модели
(engine-spec 8): движок решает одношагово по каждому агенту, а агрегирование
групп — уже уровень этого алгоритма.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List

from ..models import Aggregate, AgentProfile, Decision, SegmentStat


def _income_band(income: int, ref: float) -> str:
    rel = income / max(ref, 1.0)
    if rel < 0.6:
        return "доход: низкий"
    if rel < 1.0:
        return "доход: ниже медианы"
    if rel < 1.8:
        return "доход: выше медианы"
    if rel < 3.5:
        return "доход: высокий"
    return "доход: верхний"


def _age_band(age: int) -> str:
    if age < 25:
        return "возраст: 18–24"
    if age < 35:
        return "возраст: 25–34"
    if age < 45:
        return "возраст: 35–44"
    if age < 55:
        return "возраст: 45–54"
    if age < 65:
        return "возраст: 55–64"
    return "возраст: 65+"


def _segment_keys(agent: AgentProfile, ref: float) -> Dict[str, str]:
    return {
        "region": f"регион: {agent.region}",
        "income": _income_band(agent.income, ref),
        "religion": f"религия: {agent.religion}",
        "profession": f"профессия: {agent.profession}",
        "age": _age_band(agent.age),
    }


def aggregate(agents: List[AgentProfile], decisions: List[Decision],
              income_ref_map: Dict[str, float], label: str = "") -> Aggregate:
    """Обобщить решения агентов в агрегат по сегментам (Алгоритм 2)."""
    n = len(decisions)
    if n == 0:
        return Aggregate(0, 0.0, 0.0, {}, {}, label)

    yes = sum(d.decision for d in decisions)
    conf_sum = sum(d.confidence for d in decisions)
    factors: Counter = Counter(d.key_factor for d in decisions)

    # накопители по измерениям: dim -> segment -> [n, yes, conf_sum, factor_counter]
    dims = ["region", "income", "religion", "profession", "age"]
    acc: Dict[str, Dict[str, list]] = {d: defaultdict(lambda: [0, 0, 0.0, Counter()])
                                       for d in dims}

    for agent, dec in zip(agents, decisions):
        ref = income_ref_map.get(agent.region, 1.0)
        keys = _segment_keys(agent, ref)
        for dim in dims:
            slot = acc[dim][keys[dim]]
            slot[0] += 1
            slot[1] += dec.decision
            slot[2] += dec.confidence
            slot[3][dec.key_factor] += 1

    segments: Dict[str, List[SegmentStat]] = {}
    for dim in dims:
        stats: List[SegmentStat] = []
        for name, (cnt, y, cs, fc) in acc[dim].items():
            dom = fc.most_common(1)[0][0] if fc else ""
            stats.append(SegmentStat(
                name=name, n=cnt, yes_rate=round(y / cnt, 4),
                avg_confidence=round(cs / cnt, 4), dominant_factor=dom,
            ))
        stats.sort(key=lambda s: s.n, reverse=True)
        segments[dim] = stats

    return Aggregate(
        n=n,
        yes_rate=round(yes / n, 4),
        avg_confidence=round(conf_sum / n, 4),
        dominant_factors=dict(factors.most_common()),
        segments=segments,
        label=label,
    )
