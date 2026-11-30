# -*- coding: utf-8 -*-
"""Встраивание модели в цикл симуляции: точки вызова, бюджет, мониторинг.

Оркестратор — единственное место, где контур модели встречается с циклом
симуляции, и его дисциплина простая:

* **симуляция никогда не ждёт модель дольше бюджета такта.** На такт отведено
  ``max_calls_per_step`` вызовов; кончились — остальные агенты этого такта
  идут без разбора причин, и это записано в мониторинг, а не спрятано;
* **одинаковые состояния не разбираются дважды.** Поверх LRU-кэша движка
  (точное совпадение промпта) стоит кэш по ОГРУБЛЁННОМУ состоянию: отклонение
  «выдача ниже прогноза на 23,4%» и «на 23,6%» — это одно и то же состояние,
  и гонять модель ради второго знака после запятой — трата такта;
* **всё считается.** Время генерации, сбои схемы, попадания кэша, пиковая
  память — в :meth:`monitoring_snapshot`, откуда узел забирает их в общую
  телеметрию.
"""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .causal_chain import CausalChainExtractor
from .config import LLMSettings, load_settings
from .engine import BaseLLMEngine, make_engine
from .errors import PrivacyViolation
from .federated_sync import FederatedLogSink
from .schemas import CausalChain, SimulationStep

#: размер кэша огрублённых состояний
STATE_CACHE_SIZE = 1024

#: до какого шага округляется отклонение при огрублении (5% ступень)
_COARSE_STEP = 0.05


def _coarse_key(step: SimulationStep) -> str:
    """Ключ состояния с огрублением.

    Берётся род агента и отклонения, округлённые до пятипроцентной ступени.
    Идентификатор агента в ключ не входит намеренно: сто одинаковых филиалов с
    одинаковым отклонением — это ОДНО состояние, а не сто.
    """
    dev = {k: round(v / _COARSE_STEP) * _COARSE_STEP
           for k, v in sorted(step.deviations().items())}
    return json.dumps({"kind": step.agent.kind, "dev": dev},
                      ensure_ascii=False, sort_keys=True)


class SimulationOrchestrator:
    """Цикл «такт движка → разбор причин → федеративная очередь».

    Args:
        engine: движок модели; ``None`` — собрать по настройкам узла
            (:func:`make_engine`), что даст заглушку на узле без модели.
        settings: настройки контура; ``None`` — прочитать штатно.
        sink: федеративный шлюз; ``None`` — не копить уроки (узел без
            федерации, например демонстрационный).

    Example:
        >>> import asyncio
        >>> from atlas.core.llm.engine import DeterministicFallback
        >>> from atlas.core.llm.schemas import AgentState, SimulationStep
        >>> orch = SimulationOrchestrator(engine=DeterministicFallback())
        >>> step = SimulationStep(
        ...     agent=AgentState(agent_id="m1", kind="мфо", step=1),
        ...     forecast={"выдача": 100.0}, fact={"выдача": 71.0})
        >>> chains = asyncio.run(orch.on_step(step))
        >>> len(chains)
        1
    """

    def __init__(self, engine: Optional[BaseLLMEngine] = None,
                 settings: Optional[LLMSettings] = None,
                 sink: Optional[FederatedLogSink] = None) -> None:
        self.settings = settings or load_settings()
        self.engine = engine if engine is not None else make_engine(self.settings)
        self.extractor = CausalChainExtractor(self.engine)
        self.sink = sink
        # Пять ролей контура собраны в одном месте: у них общий движок, общий
        # бюджет и общий мониторинг. Разводить их по вызывающим значило бы
        # завести пять разных бюджетов и пять способов не заметить отказ.
        from .heuristics import HeuristicProposer
        from .semantics import SemanticTransformer
        from .summary import ExecutiveBriefWriter
        self._semantics = SemanticTransformer(self.engine)
        self._heuristics = HeuristicProposer(self.engine)
        self._summary = ExecutiveBriefWriter(self.engine)
        self._state_cache: "OrderedDict[str, List[CausalChain]]" = OrderedDict()
        self._chains: List[CausalChain] = []
        self._log: List[Dict[str, Any]] = []
        self._steps = 0
        self._skipped_by_budget = 0
        self._state_hits = 0
        self._privacy_blocks = 0
        self._ingests = 0
        self._bifurcations = 0

    # ------------------------------------------------------------ такт
    async def on_step(self, step: SimulationStep, *,
                      budget_left: Optional[int] = None) -> List[CausalChain]:
        """Ключевая точка цикла: разбор одного такта одного агента.

        Args:
            step: результат такта детерминированного движка.
            budget_left: сколько вызовов модели осталось у ТЕКУЩЕГО такта
                симуляции (см. :meth:`run_simulation_step`). ``None`` — без
                внешнего бюджета (одиночный вызов).

        Returns:
            Цепочки FFC по такту. Пустой список — законный ответ: отклонения в
            шуме, бюджет исчерпан или модель промолчала (тогда в цепочках
            стоит «неизвестно», а в мониторинге — причина).
        """
        self._steps += 1
        key = _coarse_key(step)

        cached = self._state_cache.get(key)
        if cached is not None:
            self._state_cache.move_to_end(key)
            self._state_hits += 1
            # числа в кэше — от ДРУГОГО такта; подставляем свои
            return [c.model_copy(update={
                "forecast": step.forecast.get(c.metric, c.forecast),
                "fact": step.fact.get(c.metric, c.fact),
                "step": step.agent.step,
            }) for c in cached if c.metric in step.forecast]

        if budget_left is not None and budget_left <= 0:
            self._skipped_by_budget += 1
            return []

        started = time.monotonic()
        chains = await self.extractor.extract(step)
        spent = time.monotonic() - started

        self._state_cache[key] = chains
        while len(self._state_cache) > STATE_CACHE_SIZE:
            self._state_cache.popitem(last=False)

        self._log.append({
            "такт": step.agent.step, "род": step.agent.kind,
            "цепочек": len(chains), "секунд": round(spent, 3),
        })
        if self.sink is not None and chains:
            self.sink.extend(chains)
        # накапливаем для управленческого резюме (роль 5): собирать их заново
        # в конце прогона значило бы прогнать симуляцию второй раз
        self._chains.extend(chains)
        return chains

    async def run_simulation_step(self, steps: Iterable[SimulationStep]
                                  ) -> List[CausalChain]:
        """Обойти всех агентов одного такта симуляции с общим бюджетом.

        Бюджет — ``settings.max_calls_per_step`` живых вызовов модели на весь
        такт. Агенты, которым бюджета не хватило, идут без разбора причин;
        сколько их было — видно в мониторинге. Кэшированные состояния бюджета
        не тратят: сто одинаковых филиалов стоят один вызов.

        Args:
            steps: результаты такта по всем агентам.

        Returns:
            Все цепочки такта.
        """
        budget = self.settings.max_calls_per_step
        out: List[CausalChain] = []
        for s in steps:
            before = self.engine.metrics.calls
            got = await self.on_step(s, budget_left=budget)
            budget -= max(0, self.engine.metrics.calls - before)
            out.extend(got)
        return out

    # ------------------------------------------------------------ роль 1
    async def ingest_text(self, text: str, *, agent_id: str, kind: str,
                          step: int = 0, hint: str = "") -> Any:
        """Свободный текст → состояние агента (роль 1).

        Точка входа для аудиторского отчёта, лога процесса или примечания
        сотрудника. Числа, которых нет в исходном тексте, до состояния не
        доходят — см. :class:`~atlas.core.llm.semantics.SemanticTransformer`.

        Args:
            text: свободный текст.
            agent_id: идентификатор агента внутри узла.
            kind: род сущности.
            step: номер такта.
            hint: отрасль или контекст.

        Returns:
            Пара «состояние агента, разбор»: разбор рядом, чтобы было видно,
            что попало в состояние, а что отброшено.
        """
        self._ingests += 1
        return await self._semantics.to_agent_state(
            text, agent_id=agent_id, kind=kind, step=step, hint=hint)

    # ------------------------------------------------------------ роль 4
    async def propose_heuristics(self, step: SimulationStep, *,
                                 context: str = "",
                                 force: bool = False) -> Any:
        """Варианты поведения агента в точке бифуркации (роль 4).

        Модель зовётся ТОЛЬКО после того, как движок признал такт тупиком
        (:func:`~atlas.core.llm.heuristics.is_bifurcation`): звать её на каждый
        шум значит превратить прогон в ожидание.

        Args:
            step: результат такта.
            context: чем занимается организация.
            force: спросить, даже если движок тупика не увидел.

        Returns:
            Набор гипотез, отфильтрованный по закрытому каталогу поведений.
        """
        from .heuristics import HeuristicSet as _HS
        from .heuristics import is_bifurcation
        if not force and not is_bifurcation(step):
            return _HS(note="такт в пределах обычного — гипотезы не нужны")
        self._bifurcations += 1
        return await self._heuristics.propose(step, context=context)

    # ------------------------------------------------------------ роль 5
    async def executive_brief(self, chains: Optional[List[CausalChain]] = None,
                              *, question: str = "",
                              context: Optional[Dict[str, Any]] = None) -> Any:
        """Управленческое резюме по причинным цепочкам (роль 5).

        Args:
            chains: цепочки; ``None`` — взять накопленные за прогон.
            question: вопрос, ради которого шёл расчёт.
            context: пометки узла (отрасль, горизонт).

        Returns:
            :class:`~atlas.core.llm.schemas.ExecutiveBrief` с пометкой
            авторства. Числа в нём — от движка.
        """
        return await self._summary.write(
            chains if chains is not None else self._chains,
            question=question, context=context)

    # ------------------------------------------------------------ федерация
    def flush_epoch(self, epoch: str) -> Optional[str]:
        """Собрать федеративный пакет эпохи.

        Returns:
            Сериализованный пакет либо ``None`` (копить нечего или шлюза нет).

        Raises:
            PrivacyViolation: досмотр нашёл недопустимое. Исключение
                пробрасывается НАМЕРЕННО: этот единственный класс отказов
                контура не гасится — пакет не уходит, узел обязан кричать.
        """
        if self.sink is None:
            return None
        try:
            packet = self.sink.build_packet(epoch)
        except PrivacyViolation:
            self._privacy_blocks += 1
            raise
        if packet is None:
            return None
        from .federated_sync import serialize_packet
        return serialize_packet(packet)

    # ------------------------------------------------------------ мониторинг
    def monitoring_snapshot(self) -> Dict[str, Any]:
        """Сводка для общей телеметрии узла. Только числа, никаких данных."""
        snap: Dict[str, Any] = {
            "тактов разобрано": self._steps,
            "состояний из кэша": self._state_hits,
            "пропущено по бюджету": self._skipped_by_budget,
            "блокировок приватности": self._privacy_blocks,
            "текстов разобрано": self._ingests,
            "точек бифуркации": self._bifurcations,
            "цепочек накоплено": len(self._chains),
            "модель": self.engine.metrics.as_dict(),
        }
        note = getattr(self.engine, "device_note", "")
        if note:
            # «ускоритель не поддержан» обязано быть видно в мониторинге, а не
            # выясняться по времени ответа
            snap["устройство"] = note
        if self.sink is not None:
            snap["федерация"] = self.sink.stats()
        tail = self._log[-20:]
        if tail:
            snap["последние такты"] = tail
        return snap


__all__ = ["SimulationOrchestrator", "STATE_CACHE_SIZE"]
