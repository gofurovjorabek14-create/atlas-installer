# -*- coding: utf-8 -*-
"""Свободное рассуждение по аспекту — локальной моделью, на этой машине.

Раньше этот аспект разбирал внешний Claude, а без ключа он помечался
«нужен ключ языковой модели»: клиент видел в своём отчёте строку про платные
учётные данные, которых у него нет и не будет. Ни того ни другого больше нет.

Что здесь важно и чего не было во внешней ветке:

* **наружу не уходит ничего.** Модель лежит рядом с движком, разговор идёт
  внутри процесса. Раньше в тело запроса уезжал текст аспекта, а в синтезе —
  и весь разбор данных организации;
* **текст модели помечен как текст модели** (``label="reasoning"``,
  ``method`` называет автора). Рассуждение — не расчёт, и путать их в отчёте
  нельзя;
* **нет модели — нет выдумки.** Аспект честно остаётся неразобранным
  (``label="unavailable"``), и в синтезе он попадает в «что посчитать не
  удалось». Пустое место честнее правдоподобного текста.
"""

from __future__ import annotations

from typing import Any, Dict, List

#: потолок ответа. Рассуждение по одному аспекту — это абзац и два-три
#: предложения рекомендаций; всё длиннее уже пересказ отчёта.
MAX_TOKENS = 420

_SYSTEM = (
    "Ты — аналитик платформы «Атлас». Дай КОРОТКИЙ конкретный разбор одного "
    "аспекта вопроса и практические рекомендации.\n"
    "Верни JSON: {\"finding\":\"2-4 предложения\","
    "\"recommendations\":[\"...\", ...не больше трёх]}\n"
    "Правила: это РАССУЖДЕНИЕ, а не расчёт — не выдумывай чисел, долей и "
    "сумм; пиши по-русски, без англицизмов; если по аспекту нечего сказать "
    "по существу, так и напиши в finding, это лучше правдоподобной пустоты."
)


def reason_aspect(text: str, geo: str = "UZ", *, session: Any = None
                  ) -> Dict[str, Any]:
    """Разобрать аспект локальной моделью.

    Args:
        text: формулировка аспекта.
        geo: география разбора — уходит модели как пометка, не как данные.
        session: :class:`iki.llm.LocalSession`; ``None`` — создать свою.
            Подменяется в тестах: проверка не должна требовать поднятой
            модели.

    Returns:
        Словарь аспекта в форме, которую ждёт оркестратор: ``aspect``,
        ``kind``, ``method``, ``confidence``, ``label``, ``finding`` и, если
        модель их дала, ``recommendations``. При недоступной модели —
        ``label="unavailable"`` с честным объяснением.
    """
    from .session import Budget, LocalSession

    base: Dict[str, Any] = {"aspect": text, "kind": "reason"}
    if session is None:
        from .. import config
        if config.hypotheses_default():
            session = LocalSession(budget=Budget(max_calls=2, max_seconds=90.0),
                                   temperature=0.4)

    ready = session is not None and getattr(session, "available", False)
    if ready:
        try:
            from ..hypotheses import runtime
            ready = runtime.is_loaded() or bool(runtime.find_model_file())
        except Exception:
            pass

    if ready:
        try:
            got = session.ask_json(
                "reason:aspect", _SYSTEM,
                f"География: {geo}\nАспект: {text}",
                max_tokens=MAX_TOKENS, temperature=0.4)
        except Exception:
            got = None
        if got is not None and got.ok and got.data:
            finding = str(got.data.get("finding") or "").strip()[:1200]
            raw = got.data.get("recommendations")
            recs: List[str] = [str(x).strip()[:200]
                               for x in (raw or [])[:3] if str(x).strip()] \
                if isinstance(raw, list) else []
            if finding:
                base.update({
                    "method": "рассуждение локальной модели (на этой машине)",
                    "confidence": "рассуждение, не расчёт",
                    "label": "reasoning",
                    "finding": finding,
                    "recommendations": recs,
                    "by": "локальная языковая модель",
                    "warning": "это текст языковой модели; расчётные числа "
                               "в ответе получены движком",
                })
                return base

    base.update({
        "method": "локальная модель на этой машине недоступна",
        "confidence": "—",
        "label": "unavailable",
        "finding": "Свободное рассуждение по этому аспекту не составлялось: "
                   "на этом компьютере нет локальной языковой модели либо "
                   "она не запустилась. Платформа не выдумывает разбор вместо "
                   "неё — остальные аспекты посчитаны собственными контурами.",
    })
    return base


__all__ = ["reason_aspect", "MAX_TOKENS"]
