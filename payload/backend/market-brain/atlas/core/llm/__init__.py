# -*- coding: utf-8 -*-
"""Контур локальной модели узла «Атласа»: ``atlas.core.llm``.

Модель здесь — когнитивный адаптер, не вычислитель. Она переводит смыслы
(текст → переменные, числа → причины, матрицы → резюме) и предлагает
эвристики; считает и проверяет всегда детерминированный движок. Пять ролей —
семантическая трансформация, цепочки FFC, федеративная абстракция, генерация
эвристик, мост к человеку — реализованы так, что отказ модели на любой из них
не роняет узел: контур переключается на детерминированную ветку и говорит об
этом прямо.

Состав:

* :mod:`~atlas.core.llm.engine` — интерфейс :class:`BaseLLMEngine`, адаптер
  :class:`LocalQwenEngine` (GGUF через llama-cpp-python), заглушка
  :class:`DeterministicFallback`, фабрика :func:`make_engine`;
* :mod:`~atlas.core.llm.causal_chain` — извлечение цепочек FFC; числа от
  движка, смысл от модели;
* :mod:`~atlas.core.llm.federated_sync` — обезличивание и упаковка эпох;
  очистку делает код, досмотр не гасится;
* :mod:`~atlas.core.llm.orchestrator` — точки вызова в цикле симуляции,
  бюджет такта, кэш состояний, мониторинг;
* :mod:`~atlas.core.llm.schemas` — все структуры (pydantic v2, extra=forbid);
* :mod:`~atlas.core.llm.config` — настройка узла (yaml/json/env);
* :mod:`~atlas.core.llm.errors` — типизированные отказы.

Пример (узел без модели работает так же, как с моделью):

    >>> import asyncio
    >>> from atlas.core.llm import (SimulationOrchestrator, AgentState,
    ...                             SimulationStep)
    >>> orch = SimulationOrchestrator()          # сам решит: Qwen или заглушка
    >>> step = SimulationStep(
    ...     agent=AgentState(agent_id="f1", kind="филиал", step=0),
    ...     forecast={"выдача": 100.0}, fact={"выдача": 84.0})
    >>> chains = asyncio.run(orch.on_step(step))
    >>> chains[0].metric
    'выдача'
"""

from .causal_chain import CausalChainExtractor
from .config import LLMSettings, load_settings
from .engine import (BaseLLMEngine, DeterministicFallback, LocalQwenEngine,
                     make_engine)
from .errors import (AtlasLLMError, ConfigError, EngineUnavailable,
                     InferenceFailed, InferenceTimeout, PrivacyViolation,
                     ResourceExhausted, SchemaViolation)
from .federated_sync import FederatedLogSink, serialize_packet
from .heuristics import HeuristicProposer, RULE_CATALOG, is_bifurcation
from .orchestrator import SimulationOrchestrator
from .schemas import (AgentState, CausalChain, CausalChainDraft,
                      EngineMetrics, ExecutiveBrief, ExtractedEntity,
                      FederatedLesson, FederatedPacket, HeuristicProposal,
                      HeuristicSet, SimulationStep, StructuredExtract)
from .semantics import SemanticTransformer
from .summary import ExecutiveBriefWriter
from .transformers_engine import TransformersQwenEngine

__all__ = [
    # движок
    "BaseLLMEngine", "LocalQwenEngine", "TransformersQwenEngine",
    "DeterministicFallback", "make_engine",
    # пять ролей
    "SemanticTransformer",       # 1 — текст → переменные движка
    "CausalChainExtractor",      # 2 — прогноз-факт-причина
    "FederatedLogSink",          # 3 — обезличивание перед отправкой наверх
    "HeuristicProposer",         # 4 — гипотезы в точках бифуркации
    "ExecutiveBriefWriter",      # 5 — управленческое резюме
    # конвейер
    "SimulationOrchestrator", "serialize_packet",
    "is_bifurcation", "RULE_CATALOG",
    # схемы
    "AgentState", "SimulationStep", "CausalChain", "CausalChainDraft",
    "ExtractedEntity", "StructuredExtract", "HeuristicProposal",
    "HeuristicSet", "ExecutiveBrief", "FederatedLesson", "FederatedPacket",
    "EngineMetrics",
    # настройка и отказы
    "LLMSettings", "load_settings",
    "AtlasLLMError", "EngineUnavailable", "ResourceExhausted",
    "InferenceTimeout", "InferenceFailed", "SchemaViolation", "ConfigError",
    "PrivacyViolation",
]
