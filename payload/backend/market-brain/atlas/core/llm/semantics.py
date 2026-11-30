# -*- coding: utf-8 -*-
"""Роль 1: неструктурированный текст → типизированные переменные движка.

Аудиторский отчёт, лог процесса, примечание сотрудника банка или завода — это
предложения, а движку симуляции нужны числа с именами. Перевод делает модель,
потому что правилами он не берётся: «просрочка по портфелю подросла до
одиннадцати процентов» и «NPL 11%» — одно и то же, и ни один разбор по
ключевым словам этого не покроет.

Три границы, без которых эту работу нельзя отдавать модели:

* **числа проверяются, а не принимаются.** Всё, что модель вынула, обязано
  найтись в исходном тексте: :meth:`SemanticTransformer.transform` сверяет
  каждое значение с цифрами оригинала и молча отбрасывает то, чего там не
  было. Придуманное число выглядит как измеренное и уезжает в симуляцию;
* **имена приводятся к словарю узла.** Свободное имя переменной означало бы,
  что каждый отчёт порождает свой набор полей и сравнивать их нечем;
* **отброшенное видно.** Что модель назвала, но подтвердить не удалось,
  ложится в ``unresolved`` — это подсказка человеку, а не мусор.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from .engine import BaseLLMEngine
from .errors import AtlasLLMError
from .schemas import AgentState, ExtractedEntity, StructuredExtract

#: сколько сущностей брать из одного текста
MAX_ENTITIES = 12

#: сколько знаков текста отдавать модели за раз
MAX_CHARS = 6000

#: допустимое расхождение числа из ответа с числом из текста. Не ноль: модель
#: печатает «11%» как 0.11, а «1 200 000» как 1200000.0.
_TOLERANCE = 1e-6

#: числа в тексте: 11, 11.5, 11,5, 1 200 000, 1'200'000
_NUMBER_RE = re.compile(r"-?\d[\d\s '’]*(?:[.,]\d+)?")

_SYSTEM = (
    "Ты переводишь текст делового отчёта в переменные для расчётной модели. "
    "Ты НЕ считаешь и НЕ оцениваешь: берёшь только те величины, которые прямо "
    "названы в тексте.\n"
    "Верни JSON: {\"entities\":[{\"name\":\"...\",\"value\":число,"
    "\"unit\":\"...\",\"span\":\"кусок текста, откуда взято\","
    "\"confidence\":0..1}],\"unresolved\":[\"что названо, но числом не "
    "выражено\"],\"note\":\"одна фраза\"}\n"
    "name — короткое латинское или русское имя показателя без пробелов. "
    "Проценты приводи к доле (11% → 0.11). Ничего не додумывай: если числа в "
    "тексте нет, показателя быть не должно."
)


def _numbers_in(text: str) -> List[float]:
    """Все числа исходного текста — опора для проверки ответа модели."""
    out: List[float] = []
    for raw in _NUMBER_RE.findall(text):
        cleaned = raw.replace(" ", "").replace(" ", "").replace("'", "")
        cleaned = cleaned.replace("’", "").replace(",", ".")
        try:
            out.append(float(cleaned))
        except ValueError:
            continue
    return out


def _supported(value: float, pool: Sequence[float]) -> bool:
    """Есть ли значение в тексте — как есть, как процент или как доля.

    Проверяются три написания одного и того же: 11, 11% → 0.11 и 0.11 → 11.
    Без этого честное приведение процентов к доле выглядело бы выдумкой.
    """
    for x in pool:
        for candidate in (x, x / 100.0, x * 100.0):
            scale = max(abs(candidate), 1.0)
            if abs(candidate - value) <= _TOLERANCE * scale:
                return True
    return False


class SemanticTransformer:
    """Перевод свободного текста в показатели агента.

    Args:
        engine: движок модели. Без модели работа не делается вовсе —
            :meth:`transform` вернёт пустой разбор с объяснением.

    Example:
        >>> import asyncio
        >>> from atlas.core.llm.engine import DeterministicFallback
        >>> t = SemanticTransformer(DeterministicFallback())
        >>> got = asyncio.run(t.transform("просрочка выросла до 11%"))
        >>> got.entities
        []
    """

    def __init__(self, engine: BaseLLMEngine) -> None:
        self.engine = engine

    async def transform(self, text: str, *, hint: str = "") -> StructuredExtract:
        """Вынуть показатели из текста.

        Args:
            text: свободный текст: отчёт, лог, примечание.
            hint: чем занимается организация — помогает модели выбрать имена.

        Returns:
            Разбор с проверенными значениями. Всё, чего не нашлось в исходном
            тексте, отброшено и перечислено в ``unresolved``.
        """
        body = (text or "").strip()
        if not body:
            return StructuredExtract(note="пустой текст — разбирать нечего")
        clipped = body[:MAX_CHARS]

        try:
            draft = await self.engine.generate_structured(
                (f"Отрасль: {hint}\n" if hint else "") + "Текст:\n" + clipped,
                StructuredExtract,
                context={"system": _SYSTEM, "temperature": 0.1},
                max_tokens=600)
        except AtlasLLMError as e:
            return StructuredExtract(
                note=f"текст не разобран: {type(e).__name__}")

        pool = _numbers_in(clipped)
        kept: List[ExtractedEntity] = []
        dropped: List[str] = []
        seen: set[str] = set()
        for ent in draft.entities[:MAX_ENTITIES]:
            name = _canonical_name(ent.name)
            if not name or name in seen:
                continue
            if not _supported(ent.value, pool):
                # Числа, которого нет в тексте, в симуляции быть не может: оно
                # неотличимо от измеренного и поедет в расчёт как факт.
                dropped.append(f"{ent.name}={ent.value} (числа нет в тексте)")
                continue
            seen.add(name)
            kept.append(ExtractedEntity(name=name, value=ent.value,
                                        unit=ent.unit, span=ent.span[:200],
                                        confidence=ent.confidence))
        return StructuredExtract(
            entities=kept,
            unresolved=list(draft.unresolved)[:MAX_ENTITIES] + dropped,
            note=draft.note or "разобрано локальной моделью, числа сверены с текстом")

    async def to_agent_state(self, text: str, *, agent_id: str, kind: str,
                             step: int = 0, hint: str = "",
                             labels: Optional[Dict[str, str]] = None
                             ) -> Tuple[AgentState, StructuredExtract]:
        """Текст → готовое состояние агента для симуляции.

        Args:
            text: свободный текст.
            agent_id: идентификатор агента внутри узла.
            kind: род сущности (организация, филиал, линия).
            step: номер такта.
            hint: отрасль или контекст.
            labels: категориальные пометки.

        Returns:
            Пара «состояние, разбор». Разбор возвращается рядом, чтобы было
            видно, что именно попало в состояние и что отброшено.
        """
        extract = await self.transform(text, hint=hint)
        state = AgentState(agent_id=agent_id, kind=kind, step=step,
                           metrics=extract.as_metrics(), labels=labels or {})
        return state, extract


def _canonical_name(raw: str) -> str:
    """Привести имя показателя к словарю узла.

    Свободные имена означали бы, что каждый отчёт порождает свой набор полей и
    сравнить два отчёта нечем.
    """
    name = re.sub(r"\s+", "_", (raw or "").strip().lower())
    name = re.sub(r"[^0-9a-zа-яё_]", "", name)
    return name[:64]


__all__ = ["SemanticTransformer", "MAX_ENTITIES", "MAX_CHARS"]
