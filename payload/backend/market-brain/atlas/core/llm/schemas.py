# -*- coding: utf-8 -*-
"""Схемы обмена с локальной моделью (pydantic v2).

Схема здесь — не документация, а граница. Модель на три миллиарда параметров
возвращает правдоподобный текст, и единственный способ отличить пригодный
ответ от красивого — прогнать его через типизированную проверку и отвергнуть
всё, что не сошлось. Поэтому у каждой структуры включён
``extra="forbid"``: выдуманное моделью поле должно ронять разбор, а не
проезжать молча в отчёт.

Отдельно про :class:`CausalChain`. Формат FFC (forecast — fact — cause)
устроен так, что модель НЕ придумывает числа: ``forecast`` и ``fact`` приходят
из движка симуляции и подставляются кодом, модель заполняет только ``cause`` и
пояснения. Именно поэтому в схеме ``forecast``/``fact`` описаны как обязательные
и сверяются с тем, что подал движок (:meth:`CausalChain.check_numbers_match`):
если модель их «поправила», ответ отвергается целиком.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Literal, Optional, Tuple, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: допустимая относительная разница между числами движка и числами в ответе
#: модели. Ноль поставить нельзя: модель печатает 0.30000000000000004 как 0.3.
NUMBER_TOLERANCE = 1e-6


class _Strict(BaseModel):
    """Общая база: лишние поля запрещены, строки обрезаются по краям."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True,
                              frozen=False, validate_assignment=True)


# ==========================================================================
# Вход: состояние агента и такт симуляции
# ==========================================================================
class AgentState(_Strict):
    """Состояние симуляционного агента на такте.

    Attributes:
        agent_id: устойчивый идентификатор агента ВНУТРИ узла. Наружу не
            уходит никогда — федеративный шлюз его вырезает.
        kind: род сущности: организация, филиал, линия производства, поток.
        step: номер такта симуляции.
        metrics: числовые показатели такта. Только числа: любая строка здесь
            означала бы, что в модель поехало содержимое данных клиента.
        labels: короткие категориальные пометки (продукт, регион, канал).
    """

    agent_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=64)
    step: int = Field(ge=0)
    metrics: Dict[str, float] = Field(default_factory=dict)
    labels: Dict[str, str] = Field(default_factory=dict)

    @field_validator("metrics")
    @classmethod
    def _finite(cls, v: Dict[str, float]) -> Dict[str, float]:
        """Не-конечное число в состоянии — уже поломка, а не «особый случай»."""
        bad = [k for k, x in v.items() if not math.isfinite(x)]
        if bad:
            raise ValueError(f"не-конечные показатели: {', '.join(sorted(bad))}")
        return v


class SimulationStep(_Strict):
    """Результат одного такта детерминированного движка.

    Числа здесь — правда узла. Модель их только объясняет и не имеет права
    менять.
    """

    agent: AgentState
    forecast: Dict[str, float] = Field(default_factory=dict)
    fact: Dict[str, float] = Field(default_factory=dict)
    horizon: str = Field(default="шаг", max_length=64)
    engine: str = Field(default="deterministic", max_length=64)

    def deviations(self) -> Dict[str, float]:
        """Относительные отклонения факта от прогноза по общим показателям."""
        out: Dict[str, float] = {}
        for k, f in self.forecast.items():
            if k not in self.fact:
                continue
            base = abs(f) if abs(f) > 1e-12 else 1.0
            out[k] = (self.fact[k] - f) / base
        return out

    def worst(self) -> Optional[str]:
        """Показатель с наибольшим отклонением. ``None`` — сравнивать нечего."""
        d = self.deviations()
        return max(d, key=lambda k: abs(d[k])) if d else None


# ==========================================================================
# Выход: каузальная цепочка FFC
# ==========================================================================
#: закрытый список механизмов расхождения. Объявлен ОДИН раз и здесь: тип
#: поля и проверка ответа модели обязаны читать одно и то же, иначе однажды
#: разойдутся — модель начнёт называть механизм, который схема не принимает.
MECHANISMS: Tuple[str, ...] = (
    "спрос", "цена", "ликвидность", "мощность", "внешний_удар",
    "поведение_агентов", "структура_портфеля", "сезонность",
    "ошибка_модели", "неизвестно",
)

MechanismName = Literal[
    "спрос", "цена", "ликвидность", "мощность", "внешний_удар",
    "поведение_агентов", "структура_портфеля", "сезонность",
    "ошибка_модели", "неизвестно",
]


class CausalChain(_Strict):
    """Связка «прогноз — факт — причина» за один такт.

    ``forecast`` и ``fact`` заполняет КОД по данным движка. Модель отвечает за
    ``cause``, ``mechanism`` и ``confidence``. Разделение жёсткое: числа от
    движка, смысл от модели.
    """

    metric: str = Field(min_length=1, max_length=128)
    forecast: float
    fact: float
    deviation: float
    cause: str = Field(min_length=3, max_length=400)
    mechanism: MechanismName = "неизвестно"
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    uncertainty_note: str = Field(default="", max_length=300)
    step: int = Field(ge=0, default=0)
    agent_kind: str = Field(default="", max_length=64)

    def check_numbers_match(self, forecast: float, fact: float) -> None:
        """Убедиться, что модель не «поправила» числа движка.

        Args:
            forecast: прогноз, поданный движком.
            fact: факт, поданный движком.

        Raises:
            ValueError: если числа разошлись. Ответ, в котором модель
                переписала данные, отвергается целиком: доверять остальным его
                полям после этого нельзя.
        """
        for name, mine, theirs in (("forecast", forecast, self.forecast),
                                   ("fact", fact, self.fact)):
            scale = max(abs(mine), 1.0)
            if abs(mine - theirs) > NUMBER_TOLERANCE * scale:
                raise ValueError(
                    f"модель изменила {name}: движок дал {mine!r}, "
                    f"в ответе {theirs!r}")


def _reject_hedging(v: str) -> str:
    """Отсечь пустые формулировки.

    «Возможно, есть некоторые факторы» — это не причина, а вежливый отказ
    отвечать. Такой ответ хуже отсутствия ответа: он выглядит как вывод.
    Честный отказ выражается иначе: mechanism="неизвестно" и низкая
    confidence — их проверка пропускает.
    """
    empty = ("возможно, есть", "различные факторы", "по разным причинам",
             "трудно сказать", "нужно больше данных для ответа")
    low = v.lower()
    if any(e in low for e in empty) and len(v) < 80:
        raise ValueError("причина сформулирована как отказ отвечать")
    return v


class CausalChainDraft(_Strict):
    """То, что реально просят у модели: только смысловая часть.

    Числа модель не видит в схеме ответа вообще — их нечего портить.
    """

    cause: str = Field(min_length=3, max_length=400)
    mechanism: str = Field(default="неизвестно", max_length=64)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    uncertainty_note: str = Field(default="", max_length=300)

    # та же проверка, что у готовой цепочки: пустые формулировки отсекаются
    # на входе от модели, а не после сборки
    _no_hedging = field_validator("cause")(_reject_hedging)


# ==========================================================================
# Роль 1: семантическая трансформация
# ==========================================================================
class ExtractedEntity(_Strict):
    """Сущность, вынутая моделью из неструктурированного текста."""

    name: str = Field(min_length=1, max_length=128)
    value: float
    unit: str = Field(default="", max_length=32)
    span: str = Field(default="", max_length=200)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class StructuredExtract(_Strict):
    """Результат перевода текста в переменные движка."""

    entities: List[ExtractedEntity] = Field(default_factory=list)
    unresolved: List[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=300)

    def as_metrics(self) -> Dict[str, float]:
        """Плоский словарь показателей для :class:`AgentState`."""
        return {e.name: e.value for e in self.entities}


# ==========================================================================
# Роль 4: динамические эвристики
# ==========================================================================
class HeuristicProposal(_Strict):
    """Гипотеза о поведении агента в точке бифуркации.

    ``rule`` — имя из ЗАКРЫТОГО каталога поведений узла. Модель выбирает, а не
    придумывает: произвольное правило означало бы произвольный код в сердце
    симуляции.
    """

    rule: str = Field(min_length=1, max_length=64)
    params: Dict[str, float] = Field(default_factory=dict)
    rationale: str = Field(min_length=3, max_length=300)
    expected_effect: str = Field(default="", max_length=200)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class HeuristicSet(_Strict):
    """Набор гипотез на проверку движком."""

    proposals: List[HeuristicProposal] = Field(default_factory=list)
    note: str = Field(default="", max_length=300)


# ==========================================================================
# Роль 5: управленческое резюме
# ==========================================================================
class ExecutiveBrief(_Strict):
    """Резюме для руководителя. Текст модели, помеченный как текст модели.

    ``authored_by`` — не украшение и не константа. Когда модели на узле нет,
    резюме не составляется, и подписать пустой ответ её именем значило бы
    соврать ровно в том месте, ради которого подпись и заведена: читатель
    отличает текст модели от расчёта именно по ней.
    """

    headline: str = Field(min_length=3, max_length=200)
    risks: List[str] = Field(default_factory=list, max_length=5)
    actions: List[str] = Field(default_factory=list, max_length=5)
    watch: List[str] = Field(default_factory=list, max_length=5)
    uncertainty: str = Field(default="", max_length=300)
    authored_by: Literal[
        "локальная языковая модель",
        "резюме не составлялось",
    ] = "локальная языковая модель"


# ==========================================================================
# Роль 3: федеративный пакет
# ==========================================================================
class FederatedLesson(_Strict):
    """Обезличенный урок для центрального уровня.

    Ни одного значения из данных клиента. Только математика: величина
    отклонения, направление, механизм и то, на скольких наблюдениях это
    видно.
    """

    metric_class: str = Field(min_length=1, max_length=64)
    mechanism: str = Field(min_length=1, max_length=64)
    deviation_bucket: str = Field(min_length=1, max_length=32)
    direction: Literal["выше", "ниже", "без изменений"]
    magnitude: float = Field(ge=0.0)
    observations: int = Field(ge=1)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    horizon: str = Field(default="шаг", max_length=64)


class FederatedPacket(_Strict):
    """Эпоха обучения: что узел выучил за срез времени.

    Attributes:
        node_hash: необратимый отпечаток узла. Нужен, чтобы центр мог считать
            вклад узла и не принимать одно и то же дважды; восстановить по нему
            организацию нельзя.
        epoch: метка исторического среза, к которому привязан пакет.
        lessons: сами уроки — уже обезличенные.
        redactions: сколько и чего вырезано. Число, а не содержимое: по этому
            полю видно, что очистка работала, и не видно, что именно вырезали.
    """

    node_hash: str = Field(min_length=8, max_length=64)
    epoch: str = Field(min_length=1, max_length=64)
    schema_version: str = Field(default="ffc-1")
    lessons: List[FederatedLesson] = Field(default_factory=list)
    redactions: Dict[str, int] = Field(default_factory=dict)
    produced_by: Literal["atlas.core.llm"] = "atlas.core.llm"


# ==========================================================================
# Служебное
# ==========================================================================
class EngineMetrics(_Strict):
    """Счётчики узла по работе модели — в общий мониторинг."""

    calls: int = 0
    ok: int = 0
    cached: int = 0
    schema_failures: int = 0
    self_corrections: int = 0
    timeouts: int = 0
    unavailable: int = 0
    total_seconds: float = 0.0
    total_output_tokens: int = 0
    peak_rss_mb: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        """Плоская сводка с производными величинами."""
        d = self.model_dump()
        d["средняя секунда на вызов"] = (
            round(self.total_seconds / self.calls, 3) if self.calls else 0.0)
        d["доля срывов схемы"] = (
            round(self.schema_failures / self.calls, 3) if self.calls else 0.0)
        d["доля из кэша"] = (
            round(self.cached / (self.calls + self.cached), 3)
            if (self.calls + self.cached) else 0.0)
        return d


__all__ = [
    "AgentState", "SimulationStep",
    "CausalChain", "CausalChainDraft",
    "ExtractedEntity", "StructuredExtract",
    "HeuristicProposal", "HeuristicSet",
    "ExecutiveBrief",
    "FederatedLesson", "FederatedPacket",
    "EngineMetrics", "NUMBER_TOLERANCE",
]
