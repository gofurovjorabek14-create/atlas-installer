# -*- coding: utf-8 -*-
"""Предохранители ходов: отказы, вшитые в код, а не в регламент.

Регламент можно не прочитать. Функция, которая возвращает ``(False, причина)``,
не читается — она срабатывает. Три класса отказов:

1. **Цена ниже себестоимости.** Это признак хищнического ценообразования. Ход
   такого вида не выпускается независимо от того, насколько он выгоден в
   модели: модель считает прибыль, а не последствия разбирательства.

2. **Доля у порога доминирования.** Чем ближе клиент к порогу реестра
   доминирующих субъектов, тем дороже ему ЦЕНОВЫЕ ходы: они и есть то, за чем
   регулятор смотрит в первую очередь. Ходы на скорость, покрытие и продукт
   остаются доступны — они не запрещаются, а становятся единственным путём.

3. **Ход, рассчитанный на конкуренте, о котором ничего не известно.** Если
   апостериор типа почти равномерен, «наилучший ответ» конкурента — это
   фантазия с точностью до трети. Такой ход не блокируется навсегда, но
   помечается как авантюра и требует явного признания этого.

Порог доминирования вынесен в константу и НЕ является юридической нормой:
это порог наблюдения, при котором ходы меняют класс. Точное значение
определяется юристом клиента и задаётся при развёртывании.
"""

from __future__ import annotations

import math
from typing import Optional, Tuple

from .state import Move, RivalBelief, TYPES

#: доля рынка, с которой ценовые ходы заменяются неценовыми
DOMINANCE_WATCH = 0.30

#: энтропия типа (в натах), выше которой конкурент считается непрочитанным.
#: ln(3)≈1.0986 — полное незнание; 0.95 — примерно «две гипотезы из трёх живы».
ENTROPY_UNREAD = 0.95

#: ходы, которые считаются ценовыми и потому попадают под ограничение доли
PRICE_KINDS = frozenset({"rate", "price", "discount", "fee"})


def gate_move(move: Move, *, our_price: float, our_cost: float,
              our_share: float, belief: Optional[RivalBelief] = None,
              dominance_watch: float = DOMINANCE_WATCH
              ) -> Tuple[bool, str]:
    """Пропустить ход или отказать с причиной.

    Возвращает ``(allowed, reason)``. При ``allowed=True`` причина может быть
    непустой — это предупреждение, которое обязано доехать до отчёта.
    """
    if move.kind in PRICE_KINDS and our_price < our_cost:
        return False, ("цена ниже себестоимости — признак хищнического "
                       "ценообразования, ход не выпускается")

    if move.kind in PRICE_KINDS and our_share >= dominance_watch:
        return False, (f"доля рынка {our_share:.0%} у порога наблюдения "
                       f"{dominance_watch:.0%}: ценовые ходы заменяются "
                       f"неценовыми (скорость, покрытие, продукт)")

    if not move.reversible and move.cost_to_us > 0.0:
        note = (f"ход необратим в пределах {move.reversible_within_days} дн. — "
                f"порог принятия выше обычного")
        if belief is not None and belief.type_entropy() > ENTROPY_UNREAD:
            return False, (note + "; при этом конкурент не прочитан "
                           f"(энтропия типа {belief.type_entropy():.2f}) — "
                           "необратимый ход вслепую не выпускается")
        return True, note

    if belief is not None and belief.type_entropy() > ENTROPY_UNREAD:
        return True, (f"конкурент не прочитан (энтропия типа "
                      f"{belief.type_entropy():.2f} из {math.log(len(TYPES)):.2f}) — "
                      f"расчёт ответа приблизителен")

    if belief is not None and belief.is_unknown():
        return True, "убеждение о конкуренте ни на чём не основано (нет наблюдений)"

    return True, ""


def war_probability(belief: RivalBelief, move: Move) -> float:
    """Вероятность, что ход запустит ценовую войну.

    Считается по апостериору типа, а не по величине хода: одинаковый ход
    против «уступающего» и против «агрессивного» имеет разные последствия.
    Ограничение сверху — величина хода: микроскопический сдвиг войну не
    запускает ни у кого.
    """
    if move.kind not in PRICE_KINDS:
        return 0.0
    p = belief.type_probs
    base = (0.85 * p.get("aggressive", 0.0)
            + 0.25 * p.get("accommodating", 0.0)
            + 0.10 * p.get("constrained", 0.0))
    scale = min(1.0, abs(move.magnitude) / 0.05)     # 5% сдвига = полный масштаб
    return round(base * scale, 6)


__all__ = ["gate_move", "war_probability", "DOMINANCE_WATCH", "ENTROPY_UNREAD",
           "PRICE_KINDS"]
