# -*- coding: utf-8 -*-
"""Роль 4: динамические эвристики агентов в точках бифуркации.

Когда стандартный скрипт агента заходит в тупик — рынок дёрнулся, поставка
сорвалась, показатель ушёл за все пороги, — модель предлагает варианты
поведения. Проверяет их симулятор, а не она.

Граница здесь такая же, как в каталоге сил :mod:`iki.morph.catalog`, и по той
же причине: **модель выбирает правило из закрытого списка и настраивает
коэффициенты в объявленных границах, но не сочиняет правил**. Сочинённое
правило симулятор всё равно посчитает — и получится точный ответ на выдуманный
вопрос, который ничем не отличается от настоящего.

Аномалия определяется движком, а не моделью: показатель, ушедший дальше
:data:`ANOMALY_SIGMA` от прогноза, — это арифметика. Модель зовётся только
после того, как движок сказал «здесь тупик».
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .engine import BaseLLMEngine
from .errors import AtlasLLMError
from .schemas import HeuristicProposal, HeuristicSet, SimulationStep

#: во сколько раз отклонение должно превысить обычное, чтобы считаться
#: бифуркацией. Ниже — это шум, и звать модель на каждый шум значит
#: превратить прогон в ожидание.
ANOMALY_SIGMA = 3.0

#: сколько гипотез брать. Больше пяти симулятор проверять не станет за такт.
MAX_PROPOSALS = 5

#: ЗАКРЫТЫЙ каталог поведений агента с границами коэффициентов. Модель
#: выбирает имя отсюда и задаёт числа В ЭТИХ пределах. Всё, чего здесь нет,
#: отбрасывается: произвольное правило — это произвольный код в сердце
#: симуляции.
RULE_CATALOG: Dict[str, Dict[str, Tuple[float, float]]] = {
    "снизить_темп": {"rate": (0.0, 1.0)},
    "нарастить_темп": {"rate": (0.0, 1.0)},
    "придержать_запас": {"share": (0.0, 1.0)},
    "распустить_запас": {"share": (0.0, 1.0)},
    "поднять_цену": {"delta": (0.0, 0.5)},
    "снизить_цену": {"delta": (0.0, 0.5)},
    "ужесточить_отбор": {"threshold": (0.0, 1.0)},
    "смягчить_отбор": {"threshold": (0.0, 1.0)},
    "переждать": {"steps": (1.0, 24.0)},
    "искать_замену": {"weight": (0.0, 1.0)},
}


def _catalog_prompt() -> str:
    lines = []
    for name, params in RULE_CATALOG.items():
        args = ", ".join(f"{p}[{lo:g}..{hi:g}]" for p, (lo, hi) in params.items())
        lines.append(f"- {name}({args})")
    return "\n".join(lines)


_SYSTEM = (
    "Ты предлагаешь варианты поведения агента, который зашёл в тупик. Ты НЕ "
    "считаешь и НЕ решаешь — проверять твои варианты будет симулятор.\n"
    "Верни JSON: {\"proposals\":[{\"rule\":\"имя из каталога\","
    "\"params\":{\"имя\":число},\"rationale\":\"почему, одно предложение\","
    "\"expected_effect\":\"чего ждёшь\",\"confidence\":0..1}],"
    "\"note\":\"одна фраза\"}\n"
    "Каталог поведений (другого выбирать нельзя):\n" + _catalog_prompt() + "\n"
    "Предлагай РАЗНЫЕ по смыслу варианты, а не одно и то же разными словами."
)


def is_bifurcation(step: SimulationStep, *, sigma: float = ANOMALY_SIGMA,
                   normal_deviation: float = 0.05) -> bool:
    """Тупик ли это. Считает арифметика, не модель.

    Args:
        step: результат такта движка.
        sigma: во сколько раз отклонение должно превысить обычное.
        normal_deviation: обычное относительное отклонение узла.

    Returns:
        ``True``, если хотя бы один показатель ушёл дальше порога.
    """
    limit = abs(normal_deviation) * sigma
    return any(abs(d) > limit for d in step.deviations().values())


class HeuristicProposer:
    """Варианты поведения агента в точке бифуркации.

    Args:
        engine: движок модели.

    Example:
        >>> import asyncio
        >>> from atlas.core.llm.engine import DeterministicFallback
        >>> from atlas.core.llm.schemas import AgentState, SimulationStep
        >>> p = HeuristicProposer(DeterministicFallback())
        >>> s = SimulationStep(agent=AgentState(agent_id="a", kind="фирма", step=1),
        ...                    forecast={"выдача": 100.0}, fact={"выдача": 40.0})
        >>> asyncio.run(p.propose(s)).proposals
        []
    """

    def __init__(self, engine: BaseLLMEngine) -> None:
        self.engine = engine

    async def propose(self, step: SimulationStep, *,
                      context: str = "") -> HeuristicSet:
        """Предложить варианты поведения на этот такт.

        Args:
            step: результат такта, на котором агент упёрся.
            context: чем занимается организация — уточняет выбор.

        Returns:
            Набор гипотез, уже отфильтрованный по каталогу: неизвестные
            правила отброшены, коэффициенты поджаты к объявленным границам.
            Пустой набор — законный ответ.
        """
        worst = step.worst()
        dev = step.deviations()
        body = (
            (f"Контекст: {context}\n" if context else "") +
            f"Агент: {step.agent.kind}\n"
            f"Такт: {step.agent.step}\n"
            f"Показатель с наибольшим отклонением: {worst or 'нет'}\n"
            f"Отклонения: " + "; ".join(
                f"{k}: {v * 100:+.1f}%" for k, v in list(dev.items())[:6]))
        try:
            draft = await self.engine.generate_structured(
                body, HeuristicSet,
                context={"system": _SYSTEM, "temperature": 0.8},
                max_tokens=600)
        except AtlasLLMError as e:
            return HeuristicSet(note=f"гипотезы не порождены: {type(e).__name__}")

        kept: List[HeuristicProposal] = []
        seen: set[str] = set()
        for p in draft.proposals:
            fixed = _validate(p)
            if fixed is None or fixed.rule in seen:
                continue
            seen.add(fixed.rule)
            kept.append(fixed)
            if len(kept) >= MAX_PROPOSALS:
                break
        return HeuristicSet(
            proposals=kept,
            note=draft.note or ("предложено локальной моделью из закрытого "
                                "каталога; проверяет симулятор"))


def _validate(p: HeuristicProposal) -> Optional[HeuristicProposal]:
    """Оставить правило, если оно есть в каталоге; поджать коэффициенты.

    Возвращает ``None`` для выдуманного правила: симулятор посчитал бы и его,
    а результат было бы не отличить от настоящего.
    """
    spec = RULE_CATALOG.get(p.rule.strip())
    if spec is None:
        return None
    params: Dict[str, float] = {}
    for name, (lo, hi) in spec.items():
        raw = p.params.get(name)
        if raw is None:
            params[name] = lo
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            params[name] = lo
            continue
        params[name] = max(lo, min(hi, value))
    return HeuristicProposal(rule=p.rule.strip(), params=params,
                             rationale=p.rationale,
                             expected_effect=p.expected_effect,
                             confidence=p.confidence)


__all__ = ["HeuristicProposer", "is_bifurcation", "RULE_CATALOG",
           "HeuristicSet", "HeuristicProposal",
           "ANOMALY_SIGMA", "MAX_PROPOSALS"]
