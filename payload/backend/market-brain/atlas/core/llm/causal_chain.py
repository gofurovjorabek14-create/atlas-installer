# -*- coding: utf-8 -*-
"""Извлечение каузальных цепочек FFC: прогноз — факт — причина.

Главный выбор этого модуля: **модель не видит чисел в схеме ответа**. Она
получает состояние такта в промпте, а возвращает только смысловую часть —
``cause``, ``mechanism``, ``confidence`` (:class:`CausalChainDraft`). Числа
``forecast``/``fact`` подставляет код из данных движка. Так закрыт целый класс
дефектов: модель физически не может «поправить» прогноз, округлить факт или
перепутать местами — ей просто негде это сделать.

Второй выбор: промпт собирается из ОБЕЗЛИЧЕННОГО состояния. Имена показателей
и относительные отклонения — да; идентификаторы агентов, названия организаций,
абсолютные суммы — нет. Причину отклонения можно объяснить по форме динамики;
чьи это деньги, для объяснения не нужно.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, cast

from .engine import BaseLLMEngine
from .errors import (AtlasLLMError, EngineUnavailable, InferenceFailed,
                     InferenceTimeout, ResourceExhausted, SchemaViolation)
from .schemas import (MECHANISMS, CausalChain, CausalChainDraft,
                      MechanismName, SimulationStep)

#: сколько показателей разбирать за такт (худшие по отклонению)
MAX_METRICS_PER_STEP = 3

#: отклонение меньше этого не разбирается: объяснение шума — это шум
MIN_DEVIATION = 0.02

_SYSTEM = (
    "Ты — аналитический модуль экономической симуляции. Тебе показывают "
    "показатель, его прогноз и факт (в относительном виде) и обстановку такта. "
    "Твоя задача — назвать ГЛУБИННУЮ ПРИЧИНУ расхождения.\n"
    "Правила:\n"
    "- ты не считаешь и не исправляешь числа: они уже посчитаны движком;\n"
    "- mechanism выбирай строго из списка: спрос, цена, ликвидность, мощность, "
    "внешний_удар, поведение_агентов, структура_портфеля, сезонность, "
    "ошибка_модели, неизвестно;\n"
    "- не хватает данных для вывода — честно ставь mechanism=неизвестно, "
    "confidence не выше 0.3 и объясни, чего не хватает, в uncertainty_note;\n"
    "- причина — одно-два предложения по-русски, без воды."
)


def _describe(step: SimulationStep, metric: str) -> str:
    """Собрать промпт по такту. Только форма, никаких данных клиента.

    Отклонения даются в процентах, соседние показатели — направлением
    (растёт/падает), обстановка — категориями. Абсолютные значения в промпт
    не попадают: причину видно по динамике, а суммы — это уже данные клиента.
    """
    dev = step.deviations()
    lines = [
        f"Род агента: {step.agent.kind}. Такт: {step.agent.step}. "
        f"Горизонт прогноза: {step.horizon}.",
        f"Показатель: {metric}.",
        f"Отклонение факта от прогноза: {dev.get(metric, 0.0) * +100:.1f}%.",
    ]
    others = {k: v for k, v in dev.items() if k != metric and abs(v) >= 0.005}
    if others:
        lines.append("Соседние показатели такта: " + "; ".join(
            f"{k}: {'выше' if v > 0 else 'ниже'} прогноза на {abs(v) * 100:.1f}%"
            for k, v in sorted(others.items(), key=lambda kv: -abs(kv[1]))[:5]))
    if step.agent.labels:
        lines.append("Категории агента: " + "; ".join(
            f"{k}={v}" for k, v in sorted(step.agent.labels.items())[:6]))
    lines.append("Назови причину расхождения.")
    return "\n".join(lines)


class CausalChainExtractor:
    """Разбор тактов симуляции в цепочки FFC.

    Args:
        engine: движок модели (настоящий или детерминированная ветка) —
            извлекателю всё равно, он говорит с интерфейсом.
        max_metrics: сколько показателей разбирать за такт.
        min_deviation: порог отклонения, ниже которого разбор не проводится.

    Example:
        >>> import asyncio
        >>> from atlas.core.llm.engine import DeterministicFallback
        >>> from atlas.core.llm.schemas import AgentState, SimulationStep
        >>> ex = CausalChainExtractor(DeterministicFallback())
        >>> step = SimulationStep(
        ...     agent=AgentState(agent_id="a1", kind="мфо", step=3),
        ...     forecast={"выдача": 100.0}, fact={"выдача": 80.0})
        >>> chains = asyncio.run(ex.extract(step))
        >>> chains[0].mechanism
        'неизвестно'
    """

    def __init__(self, engine: BaseLLMEngine, *,
                 max_metrics: int = MAX_METRICS_PER_STEP,
                 min_deviation: float = MIN_DEVIATION) -> None:
        self.engine = engine
        self.max_metrics = int(max_metrics)
        self.min_deviation = float(min_deviation)

    async def extract(self, step: SimulationStep) -> List[CausalChain]:
        """Разобрать такт: по цепочке на каждый заметно отклонившийся показатель.

        Возвращает пустой список, если разбирать нечего (отклонения в шуме).
        Никогда не поднимает исключений модели наружу: отказ модели превращается
        в цепочку с ``mechanism="неизвестно"`` и честной пометкой — узел
        симуляции не имеет права упасть из-за неразговорчивой модели.

        Args:
            step: результат такта детерминированного движка.

        Returns:
            Проверенные цепочки FFC, числа в которых — числа движка.
        """
        deviations = step.deviations()
        worth = sorted(
            (m for m, d in deviations.items() if abs(d) >= self.min_deviation),
            key=lambda m: -abs(deviations[m]))[: self.max_metrics]

        chains: List[CausalChain] = []
        for metric in worth:
            draft = await self._draft(step, metric, deviations[metric])
            chain = CausalChain(
                metric=metric,
                forecast=step.forecast[metric],
                fact=step.fact[metric],
                deviation=deviations[metric],
                cause=draft.cause,
                mechanism=(cast(MechanismName, draft.mechanism)
                           if draft.mechanism in MECHANISMS
                           else "неизвестно"),
                confidence=draft.confidence,
                uncertainty_note=draft.uncertainty_note,
                step=step.agent.step,
                agent_kind=step.agent.kind,
            )
            # Пояс и подтяжки: числа собраны кодом из движка, но проверка
            # остаётся — она страхует будущие правки этого же файла.
            chain.check_numbers_match(step.forecast[metric], step.fact[metric])
            chains.append(chain)
        return chains

    async def _draft(self, step: SimulationStep, metric: str,
                     deviation: float) -> CausalChainDraft:
        """Спросить модель про один показатель. Отказ — честная заглушка."""
        context: Dict[str, Any] = {
            "system": _SYSTEM,
            "temperature": 0.2,          # нужна точность, не разнообразие
            "deviation": deviation,      # читает детерминированная ветка
        }
        try:
            return await self.engine.generate_structured(
                _describe(step, metric), CausalChainDraft,
                context=context, max_tokens=320)
        except SchemaViolation as e:
            return CausalChainDraft(
                cause=(f"Модель не дала пригодного разбора (ответ не прошёл "
                       f"проверку схемы). Отклонение зафиксировано движком."),
                mechanism="неизвестно", confidence=0.0,
                uncertainty_note=f"срыв схемы: {e.detail[:180]}")
        except (EngineUnavailable, InferenceTimeout, InferenceFailed,
                ResourceExhausted) as e:
            return CausalChainDraft(
                cause=("Причина не устанавливалась: локальная модель "
                       "недоступна на этом узле. Числа отклонения — от движка."),
                mechanism="неизвестно", confidence=0.0,
                uncertainty_note=f"{type(e).__name__}: {str(e)[:180]}")
        except AtlasLLMError as e:       # будущие подклассы — тот же контракт
            return CausalChainDraft(
                cause="Разбор причин не выполнен из-за отказа контура модели.",
                mechanism="неизвестно", confidence=0.0,
                uncertainty_note=f"{type(e).__name__}: {str(e)[:180]}")


__all__ = ["CausalChainExtractor", "MAX_METRICS_PER_STEP", "MIN_DEVIATION"]
