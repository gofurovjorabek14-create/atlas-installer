# -*- coding: utf-8 -*-
"""Опережает ли сигнал официальную статистику — и на сколько. Измерение.

==========================================================================
ПОЧЕМУ ЭТО ГЛАВНЫЙ МОДУЛЬ КОНТУРА
==========================================================================

«Фрахтовые ставки опережают статистику производства» — это гипотеза, а не
свойство. Пока опережение не измерено на конкретной паре рядов, конкретной
географии и конкретном отрезке времени, оно остаётся чужим утверждением, и
строить на нём раннее предупреждение значит строить на слухе.

Здесь опережение считается: ряд-кандидат сдвигается относительно опорного на
разное число шагов, и на каждом сдвиге меряется связь. Побеждает сдвиг с
наибольшей связью — он и есть измеренное опережение.

==========================================================================
ЧЕГО ЗДЕСЬ НАМЕРЕННО НЕТ
==========================================================================

**Нет вывода «связь есть» при малом числе наблюдений.** На восьми точках
можно получить корреляцию 0,9 из чистого шума — и это будет выглядеть как
открытие. Ниже :data:`MIN_OBSERVATIONS` модуль отвечает «проверить не на чем»
и не называет числа: показанная корреляция запоминается, а оговорка про объём
выборки — нет.

**Нет выбора лучшего сдвига без поправки на перебор.** Перебирая двенадцать
сдвигов, лучший из них найдётся всегда — даже между независимыми рядами.
Поэтому кандидат обязан дать ВЫРАЖЕННЫЙ ПИК: обойти типичный уровень связи по
всем сдвигам (:data:`MIN_MARGIN`). У настоящего опережения кривая связи имеет
пик; у рядов, похожих на всём протяжении, она ровная — и перевеса не даёт.

**Нет утверждения о причине.** Совпадение колебаний — не причина. Модуль
отвечает на вопрос «на сколько шагов раньше движется» и молчит про «почему»:
причинность здесь не проверяется и не заявляется.

**Нет заглядывания вперёд.** Ряды приходят уже сведёнными на шкалу
«как было известно» (:mod:`iki.signals.timeline`). Если сводить их по периоду
отчёта, опережение получится у любого запоздалого ряда — просто потому, что
его значение приписано прошлому, а известно стало позже.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: меньше этого числа совпавших точек — не считаем вовсе. Двенадцать месячных
#: наблюдений это всего год: на меньшем отрезке сезонность неотличима от
#: тренда, а корреляция — от совпадения.
MIN_OBSERVATIONS = 12

#: насколько пик связи обязан обойти ТИПИЧНЫЙ уровень по всем сдвигам.
#: Именно медиану: сравнение с соседом или с «лучшим из далёких» отвергало
#: подложенное опережение — у гладкого ряда связь спадает медленно, и оба этих
#: ориентира оказываются почти на уровне пика.
MIN_MARGIN = 0.10

#: слабее этого связь не называется связью, каким бы ни был перевес
MIN_CORRELATION = 0.35

#: с какой вероятностью случайного совпадения ещё соглашаемся. Делится на
#: число проверенных сдвигов: перебирая тринадцать вариантов, «редкое» событие
#: получаешь в тринадцать раз чаще, и без этой поправки шум проходит.
ALPHA = 0.05


def _p_value(r: float, n: int) -> float:
    """Вероятность получить такую связь случайно, при n наблюдениях.

    Преобразование Фишера: ``atanh(r) * sqrt(n-3)`` ведёт себя как стандартная
    нормальная величина. Считается своими силами — внешних библиотек в
    платформе нет, а :mod:`math` даёт функцию ошибок, через которую нормальное
    распределение выражается точно.
    """
    if n < 5 or abs(r) >= 1.0:
        return 0.0 if abs(r) >= 1.0 else 1.0
    z = math.atanh(abs(r)) * math.sqrt(n - 3)
    # двусторонняя вероятность
    return 2.0 * (1.0 - 0.5 * (1.0 + math.erf(z / math.sqrt(2.0))))


@dataclass
class LeadResult:
    """Измеренное опережение одной пары рядов."""

    candidate: str
    reference: str
    #: на сколько шагов сетки кандидат идёт РАНЬШЕ опорного. Ноль — движутся
    #: вместе, отрицательное — кандидат запаздывает
    lead_steps: Optional[int] = None
    correlation: Optional[float] = None
    n_observations: int = 0
    margin: Optional[float] = None
    #: вероятность получить такую связь случайно, с поправкой на перебор
    p_value: Optional[float] = None
    #: ``измерено`` | ``не подтвердилось`` | ``проверить не на чем``
    verdict: str = "проверить не на чем"
    note: str = ""
    #: связь на каждом проверенном сдвиге — чтобы вывод можно было переиграть
    by_shift: Dict[int, float] = field(default_factory=dict)

    @property
    def leads(self) -> bool:
        """Опережает ли на самом деле."""
        return self.verdict == "измерено" and (self.lead_steps or 0) > 0

    def to_dict(self) -> Dict[str, Any]:
        return {"кандидат": self.candidate, "опорный": self.reference,
                "опережение, шагов": self.lead_steps,
                "связь": (round(self.correlation, 3)
                          if self.correlation is not None else None),
                "наблюдений": self.n_observations,
                "перевес": (round(self.margin, 3)
                            if self.margin is not None else None),
                "вероятность случайности": (round(self.p_value, 4)
                                            if self.p_value is not None else None),
                "вывод": self.verdict, "примечание": self.note}


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Связь двух рядов. ``None``, если считать нечего.

    Постоянный ряд — не «связь ноль», а отсутствие ответа: у него нет
    колебаний, с которыми можно было бы что-то сопоставить.
    """
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / math.sqrt(sxx * syy)


def _changes(values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """Перейти к изменениям вместо уровней.

    Два растущих ряда коррелируют почти всегда — оба растут. Такая корреляция
    говорит только о наличии тренда и ничего о связи. Опережение ищется по
    изменениям: движется ли один раньше другого.
    """
    out: List[Optional[float]] = [None]
    for i in range(1, len(values)):
        a, b = values[i - 1], values[i]
        out.append(None if a is None or b is None else b - a)
    return out


def measure(candidate: Sequence[Optional[float]],
            reference: Sequence[Optional[float]],
            *, candidate_name: str = "кандидат",
            reference_name: str = "опорный",
            max_shift: int = 6) -> LeadResult:
    """Измерить опережение кандидата над опорным рядом.

    Оба ряда должны быть уже сведены на ОДНУ сетку функцией
    :func:`iki.signals.timeline.align` — то есть отражать то, что было
    известно в каждом узле.

    Args:
        candidate: значения ряда-кандидата по узлам сетки.
        reference: значения опорного ряда по тем же узлам.
        candidate_name: имя для отчёта.
        reference_name: имя для отчёта.
        max_shift: до скольких шагов проверять сдвиг в обе стороны.

    Returns:
        :class:`LeadResult`. Вывод «проверить не на чем» — законный исход, а
        не сбой: он означает ровно то, что написано.
    """
    res = LeadResult(candidate=candidate_name, reference=reference_name)
    if len(candidate) != len(reference):
        res.note = "ряды разной длины — сведите их на одну сетку"
        return res

    cand = _changes(candidate)
    ref = _changes(reference)

    best_shift: Optional[int] = None
    best_corr = 0.0
    scores: Dict[int, float] = {}

    for shift in range(-max_shift, max_shift + 1):
        xs: List[float] = []
        ys: List[float] = []
        for i in range(len(ref)):
            j = i - shift            # кандидат опережает => смотрим его раньше
            if j < 0 or j >= len(cand):
                continue
            a, b = cand[j], ref[i]
            if a is None or b is None:
                continue
            xs.append(a)
            ys.append(b)
        if len(xs) < MIN_OBSERVATIONS:
            continue
        c = _pearson(xs, ys)
        if c is None:
            continue
        scores[shift] = c
        if abs(c) > abs(best_corr):
            best_corr, best_shift = c, shift
            res.n_observations = len(xs)

    res.by_shift = {k: round(v, 4) for k, v in scores.items()}

    if best_shift is None:
        res.note = (f"совпавших наблюдений меньше {MIN_OBSERVATIONS} ни на "
                    f"одном сдвиге — на таком объёме связь неотличима от "
                    f"совпадения")
        return res

    # Перевес считается над ФОНОМ — типичным уровнем связи по всем сдвигам.
    #
    # Ни сосед, ни «лучший из далёких» на эту роль не годятся, и оба были
    # проверены на подложенном опережении в три шага. Сосед давал 0,954 против
    # 0,957 — сравнение с ним отвергает именно то, что ищем. Лучший из далёких
    # давал 0,884: у гладкого ряда связь спадает медленно во все стороны, и
    # «далёкий» всё ещё близок.
    #
    # Медиана устойчива к обоим случаям. У настоящего опережения кривая связи
    # имеет ВЫРАЖЕННЫЙ пик — он и обходит типичный уровень. У похожих на всём
    # протяжении рядов кривая ровная, медиана рядом с максимумом, и перевеса
    # нет.
    levels = sorted(abs(v) for v in scores.values())
    background = levels[len(levels) // 2] if levels else 0.0
    res.margin = abs(best_corr) - background
    res.correlation = best_corr
    res.lead_steps = best_shift

    if abs(best_corr) < MIN_CORRELATION:
        res.verdict = "не подтвердилось"
        res.note = (f"сильнейшая связь {best_corr:+.2f} слабее порога "
                    f"{MIN_CORRELATION} — движения рядов не совпадают")
        return res

    # Поправка на перебор. Проверив k сдвигов, мы k раз бросали монету: то,
    # что случается в одном случае из двадцати, при тринадцати попытках
    # случается почти наверняка. Без этой проверки чистый шум давал связь
    # -0.35 на шестом сдвиге и проходил как «измеренное опережение».
    k = max(1, len(scores))
    p = _p_value(best_corr, res.n_observations)
    res.p_value = p
    if p > ALPHA / k:
        res.verdict = "не подтвердилось"
        res.note = (f"связь {best_corr:+.2f} по {res.n_observations} "
                    f"наблюдениям при {k} проверенных сдвигах объясняется "
                    f"случайностью (вероятность {p:.3f} при допустимой "
                    f"{ALPHA / k:.4f})")
        return res
    if res.margin < MIN_MARGIN:
        res.verdict = "не подтвердилось"
        res.note = (f"лучший сдвиг обходит типичный уровень всего на "
                    f"{res.margin:.2f} — связь держится на всех сдвигах "
                    f"одинаково, выраженного опережения в этом нет")
        return res

    res.verdict = "измерено"
    if best_shift > 0:
        res.note = (f"кандидат движется на {best_shift} шаг(ов) раньше, связь "
                    f"{best_corr:+.2f} по {res.n_observations} наблюдениям")
    elif best_shift == 0:
        res.note = (f"движутся вместе, опережения нет: связь {best_corr:+.2f}")
    else:
        res.note = (f"кандидат ЗАПАЗДЫВАЕТ на {abs(best_shift)} шаг(ов) — "
                    f"ранним предупреждением служить не может")
    return res


def rank(candidates: Dict[str, Sequence[Optional[float]]],
         reference: Sequence[Optional[float]], *,
         reference_name: str = "опорный",
         max_shift: int = 6) -> List[LeadResult]:
    """Измерить все кандидаты против одного опорного ряда.

    Возвращает сначала подтверждённо опережающие — по величине опережения, а
    при равном опережении по силе связи. Неподтверждённые не выбрасываются:
    отрицательный результат тоже результат, и без него список выглядел бы
    убедительнее, чем есть.
    """
    out = [measure(v, reference, candidate_name=k,
                   reference_name=reference_name, max_shift=max_shift)
           for k, v in candidates.items()]
    out.sort(key=lambda r: (r.leads, r.lead_steps or 0,
                            abs(r.correlation or 0.0)), reverse=True)
    return out


__all__ = ["LeadResult", "measure", "rank", "MIN_OBSERVATIONS",
           "MIN_MARGIN", "MIN_CORRELATION", "ALPHA"]
