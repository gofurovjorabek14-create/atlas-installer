"""Алгоритм 1 — распределение вводных / контроль реализма.

Срабатывает после генерации/актуализации популяции (ТЗ 6.1). Один сценарий
(вопрос/условие/гипотеза) распределяется среди всех агентов выборки — по ТЗ 5.1
это ОДИН вопрос на весь цикл агентов, а не один вопрос на агента. Сам вопрос
одинаков; варьируется только профиль агента.

Функция 2 Claude контролирует реализм распределения (не считает за агентов).
"""

from __future__ import annotations

from typing import Any, Dict

from ..analyst.base import Analyst
from ..models import Scenario


def run_distribution(analyst: Analyst, scenario: Scenario,
                     marginals: Dict[str, Any], sample_size: int,
                     geo: str) -> Dict[str, Any]:
    """Контроль реализма распределения (Функция 2) перед чёрными ящиками.

    Возвращает отчёт с полем ``approved`` и замечаниями. Сценарий уже единый для
    всей выборки (ТЗ 5.1), поэтому «распределение» здесь — это гейт реализма
    популяции, а не индивидуальная раздача условий.
    """
    realism = analyst.realism_control(marginals, sample_size, geo)
    return {
        "algorithm": "A1-distribute",
        "scenario": scenario.description,
        "realism": realism,
    }
