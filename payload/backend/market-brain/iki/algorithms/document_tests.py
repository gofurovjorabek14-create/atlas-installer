"""Алгоритм 4 — документирование тестов гипотез.

Во время/после Чёрного ящика №3 (ТЗ 6.1): каждая гипотеза прогоняется по
популяции детерминированным движком, результат сравнивается с базовым сценарием,
и по каждой гипотезе формируется протокол (подтверждена/опровергнута, эффект).
"""

from __future__ import annotations

from typing import Dict, List

from ..engine.engine import yes_rates_many
from ..engine.products import ProductSpec
from ..models import AgentProfile, Hypothesis


def test_hypotheses(agents: List[AgentProfile], hypotheses: List[Hypothesis],
                    product: ProductSpec, base_yes_rate: float,
                    income_ref_map: Dict[str, float]) -> List[Hypothesis]:
    """Проверить гипотезы Чёрным ящиком №3 и заполнить протокол (Алгоритм 4).

    Для каждой гипотезы важна только доля «да» по выборке, поэтому решения
    считаются агрегатно (``yes_rates_many``): массивы агентов строятся один
    раз и переиспользуются на все гипотезы. Раньше здесь на каждую из ~50
    гипотез заново прогонялся весь движок с материализацией решения на каждого
    из сотен тысяч агентов — из-за этого крупные выборки не отвечали часами.
    """
    n = max(len(agents), 1)
    rates = yes_rates_many(agents, [h.scenario for h in hypotheses],
                           product, income_ref_map)
    for h, yes_rate in zip(hypotheses, rates):
        effect = yes_rate - base_yes_rate
        h.yes_rate = round(yes_rate, 4)
        h.effect = round(effect, 4)
        h.supported = effect > 0.02  # заметный положительный сдвиг
        if h.supported:
            h.note = (
                f"Подтверждена: доля «да» {yes_rate:.0%} против базовых "
                f"{base_yes_rate:.0%} (сдвиг +{effect:.0%})."
            )
        else:
            h.note = (
                f"Не подтверждена: доля «да» {yes_rate:.0%} против базовых "
                f"{base_yes_rate:.0%} (сдвиг {effect:+.0%})."
            )
    return hypotheses
