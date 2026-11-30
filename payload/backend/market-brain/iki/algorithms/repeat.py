"""Алгоритм 6 — решение о повторе цикла.

При отрицательном вердикте Алгоритма 5 цикл возвращается к Алгоритму 2 (ТЗ 6.1).
Число повторов ограничено потолком ``MAX_CYCLE_ITERATIONS`` (защита от
зацикливания на неустранимом отклонении — например, сценарии «чёрный лебедь»,
где повтор не изменит отклонение).
"""

from __future__ import annotations

from ..config import MAX_CYCLE_ITERATIONS
from ..models import QCVerdict


def should_repeat(verdict: QCVerdict, iterations: int) -> bool:
    """Нужно ли повторить цикл (вернуться к Алгоритму 2)."""
    if verdict.passed:
        return False
    if iterations >= MAX_CYCLE_ITERATIONS:
        return False
    # повтор бессмысленен для «чёрного лебедя»: отклонение задано сценарием
    if verdict.deviation_class == "black_swan":
        return False
    return True
