# -*- coding: utf-8 -*-
"""Роутер вопросов: симуляция | рассуждение | честный отказ.

Детерминированный движок Iki отвечает на ОДИН вид вопроса: «какая доля населения
примет продукт X при условиях Y». На всё остальное раньше молча подставлялся
«потребкредит» и выдавался уверенный, но не относящийся к делу кредитный отчёт
(и вечная «рассрочка» из захардкоженного списка гипотез).

Здесь это разведено честно:

* **simulate** — вопрос ложится на моделируемый продукт/решение → идёт в движок;
* **open** — открытый вопрос вне движка → либо Claude даёт РЕАЛЬНЫЙ разбор
  (когда есть ключ на ПК владельца), либо честный ответ «это не вопрос-симуляция,
  вот что я умею». Никаких выдуманных отчётов.

«Разум на входе, детерминированное ядро» (см. память проекта): Claude — только на
нечётком крае интерпретации/рассуждения; счёт остаётся за движком.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional


def _can_analyze() -> Dict[str, Any]:
    """Что движок РЕАЛЬНО умеет — для честного ответа «вот что могу»."""
    from .engine.products import list_products
    from .intake.scenario_spec import DECISION_TYPES
    return {
        "products": list_products(),
        "decision_types": [d for d in DECISION_TYPES if d != "unknown"],
        "question_form": "какая доля населения примет продукт/цену/условие "
                         "(и как ответит рынок): это симулятор принятия, не "
                         "универсальный ассистент",
    }


def _reasoning_available(analyst: Any) -> bool:
    """Есть ли ВНЕШНИЙ рассуждающий слой. Всегда ``False``: его в Атласе нет."""
    return False


def route_question(decision: str, geo: str, explicit_product: bool) -> Dict[str, Any]:
    """Классифицировать вопрос: 'simulate' (в движок) или 'open' (вне движка).

    Вопрос считается СИМУЛЯЦИЕЙ, если он за что-то «цепляется»: распознан продукт,
    ЛИБО распознан тип решения/рычаг, ЛИБО пользователь ЯВНО выбрал продукт в форме
    (уважаем его выбор — не гейтим). Иначе — открытый вопрос.
    """
    from .intake.a1_parse import parse_query
    from .intake.resolver import resolve_scenario

    pq = parse_query(decision)
    spec = resolve_scenario(decision, geo=geo, product=None)
    has_product = bool(pq.product_hint) or explicit_product
    has_decision = spec.decision_type != "unknown" or bool(spec.levers)

    if has_product or has_decision:
        # Предпочитаем РАСПОЗНАННЫЙ продукт. Дефолт резолвера сюда попадать не
        # должен: он неотличим от распознавания, перебивает продукт отрасли
        # клиента и потом честно рапортует «продукт скорректирован по тексту
        # запроса: consumer_credit» — по тексту, где о кредитах не было ни
        # слова. Нет распознанного — отдаём None, и вызывающий берёт продукт
        # ЭТОГО клиента (см. reasoning.product_for_client).
        from .reasoning import DEFAULT_PRODUCT
        product = pq.product_hint or (
            spec.product if spec.product and spec.product != DEFAULT_PRODUCT
            else None)
        return {"route": "simulate", "product": product, "spec": spec, "pq": pq}
    return {"route": "open", "product": None, "spec": spec, "pq": pq}


def _news_context(decision: str, geo: str) -> List[str]:
    """Пара свежих заголовков по теме вопроса — заземлить рассуждение (best-effort)."""
    try:
        from .autoscan import (live_external_provider, _client_supergroup,
                               _resolve_priorities)
        pri = _resolve_priorities([{"q": decision}],
                                  _client_supergroup()) or ["макрорынок"]
        # гео сюда доходило, но в провайдер не передавалось — и модель, которой
        # эти заголовки дают как опору, заземлялась на чужом рынке: на вопрос
        # про запуск продукта в Ташкенте в ответ приезжал «рынок оборудования
        # для производства чипов». Опора должна быть с рынка клиента.
        items = live_external_provider(pri[:1], geo=geo) or []
        return [str(i.get("headline", "")) for i in items[:6] if i.get("headline")]
    except Exception:
        return []


def open_answer(decision: str, geo: str, pq: Any, spec: Any,
                *, analyst: Any = None) -> Dict[str, Any]:
    """Ответ на открытый вопрос: Claude-разбор (если есть ключ) или честный отказ."""
    from .analyst.factory import get_analyst
    analyst = analyst if analyst is not None else get_analyst()
    can = _can_analyze()
    understood = {"intent": pq.intent, "confidence": round(pq.confidence, 3),
                  "geo": pq.geo_hint or geo}
    clarifying = spec.clarifying_question or (
        pq.clarifications[0] if pq.clarifications else None)

    local = _local_open(decision, geo, understood, spec.unmodeled, can)
    if local is not None:
        return local

    # локальной модели на машине нет — честно, без выдуманного отчёта
    return {
        "mode": "outside_scope",
        "recommendation": "outside_scope",
        "summary": (
            f"«{decision}» — это не вопрос-симуляция принятия продукта, а открытый "
            f"вопрос. Мой детерминированный движок считает, какая доля населения "
            f"примет конкретный продукт/цену/условие — и на это отвечает честно. "
            f"Открытый стратегический разбор даёт локальная языковая модель, "
            f"которая работает на этом же компьютере: положите файл модели в "
            f"поставку: backend, market-brain, models. "
            f"Я НЕ буду выдавать выдуманный отчёт вместо ответа."),
        "understood": understood,
        "clarifying_question": clarifying,
        "unmodeled": list(spec.unmodeled),
        "can_analyze": can,
        "reasoning_enabled": False,
    }


_OPEN_SYSTEM = (
    "Ты — аналитический слой платформы Iki. Тебе дают ОТКРЫТЫЙ стратегический "
    "вопрос, который детерминированный движок принятия продукта посчитать не может. "
    "Дай ЧЕСТНЫЙ, конкретный разбор и рекомендации, а не воду. Правила: "
    "(1) это РАССУЖДЕНИЕ на твоих знаниях и переданных новостях, НЕ симуляция — так "
    "и помечай; (2) не выдумывай точные числа как факт — если оцениваешь, помечай "
    "как оценку; (3) рекомендации — конкретные шаги, не лозунги; (4) отдельно "
    "назови риски и то, что остаётся неизвестным. Верни СТРОГИЙ JSON с ключами: "
    "situation (строка), key_drivers (массив строк), recommendations (массив строк), "
    "risks (массив строк), unknowns (массив строк)."
)


def _local_open(decision: str, geo: str, understood: Dict[str, Any],
                unmodeled: List[str], can: Dict[str, Any]):
    """Разбор открытого вопроса ЛОКАЛЬНОЙ моделью, заземлённый на новостях.

    Возвращает ``None``, если модели на машине нет или она не ответила — тогда
    вызывающий отдаёт честный отказ. Выдуманный разбор вместо ответа не
    возвращается никогда: пустое место честнее правдоподобного текста.

    Раньше эту работу делал внешний Claude, и в тело запроса уезжали и сам
    вопрос клиента, и заголовки, и список того, что платформа не смоделировала.
    Теперь разговор идёт внутри процесса, наружу не уходит ничего.
    """
    from . import config
    if not config.hypotheses_default():
        return None
    try:
        from .llm.session import Budget, LocalSession
        session = LocalSession(budget=Budget(max_calls=2, max_seconds=120.0),
                               temperature=0.4)
        if not session.available:
            return None
        headlines = _news_context(decision, geo)
        usr = json.dumps({
            "geo": geo,
            "question": decision,
            "recent_headlines": headlines,
            "note_unmodeled": unmodeled,
        }, ensure_ascii=False)
        got = session.ask_json("reason:open", _OPEN_SYSTEM, usr,
                               max_tokens=900, temperature=0.4)
    except Exception:
        return None
    if not got.ok or not got.data:
        return None
    data = got.data
    if not str(data.get("situation", "")).strip():
        return None

    def _lst(k):
        v = data.get(k)
        return [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])

    return {
        "mode": "reasoned",
        "recommendation": "reasoned_analysis",
        "summary": str(data.get("situation", "")).strip(),
        "situation": str(data.get("situation", "")).strip(),
        "key_drivers": _lst("key_drivers"),
        "recommendations": _lst("recommendations"),
        "risks": _lst("risks"),
        "unknowns": _lst("unknowns"),
        "grounded_on": headlines,
        "understood": understood,
        "can_analyze": can,
        "reasoning_enabled": True,
        "by": "локальная языковая модель",
        "disclaimer": "Это аналитическое РАССУЖДЕНИЕ локальной языковой модели "
                      "на этом компьютере, заземлённое на свежих новостях, а НЕ "
                      "детерминированная симуляция движка. Оценки помечены как "
                      "оценки; проверяйте перед решением. Наружу не ушло ничего.",
    }


__all__ = ["route_question", "open_answer"]
