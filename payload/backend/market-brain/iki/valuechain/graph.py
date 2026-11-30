# -*- coding: utf-8 -*-
"""Граф цепочки добавленной стоимости и расчёт цепной реакции по нему.

==========================================================================
ЧТО ЭТО ЗА ГРАФ
==========================================================================

Узлы — показатели с привязкой к переделу: цена руды на добыче, ставка фрахта
в логистике, цена проката в переработке, отпускная цена станка на
производстве, полка в ритейле. Рёбра — ИЗМЕРЕННЫЕ переносы издержек: у
каждого свой срок и своя доля (:mod:`iki.valuechain.passthrough`).

Граф строится только из измеренного. Ребро, которое не подтвердилось на
данных, в граф не попадает — иначе каскад пойдёт по связям, которых нет, и
даст точное число про несуществующий мир. Отвергнутые рёбра при этом не
исчезают: они хранятся отдельно и видны, потому что «связь проверили и не
нашли» — это знание, а его отсутствие приводит к повторной проверке того же
через месяц.

==========================================================================
КАСКАД
==========================================================================

Толчок в одном узле расходится вниз по течению: доля доходит до соседа через
срок, от него дальше — со своей долей и своим сроком. Доли перемножаются,
сроки складываются. Подорожание руды на 20% при коэффициентах 0,5 и 0,4
доходит до полки как 20% × 0,5 × 0,4 = 4% через сумму сроков.

Два правила, без которых каскад врёт:

* **затухание.** Вклад, упавший ниже порога, дальше не идёт. Без этого
  цепочка тянется через десяток рёбер, накапливая доли процента, и выдаёт
  «эффект» там, где его нет;
* **один путь — один вклад.** Если до узла ведут несколько путей, берётся не
  сумма всех, а сумма по НЕПЕРЕСЕКАЮЩИМСЯ путям. Прямое ребро, дублирующее
  цепочку через посредника, сложилось бы само с собой и удвоило эффект.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import stages
from .passthrough import Passthrough

#: вклад слабее этого дальше не передаётся: доли процента, накопленные через
#: десяток рёбер, — это шум, выданный за расчёт
DAMPING_FLOOR = 0.005

#: глубже этого каскад не идёт. Цепочка длиннее пяти переделов физически не
#: бывает — их всего пять.
MAX_DEPTH = 5


@dataclass
class Node:
    """Узел графа: показатель на своём переделе."""

    key: str
    stage: str
    title: str = ""
    unit: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"узел": self.key, "передел": self.stage,
                "название": self.title, "единица": self.unit}


@dataclass
class Impact:
    """Что пришло в узел по итогам каскада."""

    node: str
    change: float
    lag_steps: int
    path: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"узел": self.node, "изменение": round(self.change, 4),
                "через шагов": self.lag_steps, "путь": list(self.path)}


class ValueChain:
    """Граф переделов: узлы, измеренные рёбра и каскад по ним."""

    def __init__(self) -> None:
        self.nodes: Dict[str, Node] = {}
        self.edges: List[Passthrough] = []
        #: проверенные и не подтвердившиеся — знание, которое нельзя терять
        self.rejected: List[Passthrough] = []

    # ------------------------------------------------------------- сборка
    def add_node(self, key: str, stage: str, *, title: str = "",
                 unit: str = "") -> Node:
        if stage not in stages.BY_KEY:
            raise KeyError(f"неизвестный передел: {stage}")
        node = Node(key=key, stage=stage, title=title or key, unit=unit)
        self.nodes[key] = node
        return node

    def add_edge(self, p: Passthrough) -> bool:
        """Добавить измеренный перенос. Неизмеренный уходит в отвергнутые.

        Returns:
            ``True``, если ребро попало в граф.
        """
        if p.cause not in self.nodes or p.effect not in self.nodes:
            p.verdict = "не подтвердилось"
            p.note = "один из концов ребра не объявлен узлом графа"
            self.rejected.append(p)
            return False
        if not p.usable:
            self.rejected.append(p)
            return False
        self.edges.append(p)
        return True

    def out_edges(self, node: str) -> List[Passthrough]:
        return [e for e in self.edges if e.cause == node]

    # ------------------------------------------------------------- каскад
    def cascade(self, source: str, change: float, *,
                floor: float = DAMPING_FLOOR,
                max_depth: int = MAX_DEPTH) -> List[Impact]:
        """Пустить толчок из узла и собрать, что дойдёт до остальных.

        Args:
            source: узел толчка.
            change: относительное изменение, например ``0.2`` для +20%.
            floor: ниже этого вклада дальше не идём.
            max_depth: предел длины пути.

        Returns:
            Что пришло в каждый достижимый узел, по убыванию величины. Узел,
            до которого дошло меньше порога, в списке не появится — это
            честнее, чем строка с нулём.
        """
        if source not in self.nodes:
            raise KeyError(f"узла нет в графе: {source}")

        best: Dict[str, Impact] = {}

        def walk(node: str, acc: float, lag: int, path: List[str],
                 seen: Set[str]) -> None:
            if len(path) > max_depth:
                return
            for e in self.out_edges(node):
                if e.effect in seen:
                    continue          # один путь — один вклад, без циклов
                contrib = acc * float(e.coefficient or 0.0)
                if abs(contrib) < floor:
                    continue          # затухло, дальше не тянем
                total_lag = lag + int(e.lag_steps or 0)
                nxt_path = path + [e.effect]
                prev = best.get(e.effect)
                # из нескольких путей до узла берётся самый сильный, а не
                # сумма: пути обычно пересекаются, и сумма считает один и тот
                # же перенос дважды
                if prev is None or abs(contrib) > abs(prev.change):
                    best[e.effect] = Impact(node=e.effect, change=contrib,
                                            lag_steps=total_lag,
                                            path=list(nxt_path))
                walk(e.effect, contrib, total_lag, nxt_path,
                     seen | {e.effect})

        walk(source, float(change), 0, [source], {source})
        return sorted(best.values(), key=lambda i: -abs(i.change))

    # ------------------------------------------------------------- отчёт
    def to_dict(self) -> Dict[str, Any]:
        return {
            "узлов": len(self.nodes),
            "рёбер измерено": len(self.edges),
            "рёбер отвергнуто": len(self.rejected),
            "узлы": [n.to_dict() for n in self.nodes.values()],
            "рёбра": [e.to_dict() for e in self.edges],
            "отвергнутые": [e.to_dict() for e in self.rejected],
        }

    def explain(self, source: str, change: float) -> str:
        """Каскад словами, с путём и сроком до каждого узла."""
        got = self.cascade(source, change)
        if not got:
            return (f"Толчок в «{source}» на {change * 100:+.0f}% ни до кого "
                    f"не доходит: измеренных рёбер вниз по цепочке нет либо "
                    f"вклад затухает раньше порога.")
        parts = [f"Толчок в «{source}» на {change * 100:+.0f}%:"]
        for i in got:
            way = " → ".join(i.path)
            parts.append(f"«{i.node}» {i.change * 100:+.1f}% через "
                         f"{i.lag_steps} шаг(ов) по пути {way}.")
        return " ".join(parts)


__all__ = ["Node", "Impact", "ValueChain", "DAMPING_FLOOR", "MAX_DEPTH"]
