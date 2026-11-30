# -*- coding: utf-8 -*-
"""Перенос издержек: через сколько недель и в какой доле. Измерение.

==========================================================================
ЧТО ЗДЕСЬ СЧИТАЕТСЯ
==========================================================================

Две величины на каждое ребро цепочки, и путать их нельзя:

* **срок переноса** — через сколько шагов подорожание наверху доходит донизу.
  Это в точности измеренное опережение из :mod:`iki.signals.lead`: ряд
  сырья движется раньше ряда изделия ровно на срок переноса;
* **коэффициент передачи** — какая ДОЛЯ подорожания доходит. Металл вырос на
  10%, оборудование на 3% — коэффициент 0,3. Он почти никогда не равен
  единице: по дороге стоят запасы, контракты с фиксированной ценой, чужая
  маржа и замещение материала.

Срок без коэффициента бесполезен: «через шесть недель подорожает» — на
сколько? Коэффициент без срока тоже: «на треть» — когда? Поэтому здесь либо
обе, либо честный отказ.

==========================================================================
ГЛАВНОЕ: ОТКУДА БЕРЁТСЯ ИСКЛЮЧЕНИЕ ЛОЖНЫХ КОРРЕЛЯЦИЙ
==========================================================================

Перебирая пары рядов, сильную корреляцию найдёшь во множестве мест. Отличить
перенос издержек от совпадения по одним числам нельзя. Здесь работают четыре
отсекателя сразу, и каждый убирает свой класс ложного:

1. **Направление по цепочке** (:mod:`iki.valuechain.stages`). Цена станка не
   поднимает стоимость руды. Связь против течения отвергается независимо от
   силы — это знание предметной области, которого у статистики нет.
2. **Знак срока.** Издержки идут вперёд во времени. Если «следствие»
   шевельнулось раньше «причины», перед нами не перенос, а общий драйвер либо
   обратная причинность.
3. **Значимость с поправкой на перебор** — уже встроена в
   :func:`iki.signals.lead.measure`: проверив тринадцать сдвигов, «редкое»
   получаешь в тринадцать раз чаще.
4. **Проверка через посредника.** Если между сырьём и изделием лежит
   переработка, прямая связь может целиком объясняться цепочкой через неё. Это
   не ложная связь, но и не прямая: перекладывать её как прямую значит считать
   один и тот же перенос дважды (:func:`explained_by_path`).

==========================================================================
ЧЕГО ЗДЕСЬ НЕТ
==========================================================================

Нет коэффициента, посчитанного на паре точек. Нет переноса «по здравому
смыслу», когда данных не хватило. Нет доверия к отрицательному коэффициенту:
подорожание сырья, снижающее цену изделия, — это признак того, что ряды
описывают не то, что мы думаем, и такой результат помечается как
подозрительный, а не публикуется как открытие.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..signals.lead import LeadResult, measure
from . import stages

#: коэффициент выше этого означал бы, что изделие дорожает СИЛЬНЕЕ сырья в
#: относительном выражении. Такое бывает, но обычно это признак, что ряды
#: описывают разное или что сработал общий драйвер. Помечается, не публикуется.
SUSPICIOUS_ABOVE = 1.5

#: меньше этого числа совпавших изменений — коэффициент не считаем: на пяти
#: точках наклон определяется одним выбросом
MIN_POINTS = 12


@dataclass
class Passthrough:
    """Измеренный перенос издержек по одному ребру цепочки."""

    cause: str
    effect: str
    cause_stage: str = ""
    effect_stage: str = ""
    #: срок переноса в шагах сетки (обычно месяцы)
    lag_steps: Optional[int] = None
    #: доля подорожания, доходящая донизу
    coefficient: Optional[float] = None
    correlation: Optional[float] = None
    n_points: int = 0
    p_value: Optional[float] = None
    #: ``измерено`` | ``не подтвердилось`` | ``против течения`` |
    #: ``проверить не на чем`` | ``подозрительно``
    verdict: str = "проверить не на чем"
    note: str = ""

    @property
    def usable(self) -> bool:
        return self.verdict == "измерено"

    def to_dict(self) -> Dict[str, Any]:
        return {"причина": self.cause, "следствие": self.effect,
                "передел причины": self.cause_stage,
                "передел следствия": self.effect_stage,
                "срок переноса, шагов": self.lag_steps,
                "коэффициент передачи": (round(self.coefficient, 3)
                                         if self.coefficient is not None else None),
                "связь": (round(self.correlation, 3)
                          if self.correlation is not None else None),
                "точек": self.n_points,
                "вероятность случайности": (round(self.p_value, 4)
                                            if self.p_value is not None else None),
                "вывод": self.verdict, "примечание": self.note}


def _rel_changes(values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """Относительные изменения: подорожание в долях, а не в рублях.

    Коэффициент передачи — это отношение ПРОЦЕНТОВ, иначе он зависел бы от
    единиц измерения: тонна руды и штука оборудования стоят разного порядка, и
    наклон в абсолютных величинах не означал бы ничего.
    """
    out: List[Optional[float]] = [None]
    for i in range(1, len(values)):
        a, b = values[i - 1], values[i]
        if a is None or b is None or a == 0:
            out.append(None)
        else:
            out.append((b - a) / abs(a))
    return out


def _slope(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Наклон через начало координат: на сколько ys меняется при +1 в xs.

    Через начало координат намеренно: свободный член означал бы, что изделие
    дорожает само по себе даже при неподвижном сырье. Такой рост существует
    (инфляция, маржа), но он не перенос издержек, и приписывать его сырью
    нельзя.
    """
    sxx = sum(x * x for x in xs)
    if sxx <= 0:
        return None
    return sum(x * y for x, y in zip(xs, ys)) / sxx


def measure_edge(cause_values: Sequence[Optional[float]],
                 effect_values: Sequence[Optional[float]], *,
                 cause: str, effect: str,
                 cause_stage: str, effect_stage: str,
                 max_lag: int = 12) -> Passthrough:
    """Измерить перенос по одному ребру: срок и коэффициент.

    Args:
        cause_values: ряд цены наверху, сведённый на общую шкалу.
        effect_values: ряд цены внизу, на той же шкале.
        cause: имя ряда-причины.
        effect: имя ряда-следствия.
        cause_stage: передел причины.
        effect_stage: передел следствия.
        max_lag: до скольких шагов проверять срок переноса.

    Returns:
        :class:`Passthrough`. Отказ — законный исход, а не сбой.
    """
    p = Passthrough(cause=cause, effect=effect, cause_stage=cause_stage,
                    effect_stage=effect_stage)

    # 1. Направление по цепочке. Отсекается до всякой статистики: цена станка
    #    не поднимает стоимость руды, какой бы ни была корреляция.
    if not stages.is_downstream(cause_stage, effect_stage):
        p.verdict = "против течения"
        p.note = (f"«{cause_stage}» не выше «{effect_stage}» по цепочке — "
                  f"переносом издержек это быть не может")
        return p

    # 2. Срок переноса = измеренное опережение причины над следствием.
    #    Значимость с поправкой на перебор сдвигов уже внутри.
    led: LeadResult = measure(cause_values, effect_values,
                              candidate_name=cause, reference_name=effect,
                              max_shift=max_lag)
    p.correlation = led.correlation
    p.p_value = led.p_value
    p.n_points = led.n_observations

    if led.verdict == "проверить не на чем":
        p.note = led.note
        return p
    if led.verdict != "измерено":
        p.verdict = "не подтвердилось"
        p.note = led.note
        return p

    # 3. Знак срока. Издержки идут вперёд во времени.
    if (led.lead_steps or 0) <= 0:
        p.verdict = "не подтвердилось"
        p.lag_steps = led.lead_steps
        p.note = (f"следствие движется не позже причины (сдвиг "
                  f"{led.lead_steps}) — это не перенос издержек, а общий "
                  f"драйвер либо обратная причинность")
        return p

    p.lag_steps = led.lead_steps

    # 4. Коэффициент: на сколько процентов дорожает изделие при +1% сырья,
    #    с найденным сроком.
    cx = _rel_changes(cause_values)
    cy = _rel_changes(effect_values)
    xs: List[float] = []
    ys: List[float] = []
    for i in range(len(cy)):
        j = i - p.lag_steps
        if j < 0 or j >= len(cx):
            continue
        a, b = cx[j], cy[i]
        if a is None or b is None:
            continue
        xs.append(a)
        ys.append(b)
    if len(xs) < MIN_POINTS:
        p.verdict = "проверить не на чем"
        p.note = (f"на найденном сроке совпало {len(xs)} изменений при "
                  f"минимуме {MIN_POINTS} — наклон определялся бы одним "
                  f"выбросом")
        return p

    slope = _slope(xs, ys)
    if slope is None:
        p.verdict = "проверить не на чем"
        p.note = "изменения причины нулевые — переносить нечего"
        return p
    p.coefficient = slope
    p.n_points = len(xs)

    if slope < 0:
        p.verdict = "подозрительно"
        p.note = (f"коэффициент отрицательный ({slope:+.2f}): подорожание "
                  f"сырья снижает цену изделия. Так не переносят издержки — "
                  f"скорее ряды описывают не то, что предполагалось")
        return p
    if slope > SUSPICIOUS_ABOVE:
        p.verdict = "подозрительно"
        p.note = (f"коэффициент {slope:.2f} — изделие дорожает сильнее сырья. "
                  f"Бывает, но чаще означает общий драйвер или несопоставимые "
                  f"ряды; проверьте, прежде чем опираться")
        return p

    p.verdict = "измерено"
    p.note = (f"подорожание доходит за {p.lag_steps} шаг(ов) в доле "
              f"{slope:.2f} по {len(xs)} наблюдениям")
    return p


def explained_by_path(direct: Passthrough,
                      through: Sequence[Passthrough]) -> Optional[str]:
    """Объясняется ли прямая связь цепочкой через посредника.

    Если сырьё → материал → изделие измерены оба, то произведение их
    коэффициентов и сумма сроков должны примерно давать прямую связь. Когда
    дают — прямое ребро не отдельный канал, а тот же перенос, посчитанный
    целиком. Оставить оба значит удвоить эффект при прогоне каскада.

    Returns:
        Пояснение, если объясняется. ``None`` — прямая связь несёт своё.
    """
    if not direct.usable or not through or not all(t.usable for t in through):
        return None
    lag_sum = sum(t.lag_steps or 0 for t in through)
    coef_prod = 1.0
    for t in through:
        coef_prod *= (t.coefficient or 0.0)
    if direct.lag_steps is None or direct.coefficient is None:
        return None
    lag_close = abs(direct.lag_steps - lag_sum) <= 1
    coef_close = (abs(direct.coefficient - coef_prod)
                  <= max(0.05, 0.25 * abs(coef_prod)))
    if lag_close and coef_close:
        chain = " → ".join([t.cause for t in through] + [through[-1].effect])
        return (f"прямая связь совпадает с цепочкой {chain} "
                f"(срок {lag_sum}, коэффициент {coef_prod:.2f}) — это тот же "
                f"перенос, а не отдельный канал")
    return None


__all__ = ["Passthrough", "measure_edge", "explained_by_path",
           "SUSPICIOUS_ABOVE", "MIN_POINTS"]
