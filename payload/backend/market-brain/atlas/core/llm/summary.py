# -*- coding: utf-8 -*-
"""Роль 5: мост между машинной аналитикой и человеком.

Матрицы симуляции, графы причин и ряды отклонений руководителю не читаются.
Здесь они превращаются в четыре коротких блока: что произошло, где риск, что
делать, за чем следить.

Три правила, на которых держится доверие к этому тексту:

* **числа даёт движок.** Модель получает уже посчитанную сводку и пересказывает
  её, а не считает заново. Число, придуманное в резюме, неотличимо от
  измеренного — и именно резюме читает тот, кто принимает решение;
* **текст помечен как текст модели.** Поле ``authored_by`` не декоративное:
  без него управленческое резюме в отчёте не отличить от расчёта;
* **нет модели — нет резюме.** Возвращается пустой :class:`ExecutiveBrief` с
  честной причиной, а не пересказ пустоты.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .engine import BaseLLMEngine
from .errors import AtlasLLMError
from .schemas import CausalChain, ExecutiveBrief

#: сколько цепочек показывать модели. Больше десятка она уже пересказывает
#: списком, а руководителю нужен вывод.
MAX_CHAINS = 10

_SYSTEM = (
    "Ты пишешь управленческое резюме по результатам расчёта для руководителя "
    "организации. Ты НЕ считаешь и не добавляешь чисел, которых нет во "
    "входных данных.\n"
    "Верни JSON: {\"headline\":\"главное одной фразой\","
    "\"risks\":[\"...\"],\"actions\":[\"...\"],\"watch\":[\"...\"],"
    "\"uncertainty\":\"чего расчёт не обещает\"}\n"
    "Правила: по три пункта максимум в каждом списке; без воды и общих слов; "
    "без англицизмов; действия конкретные, а не лозунги. Если данных мало для "
    "вывода — так и скажи в uncertainty, это лучше уверенной пустоты."
)


def _digest(chains: Sequence[CausalChain]) -> str:
    """Сводка цепочек для модели: числа движка, без сырых данных клиента."""
    rows: List[str] = []
    for c in list(chains)[:MAX_CHAINS]:
        rows.append(
            f"- {c.metric}: прогноз {c.forecast:g}, факт {c.fact:g} "
            f"({c.deviation * 100:+.1f}%), механизм «{c.mechanism}», "
            f"причина: {c.cause[:200]}")
    return "\n".join(rows)


class ExecutiveBriefWriter:
    """Управленческое резюме по причинным цепочкам такта или прогона.

    Args:
        engine: движок модели.

    Example:
        >>> import asyncio
        >>> from atlas.core.llm.engine import DeterministicFallback
        >>> w = ExecutiveBriefWriter(DeterministicFallback())
        >>> asyncio.run(w.write([])).headline
        'Резюме не составлено'
    """

    def __init__(self, engine: BaseLLMEngine) -> None:
        self.engine = engine

    async def write(self, chains: Sequence[CausalChain], *,
                    question: str = "",
                    context: Optional[Dict[str, Any]] = None) -> ExecutiveBrief:
        """Составить резюме.

        Args:
            chains: причинные цепочки, посчитанные движком и разобранные
                моделью.
            question: вопрос, ради которого шёл расчёт.
            context: дополнительные пометки узла (отрасль, горизонт).

        Returns:
            Резюме с пометкой авторства. При отсутствии модели или пустом
            входе — резюме с честной причиной вместо текста.
        """
        if not chains:
            return ExecutiveBrief(
                headline="Резюме не составлено",
                uncertainty="разбирать нечего: причинных цепочек за период нет",
                authored_by="резюме не составлялось")

        extra = "; ".join(f"{k}: {v}" for k, v in (context or {}).items())
        body = (
            (f"Вопрос: {question}\n" if question else "") +
            (f"Контекст: {extra}\n" if extra else "") +
            "Что посчитал движок:\n" + _digest(chains))
        try:
            brief = await self.engine.generate_structured(
                body, ExecutiveBrief,
                context={"system": _SYSTEM, "temperature": 0.3},
                max_tokens=700)
        except AtlasLLMError as e:
            return ExecutiveBrief(
                headline="Резюме не составлено",
                uncertainty=(f"локальная модель недоступна ({type(e).__name__}); "
                             f"числа и причины выше посчитаны движком"),
                authored_by="резюме не составлялось")
        # списки режем здесь, а не надеемся на модель: она регулярно отдаёт
        # шесть пунктов там, где просили три
        return ExecutiveBrief(
            headline=brief.headline,
            risks=list(brief.risks)[:3],
            actions=list(brief.actions)[:3],
            watch=list(brief.watch)[:3],
            uncertainty=brief.uncertainty)


__all__ = ["ExecutiveBriefWriter", "MAX_CHAINS"]
