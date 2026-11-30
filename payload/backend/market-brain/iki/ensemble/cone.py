# -*- coding: utf-8 -*-
"""Конус сценариев: три траектории и вероятность каждой. Считаная, не назначенная.

==========================================================================
ПОЧЕМУ ВЕРОЯТНОСТЬ ЕСТЬ У ПОЛОСЫ, А НЕ У ЛИНИИ
==========================================================================

Вероятность того, что цена пройдёт в точности по нарисованной кривой, равна
нулю. Всегда. Поэтому «базовый сценарий с вероятностью 60%» — фраза, которая
либо ничего не значит, либо означает что-то другое.

Здесь она означает конкретное: доля прогонов, попавших в ПОЛОСУ вокруг этой
траектории. Полосы объявлены и не пересекаются:

* **пессимистичный** — 20% худших исходов;
* **базовый** — середина, 60%;
* **оптимистичный** — 20% лучших.

Сумма ровно 100%, потому что каждый прогон попадает ровно в одну полосу. Сама
траектория внутри полосы — это медиана прогонов этой полосы, то есть путь, от
которого прогоны полосы отклоняются в обе стороны примерно поровну.

**Доли 20/60/20 — цель, а не гарантия, и это принципиально.** Когда у исхода
есть скопление (во множестве прогонов шок не дошёл, и цена не сдвинулась
вовсе), граница полосы попадает внутрь этого скопления. Разнести одинаковые
исходы по разным полосам нельзя: одно и то же будущее не может быть
одновременно базовым и пессимистичным. Поэтому одинаковые уходят в одну
полосу целиком, и фактические доли отклоняются от целевых. Отчёт показывает
ФАКТИЧЕСКУЮ долю — то есть говорит правду о распределении вместо красивых
круглых чисел.

==========================================================================
ЧТО ЭТА ВЕРОЯТНОСТЬ ЗНАЧИТ, А ЧТО НЕТ
==========================================================================

Это вероятность ВНУТРИ МОДЕЛИ при объявленных допущениях о шоках
(:mod:`iki.ensemble.shocks`). Она не становится вероятностью события в мире
оттого, что прогонов было много: число прогонов уменьшает ошибку выборки, а не
ошибку допущений.

Чтобы вероятность стала утверждением о мире, нужен замкнутый круг
«спрогнозировали → дождались → сверили» на реальных исходах. Пока пар
прогноз-факт нет, отчёт говорит об этом прямо и в тех же словах, а не мелким
шрифтом: цифра без этой оговорки читается как знание о будущем, а является
знанием о собственных допущениях.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .montecarlo import EnsembleResult, _quantile

#: границы полос. Меняются вместе с подписями в отчёте — иначе «нижние 20%»
#: перестанут соответствовать тому, что посчитано.
PESSIMISTIC_UPTO = 0.20
OPTIMISTIC_FROM = 0.80

#: Куда «хуже» — вверх или вниз. Значение по умолчанию: ВВЕРХ хуже.
#:
#: Это не мелочь оформления. Первый прогон помечал рост цены на 18%
#: «оптимистичным» просто потому, что это верхний квантиль, — и отчёт выглядел
#: безупречно, будучи перевёрнутым. Для того, у кого растут издержки, верхний
#: исход и есть худший.
#:
#: Обратный случай существует (выручка продавца, где выше — лучше), поэтому
#: направление объявляется параметром, а не зашито. Подразумевать его нельзя:
#: подразумеваемое направление однажды окажется чужим.
HIGHER_IS_WORSE = True


@dataclass
class Scenario:
    """Одна из трёх траекторий с посчитанной вероятностью своей полосы."""

    name: str
    probability: float
    #: изменение к концу горизонта, в долях
    final_change: float
    #: сама траектория (медиана полосы), значениями по шагам
    path: List[float] = field(default_factory=list)
    #: границы полосы по финальному исходу
    band: Tuple[float, float] = (0.0, 0.0)
    n_paths: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {"сценарий": self.name,
                "вероятность": round(self.probability, 4),
                "изменение к концу": round(self.final_change, 4),
                "полоса исходов": [round(self.band[0], 4),
                                   round(self.band[1], 4)],
                "прогонов в полосе": self.n_paths,
                "траектория": [round(v, 4) for v in self.path]}


@dataclass
class Cone:
    """Конус целиком: три сценария плюс всё, что нужно, чтобы им верить."""

    scenarios: List[Scenario] = field(default_factory=list)
    n_paths: int = 0
    converged: bool = False
    steps: int = 0
    demand_bands: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    #: вероятность, что спрос упадёт сильнее заданного порога
    crisis_probability: Optional[float] = None
    crisis_threshold: Optional[float] = None
    caveat: str = ""
    #: Чьи данные легли в популяцию. Пусто — не сказано, и это тоже ответ.
    #: Заведено по итогам аудита (дефект контуры-046): конус считался по
    #: СИНТЕТИЧЕСКОЙ популяции с зашитым зерном, ни одна выгрузка клиента в
    #: расчёт не входила, и на двух разных установках числа совпадали до
    #: разряда. Оговорка про «вероятности внутри модели» этого не покрывает:
    #: её читают как «модель ВАШЕГО бизнеса».
    источник_данных: str = ""
    #: Построен ли конус на выгрузках клиента. ``False`` — модельная
    #: популяция; на экран это обязано выходить рядом с числами.
    по_данным_клиента: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {"сценарии": [s.to_dict() for s in self.scenarios],
                "прогонов": self.n_paths, "сошлось": self.converged,
                "шагов": self.steps,
                "вероятность обвала спроса": (
                    round(self.crisis_probability, 4)
                    if self.crisis_probability is not None else None),
                "порог обвала": self.crisis_threshold,
                "оговорка": self.caveat,
                "источник_данных": self.источник_данных,
                "по_данным_клиента": self.по_данным_клиента}

    def text(self) -> str:
        """Конус словами. Оговорка идёт вместе с цифрами, а не после них."""
        if not self.scenarios:
            return "Конус не построен: прогонов нет."
        parts = []
        for s in self.scenarios:
            parts.append(f"{s.name}: {s.final_change * 100:+.1f}% "
                         f"(вероятность {s.probability * 100:.0f}%)")
        head = "; ".join(parts)
        tail = ""
        if self.crisis_probability is not None:
            tail = (f" Вероятность падения спроса сильнее "
                    f"{abs(self.crisis_threshold or 0) * 100:.0f}% — "
                    f"{self.crisis_probability * 100:.0f}%.")
        # Чьи это данные — говорится ПЕРЕД числами, а не после них. Читатель
        # решает, стоит ли верить числу, до того как его запомнит.
        шапка = (f"{self.источник_данных} " if self.источник_данных else "")
        return (f"{шапка}За {self.steps} шаг(ов) по {self.n_paths} прогонам — "
                f"{head}.{tail} {self.caveat}")


def _median_path(paths: Sequence[Sequence[float]]) -> List[float]:
    """Медианная траектория полосы: по каждому шагу медиана значений.

    Не «средний прогон» и не один выбранный: усреднение по шагам даёт путь, от
    которого прогоны полосы отклоняются в обе стороны примерно поровну, и он
    устойчив к отдельному выбросу.
    """
    if not paths:
        return []
    length = min(len(p) for p in paths)
    out: List[float] = []
    for i in range(length):
        column = sorted(p[i] for p in paths)
        out.append(_quantile(column, 0.5))
    return out


def build(result: EnsembleResult, *, crisis_threshold: float = -0.20,
          have_real_outcomes: bool = False,
          higher_is_worse: bool = HIGHER_IS_WORSE,
          источник_данных: str = "",
          по_данным_клиента: bool = False) -> Cone:
    """Свернуть ансамбль в три сценария с вероятностями.

    Args:
        result: итог прогона :func:`iki.ensemble.montecarlo.run`.
        crisis_threshold: падение спроса, начиная с которого считаем обвалом.
        higher_is_worse: верхний исход — худший. Верно для издержек и цен
            закупки; для выручки продавца задайте ``False``. Подразумевать
            нельзя: перевёрнутый ярлык делает безупречный на вид отчёт
            неверным целиком.
        have_real_outcomes: замкнут ли круг «прогноз → факт» на реальных
            исходах. От этого зависит формулировка оговорки, и подставлять
            сюда ``True`` без настоящих пар нельзя: это единственное место,
            где вероятность превращается из модельной в проверенную.
        источник_данных: чьи данные легли в популяцию — фразой, которая
            уйдёт на экран ПЕРЕД числами.
        по_данным_клиента: построен ли конус на выгрузках клиента.

    Returns:
        :class:`Cone` с тремя сценариями. Полосы не пересекаются, сумма
        вероятностей — единица.
    """
    cone = Cone(n_paths=result.n_paths, converged=result.converged,
                steps=result.steps, источник_данных=источник_данных,
                по_данным_клиента=по_данным_клиента)
    changes = result.price_changes
    if not changes:
        cone.caveat = "прогонов нет — считать нечего"
        return cone

    ordered = sorted(changes)
    lo_edge = _quantile(ordered, PESSIMISTIC_UPTO)
    hi_edge = _quantile(ordered, OPTIMISTIC_FROM)

    # Каждый прогон попадает РОВНО в одну полосу: границы полуоткрыты.
    # Иначе прогон на самой границе учёлся бы дважды, и сумма вероятностей
    # перевалила бы за единицу — мелочь, которая мгновенно разрушает доверие
    # ко всему отчёту.
    low_name = "пессимистичный" if not higher_is_worse else "оптимистичный"
    high_name = "оптимистичный" if not higher_is_worse else "пессимистичный"

    buckets: Dict[str, List[int]] = {low_name: [], "базовый": [],
                                     high_name: []}
    for i, v in enumerate(changes):
        if v <= lo_edge:
            buckets[low_name].append(i)
        elif v >= hi_edge:
            buckets[high_name].append(i)
        else:
            buckets["базовый"].append(i)

    total = len(changes)
    order = ("пессимистичный", "базовый", "оптимистичный")

    for name in order:
        idx = buckets[name]
        if not idx:
            continue
        vals = sorted(changes[i] for i in idx)
        paths = [result.price_paths[i] for i in idx
                 if i < len(result.price_paths)]
        # Полоса показывается ФАКТИЧЕСКИМ размахом того, что в неё попало, а
        # не квантильными границами. Границы — замкнутые интервалы с общими
        # концами, и при скоплении исходов на границе один и тот же результат
        # читался по ним как принадлежащий двум полосам сразу. Распределение
        # при этом было верным — врал только отчёт, что хуже: проверяющий
        # сверяет именно его.
        cone.scenarios.append(Scenario(
            name=name,
            probability=len(idx) / total,
            final_change=_quantile(vals, 0.5),
            path=_median_path(paths),
            band=(vals[0], vals[-1]),
            n_paths=len(idx)))

    # Обвал спроса — отдельный вопрос, не выводимый из полос цены: цена может
    # почти не двинуться, а спрос обвалиться, если много потребителей стояло
    # у самого порога.
    if result.demand_changes:
        cone.crisis_threshold = crisis_threshold
        cone.crisis_probability = (
            sum(1 for d in result.demand_changes if d <= crisis_threshold)
            / len(result.demand_changes))

    if have_real_outcomes:
        cone.caveat = ("Вероятности проверены на реальных исходах: см. леджер "
                       "прогноз-факт.")
    else:
        cone.caveat = ("Это вероятности ВНУТРИ модели при заявленных "
                       "допущениях о шоках, а не вероятности событий в мире. "
                       "Реальных исходов, на которых их можно было бы "
                       "проверить, пока нет — и число прогонов этого не "
                       "заменяет.")
    return cone


def probability_of(result: EnsembleResult, *, price_above: Optional[float] = None,
                   demand_below: Optional[float] = None) -> Optional[float]:
    """Вероятность конкретного условия — доля прогонов, где оно выполнилось.

    Прямой ответ на вопрос «а какова вероятность, что цена вырастет больше чем
    на 15%»: считается по тому же ансамблю, без отдельных допущений.
    """
    if price_above is not None and result.price_changes:
        return (sum(1 for v in result.price_changes if v > price_above)
                / len(result.price_changes))
    if demand_below is not None and result.demand_changes:
        return (sum(1 for v in result.demand_changes if v < demand_below)
                / len(result.demand_changes))
    return None


__all__ = ["Scenario", "Cone", "build", "probability_of",
           "PESSIMISTIC_UPTO", "OPTIMISTIC_FROM", "HIGHER_IS_WORSE"]
