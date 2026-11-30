# -*- coding: utf-8 -*-
"""Сборка агентов под вопрос: модель переопределяет их природу.

Здесь происходит то, ради чего пакет и написан. Раньше агент был задан в коде:
«средний житель Бухары» — фиксированный набор атрибутов и одна формула
поведения. Теперь агент собирается под конкретный вопрос: модель говорит, ЧТО
это за сущность, какие силы к ней приложены, с какими коэффициентами и чего она
добивается. Одна и та же машина считает падение выдачи микрокредитов и падение
тела, потому что и то и другое — набор сил над семью числами.

Порядок попыток жёсткий, и он же — измеритель автономии:

1. **Заготовка.** Если похожий вопрос уже разбирался и прогон подтвердился,
   мир собирается из выученной заготовки мгновенно. Модель не зовётся вовсе.
2. **Модель.** Заготовки нет — собирает модель, из закрытого каталога сил.
3. **Своя эвристика.** Модели нет или она не справилась — план собирается по
   словам вопроса. Беднее, но работает и объясним.

Третий путь существует не «на всякий случай». Он опора: на нём платформа
работает в закрытом контуре без модели вообще, и по расстоянию между вторым и
третьим путём видно, что именно модель добавляет.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .catalog import catalog_prompt
from .heuristics import HeuristicStore, keywords
from .spec import (MAX_KINDS, MAX_RULES, MAX_STEPS, AgentSpec, MorphPlan,
                   RuleRef, WorldSpec, fields_prompt, validate_plan)

_SYSTEM = (
    "Ты собираешь модель мира под вопрос пользователя.\n"
    "Агент — это НЕ обязательно человек. Это может быть фирма, филиал, товар, "
    "поток заявок, физическая сила, поле, вещество — что угодно, чьё поведение "
    "описывается заданными полями и силами.\n"
    "Ты НЕ пишешь формул и НЕ считаешь. Ты выбираешь силы из каталога и "
    "назначаешь им коэффициенты.\n"
    "Верни JSON строго такого вида:\n"
    '{"agents":[{"label":"...","nature":"...","count":50,'
    '"state":{"level":100,"mass":1},"spread":{"level":20},'
    '"objective":"maximize_level",'
    '"rules":[{"primitive":"имя_из_каталога","params":{"...":1.0},'
    '"weight":1.0}]}],'
    '"world":{"steps":60,"seed":1,"center":0,"price":1,"shock":[0,0,1]},'
    '"readout":"level","note":"одна фраза, что именно моделируется"}\n'
    "Правила: видов агентов не больше {kinds}; сил у одного вида не больше "
    "{rules}; шагов не больше {steps}; имена сил и полей — ТОЛЬКО из списков "
    "ниже; коэффициенты — в границах, указанных у силы.\n"
    "Собирай минимальный мир, который отвечает на вопрос: лишний вид агентов "
    "не уточняет модель, а прячет причину."
).replace("{kinds}", str(MAX_KINDS)).replace("{rules}", str(MAX_RULES)) \
 .replace("{steps}", str(MAX_STEPS))


def _prompt(question: str, hints: str = "") -> str:
    parts = [f"Вопрос: {question}", "", "Каталог сил:", catalog_prompt(), "",
             fields_prompt()]
    if hints:
        parts += ["", "Что известно о данных:", hints]
    return "\n".join(parts)


# ==========================================================================
# Своя эвристика — платформа без модели
# ==========================================================================
#: слова вопроса → чем это моделируется. Список короткий намеренно: он не
#: заменяет модель, а даёт опору, с которой её вклад можно сравнить.
_MARKERS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("паден", "падае", "спад", "снижа", "сокращ", "умень"), "спад"),
    (("рост", "расте", "увели", "наращ", "поднят"), "рост"),
    (("цена", "ставк", "тариф", "процен", "стоим"), "цена"),
    (("клиен", "заёмщ", "заемщ", "покуп", "абоне", "польз"), "люди"),
    (("риск", "просро", "дефол", "потер", "убыт", "невоз"), "риск"),
    (("конкур", "рынок", "доля", "соперн"), "рынок"),
    (("запас", "склад", "ликви", "резер", "лимит"), "запас"),
)


def _tags(question: str) -> List[str]:
    stems = keywords(question, limit=32)
    text = " ".join(stems)
    out: List[str] = []
    for words, tag in _MARKERS:
        if any(w[:5] in text for w in words) and tag not in out:
            out.append(tag)
    return out


def default_plan(question: str, *, hints: str = "") -> MorphPlan:
    """Собрать мир по словам вопроса, без всякой модели.

    Это честный минимум: спрос, который реагирует на цену и подражает соседям,
    и нагрузка, которая копится от внешнего удара. Из такого мира не выйдет
    тонкого вывода, но выйдет проверяемый — и он всегда лучше отказа.
    """
    tags = _tags(question)
    plan = MorphPlan(question=question, by="эвристика платформы",
                     readout="level")
    plan.note = ("мир собран по словам вопроса: "
                 + (", ".join(tags) if tags else "общая постановка"))

    falling = "спад" in tags
    demand = AgentSpec(
        label="спрос", nature="те, кто приносит объём",
        count=60, state={"level": 100.0, "mass": 1.0, "stock": 100.0,
                         "activation": 0.3, "price": 1.0},
        spread={"level": 30.0},
        objective="maximize_level" if not falling else "survive",
        rules=[
            # Спад моделируется возвратом к новому, более низкому уровню, а НЕ
            # ростом с отрицательным темпом: у логистики с минусом устойчивая
            # точка — ноль, и такая опора всегда предсказывала бы вымирание
            # спроса. Прогноз «всё умрёт» звучит осторожно и является ложью.
            RuleRef("mean_reversion", {"rate": 0.05, "anchor": 55.0})
            if falling else
            RuleRef("logistic_growth", {"rate": 0.08, "capacity": 200.0}),
            RuleRef("price_response", {"elasticity": 1.2, "reference": 1.0}),
            RuleRef("imitate_neighbours", {"weight": 0.15}),
            RuleRef("inertia", {"damping": 0.25}),
        ])
    plan.agents.append(demand)

    if "риск" in tags or "запас" in tags:
        plan.agents.append(AgentSpec(
            label="нагрузка", nature="то, что копится и однажды срывается",
            count=40, state={"level": 10.0, "stock": 50.0, "mass": 1.0,
                             "stress": 0.0},
            spread={"stock": 20.0}, objective="minimize_stress",
            rules=[RuleRef("shock_absorb", {"share": 0.6, "relief": 0.08}),
                   RuleRef("threshold_cascade", {"threshold": 3.0, "jump": 1.0}),
                   RuleRef("budget_drain", {"cost": 0.6, "fixed": 0.1})]))

    if "рынок" in tags or "конкур" in " ".join(tags):
        plan.agents.append(AgentSpec(
            label="конкурент", nature="чужой объём, стягивающий рынок на себя",
            count=20, state={"level": 80.0, "mass": 1.2, "stock": 80.0},
            spread={"level": 25.0}, objective="maximize_level",
            rules=[RuleRef("diffuse_to_mean", {"rate": 0.12}),
                   RuleRef("logistic_growth", {"rate": 0.05, "capacity": 180.0})]))

    steps = 48
    shock = [0.0] * 12 + [1.0] * (steps - 12) if "риск" in tags else []
    plan.world = WorldSpec(steps=steps, seed=1, center=100.0, price=1.0,
                           shock=shock,
                           note="внешний удар включается с тринадцатого шага"
                                if shock else "внешних ударов нет")
    if hints:
        plan.note += f"; учтено про данные: {hints[:120]}"
    return plan


# ==========================================================================
# Главный вход
# ==========================================================================
def morph(question: str, *, session: Any = None,
          heuristics: Optional[HeuristicStore] = None, hints: str = "",
          allow_heuristic: bool = True) -> MorphPlan:
    """Собрать план под вопрос. Всегда возвращает план, никогда — исключение."""
    store = heuristics if heuristics is not None else HeuristicStore()

    if allow_heuristic:
        try:
            ready = store.match(question)
        except Exception:
            ready = None
        if ready is not None:
            plan = validate_plan(ready.plan, question, by="выученная заготовка")
            if plan.agents:
                plan.note = (plan.note or "") + \
                    f" (заготовка по прошлому вопросу: «{ready.question}»)"
                return plan

    if session is not None and getattr(session, "available", False):
        try:
            got = session.ask_json("morph:build", _SYSTEM,
                                   _prompt(question, hints),
                                   max_tokens=900, temperature=0.3)
        except Exception as e:
            # Обещание «всегда возвращает план» должно выполняться и тогда,
            # когда модель падает целиком, а не отвечает плохо. Иначе сборка
            # мира — единственный шаг контура, который умеет уронить разбор.
            fallback = default_plan(question, hints=hints)
            fallback.note += f"; модель сорвалась ({type(e).__name__})"
            return fallback
        if got.ok and got.data:
            plan = validate_plan(got.data, question, by="локальная модель")
            if plan.agents:
                return plan
            plan_note = "; ".join(plan.warnings[:3])
            fallback = default_plan(question, hints=hints)
            fallback.warnings = list(plan.warnings)
            fallback.note += (f"; модель собрала мир, который не считается "
                              f"({plan_note}) — взята своя эвристика")
            return fallback
        fallback = default_plan(question, hints=hints)
        fallback.note += f"; модель не ответила ({got.note})"
        return fallback

    return default_plan(question, hints=hints)


def plan_from_dict(raw: Dict[str, Any], question: str = "") -> MorphPlan:
    """Собрать план из готового словаря (заготовка, файл, тест)."""
    return validate_plan(raw, question, by="готовый план")


__all__ = ["morph", "default_plan", "plan_from_dict", "keywords"]
