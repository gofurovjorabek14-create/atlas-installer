"""L2 — мульти-линзовый ансамбль: 16 дисциплин как перспективы.

Каждая линза читает активный граф механизмов (своей дисциплины) и оценивает,
куда, по её мнению, сдвинется исход (доля «да») при данном сценарии. Мета-
рассуждатель сводит перспективы; **конфликт линз (разный знак) = сигнал**, а не
шум — он поднимается наверх как флаг и вход для предохранителей (L3).

Книжные механизмы живут в своём словаре (`adoption`, `reinforcing_feedback`,
`institution_quality`, …), не совпадающем с 6 рутами движка и его каналами.
Чтобы причинные/поведенческие/системные механизмы РЕАЛЬНО участвовали в оценке
сценария, линза распространяет возмущение сценария по книжному графу (модуль
:mod:`bindings`, где ключи книг приоритетнее канонических):

* **forward-поле** ``U[key]`` — знаковая активация, дошедшая до каждого ключа от
  впрыснутого сценария (bounded-hop, с затуханием — петли обратной связи конечны);
* **backward-усиление** ``D[key]`` — знаковая чувствительность доли «да» к единице
  активации в ключе (обратный проход от стоков к причинам);
* вклад ребра ``m`` в долю «да» = ``U[cause] · вес(m) · D[effect]`` — маржинальный
  поток через ИМЕННО это ребро; суммируется по дисциплине механизма.

Механизм, не связанный с возмущённым сценарием (``U[cause]≈0``) или не ведущий к
доле «да» (``D[effect]≈0``), вклада не даёт — логика/философия молчат честно, а
причинность/системы/поведение оживают ровно там, где книжная цепочка достигает
прогноза. Детерминированно, без сети.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from .schema import Mechanism
from . import bindings

#: роль дисциплины (Часть 5 брифинга) — для читаемого ярлыка перспективы
DISCIPLINE_NAME = {
    1: "Логика", 2: "Философия науки", 3: "Причинность", 4: "Вероятность",
    5: "Теория сложных систем", 6: "Статистика", 7: "Системное мышление",
    8: "Агентное моделирование", 9: "Экономика", 10: "Психология",
    11: "Поведенческая экономика", 12: "Социология", 13: "Политология",
    14: "Теория игр", 15: "ИИ", 16: "История цивилизаций",
}

_EPS = 1e-12
#: тиры, ВЛИЯЮЩИЕ на выдачу — candidate ИНЕРТЕН (жёсткий инвариант), retired исключён
_ACTIVE_TIERS = ("reference", "promoted")


@dataclass
class LensView:
    discipline: int
    name: str
    direction: int                  # -1 | 0 | +1 — ожидаемый сдвиг доли «да»
    magnitude: float = 0.0          # агрегированная |сила| перспективы
    reading: str = ""
    n_mechanisms: int = 0
    evidence: List[str] = field(default_factory=list)  # id механизмов

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _edge_weight(m: Mechanism) -> float:
    """Знаковый вес ребра: знак × |приор величины| (форма несётся знаком/хопами)."""
    mag = abs(m.magnitude) if m.magnitude is not None else 1.0
    return m.sign * mag


def _forward_field(mechs: List[Mechanism], seeds: Dict[str, float],
                   max_hops: int, damping: float) -> Dict[str, float]:
    """U[key]: активация сценария, дошедшая до каждого ключа (bounded-hop, затухание)."""
    adj: Dict[str, List[Mechanism]] = defaultdict(list)
    for m in mechs:
        adj[m.cause_key].append(m)
    field_u: Dict[str, float] = dict(seeds)
    frontier: Dict[str, float] = dict(seeds)
    for _ in range(max_hops):
        nxt: Dict[str, float] = defaultdict(float)
        for cause, level in sorted(frontier.items()):
            for m in adj.get(cause, ()):
                delta = damping * _edge_weight(m) * level
                if abs(delta) < _EPS:
                    continue
                nxt[m.effect_key] += delta
        if not nxt:
            break
        for k, v in nxt.items():
            field_u[k] = field_u.get(k, 0.0) + v
        frontier = nxt
    return field_u


def _backward_gain(mechs: List[Mechanism], max_hops: int, damping: float,
                   target_keys: Optional[Dict[str, float]] = None) -> Dict[str, float]:
    """D[key]: знаковая чувствительность СТОКА к активации в ключе (проход от стоков).

    По умолчанию сток — «доля да» Атласа (полярность книжных/канальных ключей из
    :func:`bindings.sink_polarity`, как раньше, БЕЗ ИЗМЕНЕНИЙ). Если передан
    ``target_keys`` (например, один конкретный gov-домен: ``{"gov.x.d00.outcome": 1.0}``),
    он ЗАМЕЩАЕТ полярность-по-умолчанию — так Метатрон спрашивает про ОДИН свой
    домен, а не про смесь всех 125 000 (см. iki.metatron.gov_scenario)."""
    adj_out: Dict[str, List[Mechanism]] = defaultdict(list)
    keys = set()
    for m in mechs:
        adj_out[m.cause_key].append(m)
        keys.add(m.cause_key)
        keys.add(m.effect_key)
    if target_keys is not None:
        base = {k: float(v) for k, v in target_keys.items() if abs(float(v)) > _EPS}
    else:
        base = {k: float(p) for k in keys for p in (bindings.sink_polarity(k),) if p}
    gain: Dict[str, float] = dict(base)
    frontier: Dict[str, float] = dict(base)
    for _ in range(max_hops):
        nxt: Dict[str, float] = defaultdict(float)
        for cause in sorted(adj_out.keys()):
            for m in adj_out[cause]:
                ge = frontier.get(m.effect_key, 0.0)
                if abs(ge) < _EPS:
                    continue
                nxt[cause] += damping * _edge_weight(m) * ge
        if not nxt:
            break
        for k, v in nxt.items():
            gain[k] = gain.get(k, 0.0) + v
        frontier = nxt
    return gain


def _contributions(mechs: List[Mechanism], roots: Dict[str, float],
                   target_keys: Optional[Dict[str, float]] = None
                   ) -> Tuple[Dict[int, float], Dict[int, List[str]]]:
    """Вклад каждого механизма в сток → сгруппировано по дисциплине.

    Вклад ребра = U[cause] · вес(m) · D[effect] — поток сценария через это ребро.
    ``target_keys`` — см. :func:`_backward_gain` (по умолчанию сток Атласа, БЕЗ ИЗМЕНЕНИЙ).
    """
    active = [m for m in mechs if m.confidence != "retired"]
    seeds = bindings.scenario_seeds(roots)
    field_u = _forward_field(active, seeds, bindings.MAX_HOPS, bindings.DAMPING)
    gain = _backward_gain(active, bindings.MAX_HOPS, bindings.DAMPING, target_keys=target_keys)
    by_disc: Dict[int, float] = defaultdict(float)
    evidence: Dict[int, List[str]] = defaultdict(list)
    for m in active:
        u = field_u.get(m.cause_key, 0.0)
        d = gain.get(m.effect_key, 0.0)
        if abs(u) < _EPS or abs(d) < _EPS:
            continue
        c = u * _edge_weight(m) * d
        if abs(c) < _EPS:
            continue
        by_disc[m.discipline] += c
        evidence[m.discipline].append(m.id)
    return by_disc, evidence


def per_mechanism_contributions(mechanisms: List[Mechanism],
                                roots: Dict[str, float]) -> Dict[str, float]:
    """Знаковый вклад КАЖДОГО механизма в долю «да» при данном сценарии.

    Тот же поток, что в линзах (U[cause]·вес·D[effect]), но не агрегируется по
    дисциплине — нужен для L4-атрибуции: сверки вклада механизма с реальным исходом.
    Работает и для книжных механизмов (их вклад ненулевой, когда причина достижима
    от возмущения сценария)."""
    active = [m for m in mechanisms if m.confidence in _ACTIVE_TIERS]
    seeds = bindings.scenario_seeds(roots)
    field_u = _forward_field(active, seeds, bindings.MAX_HOPS, bindings.DAMPING)
    gain = _backward_gain(active, bindings.MAX_HOPS, bindings.DAMPING)
    out: Dict[str, float] = {}
    for m in active:
        u = field_u.get(m.cause_key, 0.0)
        d = gain.get(m.effect_key, 0.0)
        out[m.id] = u * _edge_weight(m) * d
    return out


class Lens:
    """Перспектива одной дисциплины над активным графом механизмов."""

    def __init__(self, discipline: int):
        self.discipline = discipline
        self.name = DISCIPLINE_NAME.get(discipline, f"discipline_{discipline}")

    def view(self, mechanisms: List[Mechanism], net: float,
             evidence: List[str]) -> LensView:
        mine = [m for m in mechanisms
                if m.discipline == self.discipline and m.confidence != "retired"]
        if not mine:
            return LensView(self.discipline, self.name, 0, 0.0,
                            "нет активных механизмов этой дисциплины", 0, [])
        direction = 0 if abs(net) < 1e-9 else (1 if net > 0 else -1)
        word = {1: "рост", 0: "без сдвига", -1: "снижение"}[direction]
        return LensView(
            self.discipline, self.name, direction, abs(net),
            f"{self.name}: ожидает {word} доли «да» "
            f"({len(evidence)}/{len(mine)} механизмов активны)",
            len(mine), list(evidence))


def build_lenses(disciplines: Optional[List[int]] = None) -> List[Lens]:
    """16 линз (или подмножество)."""
    return [Lens(d) for d in (disciplines or list(range(1, 17)))]


def run_ensemble(mechanisms: List[Mechanism], roots: Dict[str, float],
                 disciplines: Optional[List[int]] = None,
                 target_keys: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Свести перспективы. Конфликт (есть и + и −) поднимается как сигнал.

    ``target_keys`` — необязательный явный сток (например, один gov-домен); по
    умолчанию ``None`` сохраняет прежнее поведение Атласа (сток = «доля да»)."""
    by_disc, evidence = _contributions(mechanisms, roots, target_keys=target_keys)
    lenses = build_lenses(disciplines)
    views = [ln.view(mechanisms, by_disc.get(ln.discipline, 0.0),
                     evidence.get(ln.discipline, []))
             for ln in lenses]
    active = [v for v in views if v.direction != 0]
    ups = [v for v in active if v.direction > 0]
    downs = [v for v in active if v.direction < 0]
    net = sum(v.direction * v.magnitude for v in active)
    consensus = 0 if abs(net) < 1e-9 else (1 if net > 0 else -1)
    conflict = bool(ups) and bool(downs)
    return {
        "consensus_direction": consensus,
        "conflict": conflict,
        "conflict_between": ([v.name for v in ups], [v.name for v in downs])
                            if conflict else None,
        "n_active_lenses": len(active),
        "views": [v.to_dict() for v in views if v.n_mechanisms > 0],
        "signal": ("конфликт перспектив — требует разбора (вход в предохранители)"
                   if conflict else "перспективы согласованы"),
    }


__all__ = ["Lens", "LensView", "build_lenses", "run_ensemble", "DISCIPLINE_NAME",
           "per_mechanism_contributions"]
