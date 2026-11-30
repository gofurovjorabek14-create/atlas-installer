# -*- coding: utf-8 -*-
"""Пересекающиеся займы: сколько у заёмщика кредиторов, кроме нас.

Прямого способа узнать это нет — базы конкурентов закрыты, бюро покрывает
рынок неполно. Но есть три законных следа, каждый в собственных данных
кредитора:

1. **Анкетный** — заёмщик сам называет предыдущего кредитора при обращении;
2. **Поведенческий** — платёж дробится, приходит день в день с поступлением,
   переключается в режим минимума (см. :mod:`iki.groundtruth.scoring`);
3. **Сетевой** — заёмщики связаны поручительствами, адресами, работодателями,
   и уровень пересечений в СООБЩЕСТВЕ переносится на его участников.

Третий след — главный вклад модуля. Если по анкетам известно, что у 40%
сообщества есть заём в другой МФО, то для участника без анкеты это не «нет
данных», а «вероятность около 40%, скорректированная его поведением».

ЧТО ЗДЕСЬ НЕ ДЕЛАЕТСЯ: не запрашиваются и не хранятся данные о клиентах
конкурентов. Все рёбра строятся ВНУТРИ собственной базы кредитора, узлы —
псевдонимизированные ключи. Из графа нельзя восстановить портфель конкурента —
только оценить долю своих заёмщиков, у которых он есть.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

#: минимальный размер сообщества, при котором его статистика переносится
#: на участников. Меньше — это не сообщество, а несколько человек.
MIN_COMMUNITY = 8

#: веса рёбер по типу связи
EDGE_WEIGHTS = {"guarantor": 1.0, "employer": 0.6, "address": 0.4,
                "coborrower": 1.0}

#: предел итераций распространения меток
LABEL_ITERS = 20

#: доля узлов в крупнейшем сообществе, выше которой разбиение считается
#: выродившимся: одно сообщество на половину графа — это не сообщество
GIANT_SHARE = 0.5


@dataclass(frozen=True)
class Edge:
    a: str
    b: str
    kind: str

    @property
    def weight(self) -> float:
        return EDGE_WEIGHTS.get(self.kind, 0.2)


@dataclass
class BorrowerGraph:
    """Граф связей заёмщиков ВНУТРИ базы одного кредитора."""

    edges: List[Edge] = field(default_factory=list)
    _adj: Dict[str, Dict[str, float]] = field(default_factory=dict)

    def add(self, a: str, b: str, kind: str) -> None:
        if a == b or not a or not b:
            return
        self.edges.append(Edge(a, b, kind))
        w = EDGE_WEIGHTS.get(kind, 0.2)
        self._adj.setdefault(a, {})[b] = self._adj.setdefault(a, {}).get(b, 0.0) + w
        self._adj.setdefault(b, {})[a] = self._adj.setdefault(b, {}).get(a, 0.0) + w

    def nodes(self) -> List[str]:
        return sorted(self._adj)

    def neighbors(self, n: str) -> Dict[str, float]:
        return dict(self._adj.get(n, {}))

    def partition_quality(self) -> Dict[str, Any]:
        """Насколько разбиение вообще состоялось.

        Социальные графы почти всегда имеют гигантскую компоненту: заёмщики
        связаны через общих поручителей и смежных работодателей, и
        распространение меток даёт одно-два огромных «сообщества». Кластерный
        эффект внутри такого сообщества усредняется до нуля, и модель честно
        отвечает «кластерного риска нет» — хотя правильный ответ «разделить не
        удалось». Разница решающая, поэтому она измеряется числом.
        """
        labels = self.communities()
        if not labels:
            return {"n_nodes": 0, "n_communities": 0, "giant_share": 0.0,
                    "degenerate": True,
                    "note": "граф пуст — разбиение не строилось"}
        sizes: Dict[int, int] = {}
        for c in labels.values():
            sizes[c] = sizes.get(c, 0) + 1
        giant = max(sizes.values())
        share = giant / len(labels)
        degenerate = share >= GIANT_SHARE or len(sizes) < 3
        return {"n_nodes": len(labels), "n_communities": len(sizes),
                "giant_share": round(share, 4), "degenerate": degenerate,
                "note": ("разбиение выродилось: крупнейшее сообщество — %.0f%% "
                         "узлов; кластерный эффект по нему не оценивается, "
                         "группируйте по работодателю или адресу напрямую"
                         % (100 * share)) if degenerate else ""}

    def communities(self) -> Dict[str, int]:
        """Распространение меток с ДЕТЕРМИНИРОВАННЫМ порядком обхода.

        Случайный порядок дал бы разные сообщества при каждом запуске и,
        значит, разный риск у одного и того же заёмщика между прогонами —
        для кредитного решения это недопустимо.
        """
        nodes = self.nodes()
        label = {n: i for i, n in enumerate(nodes)}
        for _ in range(LABEL_ITERS):
            changed = False
            for n in nodes:                       # фиксированный порядок
                nb = self._adj.get(n, {})
                if not nb:
                    continue
                score: Dict[int, float] = {}
                for m, w in nb.items():
                    score[label[m]] = score.get(label[m], 0.0) + w
                best = min(sorted(score.items(), key=lambda kv: (-kv[1], kv[0])))[0]
                if best != label[n]:
                    label[n] = best
                    changed = True
            if not changed:
                break
        return label


@dataclass(frozen=True)
class OverlapEstimate:
    """Оценка вероятности параллельного займа у конкретного заёмщика."""

    borrower: str
    probability: float
    lo: float
    hi: float
    source: str            # declared | community | prior
    community_size: int
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"borrower": self.borrower,
                "probability": round(self.probability, 4),
                "interval": [round(self.lo, 4), round(self.hi, 4)],
                "source": self.source, "community_size": self.community_size,
                "note": self.note}


def _wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float, float]:
    """Интервал Уилсона — тот же приём, что в :mod:`iki.derive`."""
    if n <= 0:
        return 0.0, 0.0, 1.0
    p = k / n
    d = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0.0, centre - half), min(1.0, centre + half)


def estimate_overlap(graph: BorrowerGraph, declared: Dict[str, bool],
                     *, behavior_boost: Optional[Dict[str, float]] = None,
                     market_prior: float = 0.35) -> Dict[str, OverlapEstimate]:
    """Оценить долю заёмщиков с займами у других кредиторов.

    Args:
        graph: связи внутри собственной базы.
        declared: ``{borrower: есть_ли_заём_в_другой_МФО}`` из анкет — только
            те, кто ответил. Не ответившие в словаре отсутствуют.
        behavior_boost: сдвиг от поведения платежей, ``[-1, +1]``.
        market_prior: доля по рынку, когда нет ни анкеты, ни сообщества.

    Returns:
        Оценка на каждого узла графа И на каждого, кто есть в ``declared``.
    """
    labels = graph.communities()
    members: Dict[int, List[str]] = {}
    for n, c in labels.items():
        members.setdefault(c, []).append(n)

    comm_rate: Dict[int, Tuple[float, float, float, int]] = {}
    for c, ms in members.items():
        known = [declared[m] for m in ms if m in declared]
        if len(known) >= MIN_COMMUNITY:
            p, lo, hi = _wilson(sum(1 for x in known if x), len(known))
            comm_rate[c] = (p, lo, hi, len(ms))

    boost = behavior_boost or {}
    out: Dict[str, OverlapEstimate] = {}
    for n in sorted(set(graph.nodes()) | set(declared)):
        if n in declared:
            p = 1.0 if declared[n] else 0.0
            out[n] = OverlapEstimate(n, p, p, p, "declared",
                                     len(members.get(labels.get(n, -1), [])),
                                     "ответ заёмщика в анкете")
            continue
        c = labels.get(n)
        if c is not None and c in comm_rate:
            p, lo, hi, size = comm_rate[c]
            b = max(-1.0, min(1.0, float(boost.get(n, 0.0))))
            # поведение сдвигает оценку внутри интервала сообщества, но не
            # выводит за него: поведение — уточнение, а не самостоятельный факт
            p2 = min(hi, max(lo, p + b * (hi - lo) / 2.0))
            out[n] = OverlapEstimate(n, p2, lo, hi, "community", size,
                                     "перенос статистики сообщества (%d чел.)" % size)
        else:
            out[n] = OverlapEstimate(n, market_prior,
                                     max(0.0, market_prior - 0.25),
                                     min(1.0, market_prior + 0.25), "prior",
                                     len(members.get(c, [])) if c is not None else 0,
                                     "ни анкеты, ни сообщества — приор рынка")
    return out


@dataclass(frozen=True)
class ConcentrationAlert:
    """Кластерная концентрация: риск, который не виден поштучно."""

    community_id: int
    size: int
    exposure: float
    overlap_rate: float
    severity: str            # watch | high | critical

    def to_dict(self) -> Dict[str, Any]:
        return {"community_id": self.community_id, "size": self.size,
                "exposure": round(self.exposure, 2),
                "overlap_rate": round(self.overlap_rate, 4),
                "severity": self.severity}


def concentration(graph: BorrowerGraph, exposure: Dict[str, float],
                  overlaps: Dict[str, OverlapEstimate],
                  *, portfolio_total: float = 0.0,
                  watch_share: float = 0.03) -> List[ConcentrationAlert]:
    """Найти сообщества, где сосредоточен несоразмерный объём.

    Поштучный скоринг такой риск не видит принципиально: сорок займов на
    сотрудников одного работодателя выглядят как сорок независимых решений и
    являются одним.
    """
    labels = graph.communities()
    total = portfolio_total or sum(exposure.values()) or 1.0
    agg: Dict[int, Dict[str, Any]] = {}
    for n, c in labels.items():
        slot = agg.setdefault(c, {"size": 0, "exp": 0.0, "ov": []})
        slot["size"] += 1
        slot["exp"] += float(exposure.get(n, 0.0))
        est = overlaps.get(n)
        if est is not None:
            slot["ov"].append(est.probability)

    out: List[ConcentrationAlert] = []
    for c, s in sorted(agg.items()):
        if s["size"] < MIN_COMMUNITY:
            continue
        share = s["exp"] / total
        rate = (sum(s["ov"]) / len(s["ov"])) if s["ov"] else 0.0
        if share < watch_share:
            continue
        sev = "watch"
        if share >= watch_share * 2 or rate >= 0.5:
            sev = "high"
        if share >= watch_share * 4 and rate >= 0.5:
            sev = "critical"
        out.append(ConcentrationAlert(c, s["size"], s["exp"], rate, sev))
    out.sort(key=lambda a: (-a.exposure, a.community_id))
    return out


def build_from_loans(loans: Sequence[Dict[str, Any]]) -> BorrowerGraph:
    """Собрать граф из журнала выдач: поручители, работодатели, адреса.

    Ключи должны быть УЖЕ псевдонимизированы вызывающей стороной — модуль
    не принимает и не хеширует персональные данные сам, чтобы сырьё не могло
    оказаться здесь по недосмотру.
    """
    g = BorrowerGraph()
    by_employer: Dict[str, List[str]] = {}
    by_address: Dict[str, List[str]] = {}
    for row in loans:
        c = str(row.get("client_key", "") or "")
        if not c:
            continue
        for gk in (row.get("guarantors") or ()):
            g.add(c, str(gk), "guarantor")
        emp = str(row.get("employer_key", "") or "")
        if emp:
            by_employer.setdefault(emp, []).append(c)
        addr = str(row.get("address_key", "") or "")
        if addr:
            by_address.setdefault(addr, []).append(c)
    for group, kind in ((by_employer, "employer"), (by_address, "address")):
        for _key, members in sorted(group.items()):
            uniq = sorted(set(members))
            # звезда вокруг первого, а не клика: клика на работодателе из 500
            # человек даёт 125 тысяч рёбер и ложную плотность
            for m in uniq[1:]:
                g.add(uniq[0], m, kind)
    return g


__all__ = ["Edge", "BorrowerGraph", "OverlapEstimate", "estimate_overlap",
           "ConcentrationAlert", "concentration", "build_from_loans",
           "MIN_COMMUNITY", "EDGE_WEIGHTS", "GIANT_SHARE"]
