"""Схемы данных «Мозга» (L0) — граф механизмов, уроки, методы, провенанс.

Плоские dataclasses с ``to_dict``/``from_dict`` по образцу :mod:`iki.models` и
:mod:`iki.decision.model` — компактный детерминированный JSON, построчное NDJSON.
Ничего тяжёлого на импорте: только stdlib, чтобы фасад ``iki.brain`` оставался
дешёвым и при выключенном флаге пакет вообще не тянулся.

Центральные инварианты (жёсткие принципы 3.4 и 4 брифинга):

* всё, что произвёл Claude (дистилляция книг ИЛИ рабочий урок), входит как
  ``candidate`` — низкая уверенность, провенанс «не проверено», НЕ влияет на выдачу;
* лестница промоции строго однонаправленна:
  ``candidate → reference → promoted`` (и из любого уровня → ``retired``);
* ``reference`` присваивается только после эпистемических предохранителей (L3);
  ``promoted`` — только после подтверждения реальными исходами леджера (L4).
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


# ==========================================================================
# Лестница уверенности
# ==========================================================================
CANDIDATE = "candidate"   # дистиллировано/научено, НЕ проверено; инертно
REFERENCE = "reference"   # пережило L3-предохранители; исхода ещё нет
PROMOTED = "promoted"     # подтверждено реальными исходами леджера
RETIRED = "retired"       # снято предохранителями или опровергнуто исходом

#: порядок «силы» уровня (для сравнения/сортировки)
LEVEL_ORDER = {CANDIDATE: 0, REFERENCE: 1, PROMOTED: 2, RETIRED: -1}

#: разрешённые переходы — только вперёд по лестнице, либо в retired
_ALLOWED = {
    CANDIDATE: {REFERENCE, RETIRED},
    REFERENCE: {PROMOTED, RETIRED},
    PROMOTED: {RETIRED},
    RETIRED: set(),
}


def can_transition(src: str, dst: str) -> bool:
    """Легален ли переход уровня уверенности (иначе — самообман через чёрный ход)."""
    if src == dst:
        return True
    return dst in _ALLOWED.get(src, set())


def _stable_hash(payload: Dict[str, Any]) -> str:
    """Стабильный md5 канонизированного JSON (детерминизм, без времени)."""
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


# ==========================================================================
# Провенанс — откуда знание и кем/когда извлечено
# ==========================================================================
#: origin: book_distill | claude_lesson | code_theory | discovery | manual |
#: claude_domain_synthesis (структурная развёртка уже сгенерированного каталога
#: доменов в рёбра графа — см. iki.brain.gov_domains; не книга и не рабочий урок)
@dataclass
class Provenance:
    origin: str
    source_ref: str = ""       # "Pearl 2009 §3.4" | scenario_id | "engine/graph.py"
    extractor: str = ""        # "claude-opus-4-8@build:<hash>" | "human" | "discovery@cd.."
    extracted_at: float = 0.0
    verified_by: str = "none"  # none | outcomes | human
    evidence_refs: List[str] = field(default_factory=list)  # prediction_id, id уроков
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Provenance":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


# ==========================================================================
# Механизм — ребро графа механизмов/приоров (центральная структура L0)
# ==========================================================================
@dataclass
class Mechanism:
    """Причинно-следственное ребро с механизмом, приором и провенансом."""

    cause_key: str            # каноничный ключ; роднится с graph.ROOT_KEYS/каналами
    effect_key: str
    discipline: int           # 1..16 (см. Часть 5 брифинга)
    mtype: str = "generic"    # economic|psychological|behavioral|social|political|game|systemic|logical
    sign: int = 0             # +1 | -1 | 0 (неоднозначно/условно)
    form: str = "linear"      # linear|log|threshold|saturating|feedback|mediated
    magnitude: Optional[float] = None      # приор величины/эластичности
    magnitude_sd: Optional[float] = None   # байесова неопределённость приора
    scope: Dict[str, Any] = field(default_factory=dict)  # geo/режим/семейство
    confidence: str = CANDIDATE            # старт всегда candidate
    provenance: Provenance = field(default_factory=lambda: Provenance("manual"))
    safeguard_report: Dict[str, Any] = field(default_factory=dict)
    model_version: str = "neutral"
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = self.content_id()

    def content_id(self) -> str:
        """Контент-адрес: одинаковое ребро (причина/следствие/дисциплина/форма)
        всегда даёт один id — идемпотентная запись, дедуп разных провенансов."""
        return "m_" + _stable_hash({
            "cause": self.cause_key, "effect": self.effect_key,
            "discipline": self.discipline, "form": self.form,
        })[:14]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["provenance"] = self.provenance.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Mechanism":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kw = {k: v for k, v in d.items() if k in known}
        if isinstance(kw.get("provenance"), dict):
            kw["provenance"] = Provenance.from_dict(kw["provenance"])
        return cls(**kw)


# ==========================================================================
# Урок — захваченный рабочий вывод Claude (петля ученичества, L4)
# ==========================================================================
@dataclass
class Lesson:
    call_site: str                 # "analyst.form_hypotheses" | "analyst.frame_what_if" ...
    scenario_hash: str = ""        # decision.model.scenario_hash — мемоизация
    input_digest: str = ""
    structured_output: Dict[str, Any] = field(default_factory=dict)
    lenses_used: List[int] = field(default_factory=list)      # дисциплины
    mechanisms_touched: List[str] = field(default_factory=list)  # id механизмов
    confidence: str = CANDIDATE    # старт candidate
    provenance: Provenance = field(
        default_factory=lambda: Provenance("claude_lesson", verified_by="none"))
    created_at: float = field(default_factory=time.time)
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = self.content_id()

    def content_id(self) -> str:
        return "l_" + _stable_hash({
            "call_site": self.call_site, "scenario_hash": self.scenario_hash,
            "input_digest": self.input_digest,
        })[:14]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["provenance"] = self.provenance.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Lesson":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kw = {k: v for k, v in d.items() if k in known}
        if isinstance(kw.get("provenance"), dict):
            kw["provenance"] = Provenance.from_dict(kw["provenance"])
        return cls(**kw)


# ==========================================================================
# Метод — исполняемый метод библиотеки (L0)
# ==========================================================================
@dataclass
class MethodSpec:
    """Дескриптор исполняемого метода: код верифицируется тестами, не исходами.

    Провенанс книги — документирующий (из какой дисциплины пришёл метод), он не
    участвует в вычислении. ``fn_ref`` — путь к чистой детерминированной функции.
    """

    name: str
    discipline: int
    fn_ref: str = ""
    role: str = "method"       # method | safeguard | prior | meta (Часть 5 брифинга)
    provenance: Provenance = field(
        default_factory=lambda: Provenance("code_theory"))
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["provenance"] = self.provenance.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MethodSpec":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kw = {k: v for k, v in d.items() if k in known}
        if isinstance(kw.get("provenance"), dict):
            kw["provenance"] = Provenance.from_dict(kw["provenance"])
        return cls(**kw)


__all__ = [
    "CANDIDATE", "REFERENCE", "PROMOTED", "RETIRED", "LEVEL_ORDER",
    "can_transition", "Provenance", "Mechanism", "Lesson", "MethodSpec",
]
