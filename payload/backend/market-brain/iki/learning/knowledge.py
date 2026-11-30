# -*- coding: utf-8 -*-
"""Единица знания — то и только то, что копия Атласа отдаёт наружу.

Здесь проходит граница доверия всей федерации. Клиентская установка учится на
СВОИХ данных, но на центральный узел не уходит ни строки этих данных: уходит
вывод, сделанный из них. Разница принципиальная и легко теряется, поэтому она
закреплена структурой, а не договорённостью.

Что считается знанием (``kind``):

* ``pattern``      — найденная закономерность («канал X давит на метрику вниз»);
* ``causal``       — причинная связь с направлением и силой;
* ``strategy``     — стратегия прогноза, которая систематически работала;
* ``mistake``      — обнаруженная ошибка: где и почему модель промахивалась;
* ``confidence``   — поправка уверенности к уже известному утверждению;
* ``reasoning``    — улучшение хода рассуждения (какую ось проверять раньше).

Что знанием НЕ является и наружу не уходит НИКОГДА: значения метрик, имена
колонок, регионы, контрагенты, поставщики, суммы, идентификаторы записей,
заголовки документов. Проверяется в :mod:`federation`.

Каждая единица несёт ОПОРУ (``support``) и ПРОВЕРЯЕМОСТЬ (``falsifier``).
Утверждение без опоры — мнение; без фальсификатора — не проверяемо, а значит
не может быть ни подтверждено, ни опровергнуто чужим опытом, и в федерации
бесполезно.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

#: допустимые виды знания
KINDS = ("pattern", "causal", "strategy", "mistake", "confidence", "reasoning")

#: уровни зрелости знания. Намеренно те же три ступени, что у механизмов графа
#: (``iki.brain.schema``): федерация не заводит вторую, параллельную лестницу
#: уверенности — иначе появился бы обходной путь, по которому непроверенное
#: попадало бы в выдачу под видом «знания ядра».
OBSERVED = "observed"      # замечено на одной установке, не подтверждено
CORROBORATED = "corroborated"  # независимо подтверждено несколькими установками
CONTESTED = "contested"    # установки противоречат друг другу — это тоже знание
REFUTED = "refuted"        # опровергнуто исходами

LEVELS = (OBSERVED, CORROBORATED, CONTESTED, REFUTED)


def _stable_hash(payload: Dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


@dataclass
class Knowledge:
    """Одно извлечённое знание. Содержимое обезличено по построению."""

    kind: str                        # см. KINDS
    subject: str                     # о чём: канонический ключ, не текст клиента
    statement: str                   # утверждение на языке платформы
    direction: int = 0               # +1 | -1 | 0 — куда двигает
    magnitude: float = 0.0           # безразмерная сила (не деньги!)
    magnitude_sd: float = 0.0        # неопределённость силы
    #: сколько независимых исходов стоит за утверждением. Не число записей
    #: клиента — число ПОДТВЕРЖДЕНИЙ, то есть закрытых пар прогноз↔факт.
    support: int = 0
    #: доля подтверждений, где направление совпало
    hit_rate: float = 0.0
    #: чем это утверждение можно опровергнуть. Пусто → знание непроверяемо и
    #: в федерацию не принимается (см. :meth:`is_admissible`).
    falsifier: str = ""
    #: отрасль (одна из надгрупп каталога) — обобщение, не идентификатор
    industry: str = ""
    #: горизонт, на котором утверждение проверялось, в днях
    horizon_days: int = 0
    #: откуда опыт: live (реальные исходы клиента) | historical (симуляция)
    source: str = "live"
    level: str = OBSERVED
    #: сколько РАЗНЫХ установок подтвердили. Заполняется только ядром.
    instances: int = 1
    created_at: float = field(default_factory=time.time)
    knowledge_id: str = ""

    def __post_init__(self) -> None:
        if not self.knowledge_id:
            self.knowledge_id = self.content_id()

    def content_id(self) -> str:
        """Контент-адрес: одно и то же утверждение с разных установок получает
        ОДИН id — иначе ядро не смогло бы их сложить, и вместо подтверждения
        копились бы дубликаты.

        ``direction`` в идентичность НЕ входит намеренно. Идентичность — это
        «о чём утверждение», а знак — его содержание. Включи мы знак, две
        установки с противоположным выводом получили бы разные адреса, никогда
        бы не встретились, и противоречие — самый ценный сигнал федерации —
        осталось бы незамеченным: база тихо хранила бы оба взаимоисключающих
        утверждения как независимые знания.
        """
        return "k_" + _stable_hash({
            "kind": self.kind, "subject": self.subject,
            "horizon": self.horizon_days, "industry": self.industry,
        })[:16]

    @property
    def is_admissible(self) -> bool:
        """Годится ли знание для федерации.

        Три условия, и каждое отсекает свой класс мусора: неизвестный вид,
        отсутствие опоры (мнение) и отсутствие фальсификатора (непроверяемое).
        """
        return (self.kind in KINDS
                and bool(self.subject)
                and self.support > 0
                and bool(self.falsifier))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Knowledge":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class ConflictReport:
    """Разбор противоречия между установками — тоже знание, а не отказ.

    Если две копии на одинаковых условиях получили противоположный результат,
    это не повод выбрать «более уверенную». Это сигнал, что утверждение зависит
    от условия, которого нет в его формулировке, и правильный вывод — сузить
    область применения, а не усреднить знак.
    """

    knowledge_id: str
    subject: str
    positive_support: int = 0
    negative_support: int = 0
    positive_instances: int = 0
    negative_instances: int = 0
    resolution: str = ""            # corroborated | contested | refuted
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def merge_pair(a: Knowledge, b: Knowledge) -> Knowledge:
    """Слить два одинаковых по смыслу знания с РАЗНЫХ установок.

    Величина усредняется по опоре (утверждение, стоящее на сорока исходах,
    весит вчетверо больше стоящего на десяти), неопределённость берётся
    консервативно — БОЛЬШАЯ из двух, а не средняя: слияние не имеет права
    сделать оценку увереннее, чем самая осторожная из складываемых.
    """
    if a.knowledge_id != b.knowledge_id:
        raise ValueError("сливать можно только знания с одинаковым content-id")
    total = max(1, a.support + b.support)
    mag = (a.magnitude * a.support + b.magnitude * b.support) / total
    hit = (a.hit_rate * a.support + b.hit_rate * b.support) / total
    out = Knowledge.from_dict(a.to_dict())
    out.magnitude = round(mag, 6)
    out.magnitude_sd = round(max(a.magnitude_sd, b.magnitude_sd), 6)
    out.hit_rate = round(hit, 6)
    out.support = a.support + b.support
    out.instances = a.instances + b.instances
    # источник «historical» не должен затирать «live»: живой исход весомее
    out.source = "live" if "live" in (a.source, b.source) else a.source
    return out


__all__ = ["Knowledge", "ConflictReport", "merge_pair", "KINDS", "LEVELS",
           "OBSERVED", "CORROBORATED", "CONTESTED", "REFUTED"]
