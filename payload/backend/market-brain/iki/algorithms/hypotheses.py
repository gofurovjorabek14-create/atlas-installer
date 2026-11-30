"""Алгоритм 3 — структурирование гипотез.

Принимает гипотезы от Claude (Функция 5) и готовит их к распределению по агентам
для Чёрного ящика №3 (ТЗ 6.1). Дедуплицирует и ограничивает число проверяемых
гипотез, чтобы цикл оставался ограниченным.
"""

from __future__ import annotations

from typing import List

from ..models import Hypothesis


def structure_hypotheses(hypotheses: List[Hypothesis],
                         limit: int = 4) -> List[Hypothesis]:
    """Подготовить список гипотез к проверке: дедуп + ограничение."""
    seen = set()
    out: List[Hypothesis] = []
    for h in hypotheses:
        key = (
            h.scenario.product_ref,
            round(h.scenario.price_change, 3),
            h.scenario.sharia_alt,
            tuple(sorted(h.scenario.features.items())),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(h)
        if len(out) >= limit:
            break
    return out
