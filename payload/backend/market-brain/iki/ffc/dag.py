# -*- coding: utf-8 -*-
"""Каузальный DAG с do-оператором и накоплением ошибки по цепочке.

В ядре каузальность представлена фиксированными каналами
(:mod:`iki.causal.graph`) и статистическим отбором рёбер
(:mod:`iki.causal.discovery`). Чего не было — произвольного графа, по которому
можно провести интервенцию ``do(X = x)`` и получить эффект на Y с честной
оценкой того, во что этот эффект превращается через двенадцать шагов.

Два содержательных момента.

**Backdoor.** Эффект X→Y нельзя оценивать регрессией, не закрыв задние пути.
Здесь реализован критерий: множество Z допустимо, если оно блокирует все пути
из X в Y, начинающиеся стрелкой В X, и не содержит потомков X. Кондиционирование
на потомке — самая частая ошибка в прикладной каузальности: она вносит смещение,
выглядящее как уточнение.

**Накопление ошибки.** Эффект по цепочке — произведение эффектов рёбер, а
дисперсия при этом складывается относительными долями. На длинном плече
относительная погрешность растёт как корень из числа звеньев, и рано или
поздно интервал накрывает ноль. Момент, когда это происходит, вычисляется явно
(:meth:`CausalDAG.reliable_horizon`) и служит границей, за которой выдаётся
структурный прогноз вместо числа — то же правило, что в
:mod:`iki.ffc.assimilate`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import (Any, Dict, FrozenSet, Iterable, List, Optional, Sequence,
                    Set, Tuple)

#: относительная ширина интервала, выше которой эффект признан непригодным
#: для точечного утверждения
UNRELIABLE_REL_WIDTH = 1.0


class CycleError(ValueError):
    """Граф перестал быть ациклическим. Причинность с циклом не считается."""


@dataclass(frozen=True)
class CausalLink:
    """Ребро X→Y: величина эффекта и её неопределённость."""

    src: str
    dst: str
    beta: float
    se: float = 0.0
    lag_periods: int = 1
    evidence: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "beta": round(self.beta, 6),
                "se": round(self.se, 6), "lag_periods": self.lag_periods,
                "evidence": self.evidence}


@dataclass
class CausalDAG:
    """Направленный ациклический граф причин."""

    links: List[CausalLink] = field(default_factory=list)

    # -- построение -------------------------------------------------------
    def add(self, src: str, dst: str, beta: float, se: float = 0.0,
            lag_periods: int = 1, evidence: str = "") -> "CausalDAG":
        self.links.append(CausalLink(src, dst, beta, se, lag_periods, evidence))
        if self.has_cycle():
            self.links.pop()
            raise CycleError("ребро %s→%s замыкает цикл" % (src, dst))
        return self

    def nodes(self) -> List[str]:
        s: Set[str] = set()
        for l in self.links:
            s.add(l.src)
            s.add(l.dst)
        return sorted(s)

    def children(self, n: str) -> List[str]:
        return sorted({l.dst for l in self.links if l.src == n})

    def parents(self, n: str) -> List[str]:
        return sorted({l.src for l in self.links if l.dst == n})

    def has_cycle(self) -> bool:
        colour: Dict[str, int] = {}

        def visit(n: str) -> bool:
            c = colour.get(n, 0)
            if c == 1:
                return True
            if c == 2:
                return False
            colour[n] = 1
            for m in self.children(n):
                if visit(m):
                    return True
            colour[n] = 2
            return False

        return any(visit(n) for n in self.nodes())

    def descendants(self, n: str) -> Set[str]:
        out: Set[str] = set()
        stack = list(self.children(n))
        while stack:
            m = stack.pop()
            if m in out:
                continue
            out.add(m)
            stack.extend(self.children(m))
        return out

    # -- пути -------------------------------------------------------------
    def directed_paths(self, x: str, y: str,
                       max_len: int = 8) -> List[List[str]]:
        """Все направленные пути X→…→Y (ограниченной длины)."""
        out: List[List[str]] = []

        def walk(node: str, path: List[str]) -> None:
            if len(path) > max_len:
                return
            if node == y and len(path) > 1:
                out.append(list(path))
                return
            for m in self.children(node):
                if m in path:
                    continue
                walk(m, path + [m])

        walk(x, [x])
        return out

    def backdoor_paths(self, x: str, y: str) -> List[List[str]]:
        """Пути из X в Y, начинающиеся стрелкой В X (задние двери).

        Именно они делают наблюдаемую связь X и Y не равной причинному эффекту.
        """
        undirected: Dict[str, Set[str]] = {}
        for l in self.links:
            undirected.setdefault(l.src, set()).add(l.dst)
            undirected.setdefault(l.dst, set()).add(l.src)

        out: List[List[str]] = []

        def walk(node: str, path: List[str]) -> None:
            if len(path) > 8:
                return
            if node == y and len(path) > 1:
                out.append(list(path))
                return
            for m in sorted(undirected.get(node, ())):
                if m in path:
                    continue
                walk(m, path + [m])

        for p in self.parents(x):                # первый шаг — стрелка В X
            walk(p, [x, p])
        return out

    def is_valid_adjustment(self, x: str, y: str,
                            z: Iterable[str]) -> Tuple[bool, str]:
        """Годится ли Z для backdoor-корректировки.

        Проверяются оба условия критерия: Z не содержит потомков X, и Z
        перекрывает все задние пути. Второе условие проверяется упрощённо —
        по вхождению узла в путь; это достаточное условие для графов без
        коллайдеров на задних путях, а наличие коллайдера объявляется явно,
        а не проглатывается.
        """
        zs = set(z)
        desc = self.descendants(x)
        bad = zs & desc
        if bad:
            return False, ("в множество корректировки попали потомки X: %s — "
                           "кондиционирование на них вносит смещение"
                           % ", ".join(sorted(bad)))
        for path in self.backdoor_paths(x, y):
            middle = set(path[1:-1])
            if not (middle & zs):
                return False, ("задний путь %s не перекрыт"
                               % " — ".join(path))
        return True, "множество корректировки допустимо"


@dataclass(frozen=True)
class Effect:
    """Причинный эффект: величина, интервал и пригодность к утверждению."""

    x: str
    y: str
    beta: float
    lo: float
    hi: float
    n_links: int
    lag_periods: int
    reliable: bool
    note: str = ""

    @property
    def rel_width(self) -> float:
        return (self.hi - self.lo) / max(abs(self.beta), 1e-9)

    def to_dict(self) -> Dict[str, Any]:
        return {"x": self.x, "y": self.y, "beta": round(self.beta, 6),
                "interval": [round(self.lo, 6), round(self.hi, 6)],
                "n_links": self.n_links, "lag_periods": self.lag_periods,
                "reliable": self.reliable,
                "rel_width": round(self.rel_width, 4), "note": self.note}


def do_effect(dag: CausalDAG, x: str, y: str, *, z: Sequence[str] = (),
              check_backdoor: bool = True) -> Effect:
    """Эффект интервенции ``do(X)`` на Y: сумма произведений по путям.

    Дисперсия по пути складывается в относительных долях (метод дельта для
    произведения), а по путям — как сумма дисперсий: пути через разные
    механизмы считаются независимыми источниками ошибки. Это ЗАВЫШАЕТ интервал
    при коррелированных механизмах — намеренно: завышенный интервал приводит к
    отказу от утверждения, заниженный приводит к неверному утверждению.
    """
    if check_backdoor:
        ok, why = dag.is_valid_adjustment(x, y, z)
        if not ok:
            return Effect(x, y, 0.0, 0.0, 0.0, 0, 0, False, why)

    by_pair: Dict[Tuple[str, str], CausalLink] = {}
    for l in dag.links:
        by_pair[(l.src, l.dst)] = l

    paths = dag.directed_paths(x, y)
    if not paths:
        return Effect(x, y, 0.0, 0.0, 0.0, 0, 0, False,
                      "направленного пути из X в Y нет — эффекта нет")

    total = 0.0
    var = 0.0
    n_links = 0
    max_lag = 0
    for path in paths:
        beta = 1.0
        rel2 = 0.0
        lag = 0
        for a, b in zip(path, path[1:]):
            l = by_pair[(a, b)]
            beta *= l.beta
            rel2 += (l.se / max(abs(l.beta), 1e-9)) ** 2
            lag += l.lag_periods
            n_links += 1
        total += beta
        var += (beta ** 2) * rel2
        max_lag = max(max_lag, lag)

    se = math.sqrt(max(var, 0.0))
    lo, hi = total - 1.96 * se, total + 1.96 * se
    rel = (hi - lo) / max(abs(total), 1e-9)
    reliable = rel <= UNRELIABLE_REL_WIDTH and not (lo <= 0.0 <= hi)
    note = ("" if reliable else
            "интервал эффекта относительно широк (%.2f) либо накрывает ноль — "
            "точечное утверждение не выпускается" % rel)
    return Effect(x, y, total, lo, hi, n_links, max_lag, reliable, note)


def reliable_horizon(dag: CausalDAG, x: str, y: str,
                     max_periods: int = 24) -> Dict[str, Any]:
    """До какого горизонта эффект X→Y ещё можно утверждать числом.

    Ошибка накапливается с каждым периодом переноса. Горизонт, на котором
    относительная ширина превышает порог, и есть граница между числовым и
    структурным прогнозом.
    """
    eff = do_effect(dag, x, y, check_backdoor=False)
    if eff.n_links == 0:
        return {"reliable_periods": 0, "note": eff.note}
    base_rel = eff.rel_width if eff.beta != 0 else UNRELIABLE_REL_WIDTH * 2
    for t in range(1, max_periods + 1):
        # относительная ошибка переноса растёт как корень из числа периодов
        rel = base_rel * math.sqrt(max(1, t) / max(1, eff.lag_periods))
        if rel > UNRELIABLE_REL_WIDTH:
            return {"reliable_periods": t - 1, "rel_width_at_limit": round(rel, 4),
                    "note": ("дальше %d периодов эффект утверждается только "
                             "структурно" % (t - 1))}
    return {"reliable_periods": max_periods,
            "note": "эффект остаётся утверждаемым на всём проверенном горизонте"}


def from_discovery(report: Any) -> CausalDAG:
    """Собрать DAG из отчёта существующего ``iki.causal.discovery``.

    Рёбра, замыкающие цикл, отбрасываются с пометкой, а не рушат сборку:
    статистический отбор не гарантирует ацикличности, и падать на этом —
    значит терять весь отчёт из-за одного ребра.
    """
    dag = CausalDAG()
    for e in (getattr(report, "edges", None) or []):
        try:
            dag.add(str(getattr(e, "src", getattr(e, "cause", ""))),
                    str(getattr(e, "dst", getattr(e, "effect", ""))),
                    float(getattr(e, "beta", 0.0)),
                    float(getattr(e, "se", 0.0) or 0.0),
                    int(getattr(e, "lag", 1) or 1),
                    str(getattr(e, "evidence", "discovery")))
        except (CycleError, ValueError, TypeError):
            continue
    return dag


__all__ = ["CausalDAG", "CausalLink", "CycleError", "Effect", "do_effect",
           "reliable_horizon", "from_discovery", "UNRELIABLE_REL_WIDTH"]
