# -*- coding: utf-8 -*-
"""Кто составляет план разбора: модель или движок.

Модели уходит МЕНЮ операций и СВОДКА о данных — сколько строк, есть ли даты,
есть ли колонка исхода, сколько разрезов. Ни одной строки данных, ни одного
имени колонки клиента. Чтобы решить «сначала динамика, потом разрезы», знать,
кого как зовут, не требуется — это то же правило, что в
:mod:`iki.symbolic.proposer`, применённое на уровень выше.

Запасной план существует не «на случай отказа». Он существует, чтобы
измерять пользу модели: если её план не лучше собранного по правилам, значит
на этом вопросе она не нужна, и разбор идёт без неё. Контур, у которого нет
способа обойтись без модели, не может и оценить, что она даёт.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .catalog import BY_KEY, available, menu_for_model
from .spec import MAX_STEPS, Plan, PlanError, Step, parse

_SYSTEM = (
    "Ты планируешь АНАЛИТИЧЕСКИЙ РАЗБОР, а не отвечаешь на вопрос. Ответ "
    "посчитает движок; твоё дело — сказать, ЧТО и в каком порядке считать. "
    "Правила: (1) выбирай шаги ТОЛЬКО из меню, дословно по ключу — шага не из "
    "меню платформа выполнить не может и отвергнет весь план; (2) не ставь "
    "шаг, требования которого не выполнены; (3) не повторяй шаг дважды; "
    "(4) не более "
    + str(MAX_STEPS) +
    " шагов, короче — лучше; (5) порядок имеет значение: то, что уточняет "
    "находку, идёт после неё. Отдельно перечисли, каких ДАННЫХ не хватает, "
    "чтобы ответить точнее — это не шаги, а пожелания к выгрузке клиента. "
    "Верни СТРОГИЙ JSON: {\"шаги\": [{\"шаг\": \"ключ\", \"зачем\": \"одна "
    "фраза\"}], \"не хватает данных\": [\"...\"]}"
)

#: порядок, в котором шаги осмысленны по умолчанию. Не «правильный» порядок на
#: все случаи — просто тот, в котором разбор читается как рассуждение: сначала
#: что есть, потом что из этого следует, потом что делать.
_NATURAL = ("shape", "dynamics", "findings", "explain_away", "entities",
            "speed", "domain", "macro", "mechanisms", "precedent",
            "hypotheses", "formula", "levers", "impact")


def baseline(facts: Dict[str, Any], *, budget: int = 6) -> Plan:
    """План без модели: всё возможное, в естественном порядке, до предела.

    Тяжёлые шаги берутся в последнюю очередь: без модели неизвестно, какой из
    них окупится, и тратить на них бюджет раньше лёгких незачем.
    """
    can = set(available(facts))
    light = [k for k in _NATURAL if k in can and not BY_KEY[k].heavy]
    heavy = [k for k in _NATURAL if k in can and BY_KEY[k].heavy]
    keys = (light + heavy)[:max(1, min(budget, MAX_STEPS))]
    # Обрезка по бюджету могла отсечь шаг, от которого зависит оставшийся:
    # тогда план не прошёл бы собственную проверку. Уточняющий шаг без своего
    # предшественника просто выбрасывается — уточнять ему нечего.
    kept: List[str] = []
    for k in keys:
        if all(a in kept for a in BY_KEY[k].after):
            kept.append(k)
    keys = kept
    return Plan(steps=[Step(key=k, why=BY_KEY[k].about) for k in keys],
                author="движок",
                note="план собран по правилам: всё, что возможно на этих "
                     "данных, в естественном порядке")


def _facts_for_model(facts: Dict[str, Any]) -> Dict[str, Any]:
    """Сводка о данных для модели. Без имён колонок и без строк."""
    return {
        "строк": int(facts.get("n_rows") or 0),
        "есть даты": bool(facts.get("dates")),
        "есть колонка исхода": bool(facts.get("outcome")),
        "есть денежная величина": bool(facts.get("money")),
        "разрезов": int(facts.get("n_dimensions") or 0),
        "есть каталог областей": bool(facts.get("catalog")),
        "есть исторический архив": bool(facts.get("archive")),
    }


def propose(question: str, facts: Dict[str, Any], *,
            session: Any = None) -> Plan:
    """Спросить план у модели. Не вышло — вернуть запасной.

    Args:
        question: вопрос клиента, как он задан.
        facts: что есть в наличии.
        session: :class:`iki.llm.session.LocalSession` или ``None``.

    Returns:
        План. Поле ``author`` показывает, кто его составил на самом деле.
    """
    fallback = baseline(facts)
    from .. import config
    if not config.hypotheses_default():
        return fallback

    can = available(facts)
    if not can:
        return fallback

    try:
        if session is None:
            from ..llm.session import Budget, LocalSession
            session = LocalSession(budget=Budget(max_calls=2, max_seconds=90.0),
                                   temperature=0.2)
        if not getattr(session, "available", False):
            return fallback
        usr = json.dumps({
            "вопрос": question,
            "меню": [m for m in menu_for_model() if m["шаг"] in can],
            "про данные": _facts_for_model(facts),
        }, ensure_ascii=False)
        got = session.ask_json("plan:analysis", _SYSTEM, usr,
                               max_tokens=700, temperature=0.2)
    except Exception:                                   # noqa: BLE001
        return fallback
    if not getattr(got, "ok", False) or not getattr(got, "data", None):
        return fallback

    try:
        plan = parse(got.data, facts, author="модель")
    except PlanError as e:
        # Отвергнутый план — не сбой, а измерение: модель предложила то, чего
        # платформа не умеет. Записываем причину и работаем по своему плану.
        fallback.note += f"; план модели отвергнут ({e})"
        return fallback
    if not plan.note:
        plan.note = "метод предложен моделью, каждый шаг посчитан движком"
    return plan


__all__ = ["propose", "baseline"]
