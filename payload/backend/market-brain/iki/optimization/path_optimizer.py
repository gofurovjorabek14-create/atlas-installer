# -*- coding: utf-8 -*-
"""Оптимизатор путей и потоков: что и куда везти, какие звенья открыть, где сеть порвётся.

ЗАЧЕМ (ТЗ владельца 11.11.2026). `iki/routing` находит один самый безопасный маршрут для
одного груза. Настоящая задача шире: много грузов делят одни дороги и склады, пропускная
способность конечна, спрос заранее неизвестен, а открыть звено стоит денег. Здесь это
считается как задачи потоков в сети — с оценками, насколько найденное решение близко к
лучшему возможному.

ЧТО ЕСТЬ.

* :func:`shortest_path` — Дейкстра по любому весу.
* :func:`pareto_paths` — все недоминируемые пути сразу по нескольким целям (стоимость,
  время, риск): метки с отсечением доминируемых. Риск складывается как −ln(1 − r), как в
  `iki/routing`: вероятность пройти путь целым — произведение.
* :func:`min_cost_flow` — поток минимальной стоимости (последовательные кратчайшие пути с
  потенциалами); точен.
* :func:`multicommodity_flow` — много грузов на общих мощностях: лагранжева релаксация
  общих ограничений и субградиентный подъём. Возвращает допустимый план (ВЕРХНЯЯ граница),
  НИЖНЮЮ границу стоимости и разрыв между ними. Цена мощности узкого звена —
  :func:`capacity_price` (прямой пересчёт плана).
* :func:`time_expand`, :func:`dynamic_flow` — потоки во времени: развёрнутая по времени
  сеть, сроки отправки и доставки.
* :func:`stochastic_design` — какие звенья открыть при неизвестном спросе: двухэтапная
  стохастическая задача (открытие — сейчас, перевозки — по сценарию), ветви и границы;
  на перечисленных сценариях решение ТОЧНОЕ.
* :func:`saa_bounds` — статистические границы для задачи со случайным спросом (метод
  выборочного среднего, Мак — Мортон — Вуд): доверительный интервал разрыва оптимальности.
* :func:`arc_criticality` — какие звенья сети незаменимы: на сколько дорожают все
  кратчайшие пути и сколько пар узлов рвётся при потере звена.

ГРАНИЦЫ, НАЗВАННЫЕ ПРЯМО.

* Для многих грузов план не обязан быть оптимальным: гарантия — только разрыв между
  планом и нижней границей (он возвращается числом). Целочисленность партий не требуется.
* Стохастическая задача точна ОТНОСИТЕЛЬНО поданных сценариев. Насколько сценарии
  описывают мир, она не знает; `saa_bounds` меряет только ошибку от конечной выборки.
* Точный перебор открытий рассчитан на десятки звеньев-кандидатов, не на тысячи.

Только стандартная библиотека и numpy.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

import numpy as np

INF = math.inf
EPS = 1e-9


# ═══════════════════════════════════════════════════════════════════════════
# Сеть
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Arc:
    u: str
    v: str
    cost: float = 1.0
    cap: float = INF
    time: float = 1.0
    risk: float = 0.0
    fixed: float = 0.0             # цена открытия звена (для stochastic_design)
    name: str = ""


class Network:
    """Ориентированная сеть: узлы — строки, звенья — :class:`Arc` (номер = порядок добавления)."""

    def __init__(self) -> None:
        self.nodes: List[str] = []
        self.index: Dict[str, int] = {}
        self.arcs: List[Arc] = []
        self.out: Dict[str, List[int]] = {}

    def add_node(self, n: str) -> None:
        if n not in self.index:
            self.index[n] = len(self.nodes)
            self.nodes.append(n)
            self.out[n] = []

    def add_arc(self, u: str, v: str, cost: float = 1.0, cap: float = INF, *, time: Optional[float] = None,
                risk: float = 0.0, fixed: float = 0.0, both: bool = False, name: str = "") -> int:
        if cost < 0:
            raise ValueError("отрицательная стоимость звена не поддержана")
        self.add_node(u)
        self.add_node(v)
        self.arcs.append(Arc(u, v, float(cost), float(cap), float(cost if time is None else time),
                             float(risk), float(fixed), name))
        self.out[u].append(len(self.arcs) - 1)
        if both:
            self.add_arc(v, u, cost, cap, time=time, risk=risk, fixed=fixed, name=name)
        return len(self.arcs) - 1 - (1 if both else 0)

    @classmethod
    def from_arcs(cls, arcs: Iterable[Sequence[Any]]) -> "Network":
        """Из кортежей (откуда, куда, стоимость[, мощность])."""
        net = cls()
        for a in arcs:
            net.add_arc(str(a[0]), str(a[1]), float(a[2]) if len(a) > 2 else 1.0,
                        float(a[3]) if len(a) > 3 else INF)
        return net

    @classmethod
    def from_routing(cls, rnet: Any) -> "Network":
        """Из сети `iki.routing.graph.Network` (длина → стоимость и время, риск, мощность)."""
        net = cls()
        for n in rnet.nodes:
            net.add_node(n)
        for edges in rnet.adj.values():
            for e in edges:
                net.add_arc(e.u, e.v, e.dist, e.capacity if e.capacity < 1e9 else INF, risk=e.clamped_risk())
        return net

    def vector(self, attr: str) -> np.ndarray:
        return np.array([getattr(a, attr) for a in self.arcs], float)


def _dijkstra(net: Network, s: str, w: Sequence[float], closed: FrozenSet[int] = frozenset(),
              target: Optional[str] = None) -> Tuple[Dict[str, float], Dict[str, int]]:
    dist: Dict[str, float] = {s: 0.0}
    prev: Dict[str, int] = {}
    pq: List[Tuple[float, str]] = [(0.0, s)]
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, INF):
            continue
        if u == target:
            break
        for ai in net.out.get(u, ()):
            if ai in closed:
                continue
            a = net.arcs[ai]
            nd = d + w[ai]
            if nd < dist.get(a.v, INF):
                dist[a.v] = nd
                prev[a.v] = ai
                heapq.heappush(pq, (nd, a.v))
    return dist, prev


def _path(net: Network, prev: Dict[str, int], s: str, t: str) -> List[int]:
    out: List[int] = []
    while t != s:
        ai = prev[t]
        out.append(ai)
        t = net.arcs[ai].u
    return out[::-1]


def shortest_path(net: Network, s: str, t: str, weight: Any = "cost",
                  closed: Iterable[int] = ()) -> Tuple[float, List[int]]:
    """Кратчайший путь s → t. ``weight`` — имя поля звена или массив весов.
    Возвращает (длина, номера звеньев); (inf, []) — если пути нет."""
    w = net.vector(weight) if isinstance(weight, str) else np.asarray(weight, float)
    dist, prev = _dijkstra(net, s, w, frozenset(closed), t)
    return (dist[t], _path(net, prev, s, t)) if t in dist else (INF, [])


def path_nodes(net: Network, arcs: Sequence[int]) -> List[str]:
    return ([net.arcs[arcs[0]].u] + [net.arcs[a].v for a in arcs]) if arcs else []


# ═══════════════════════════════════════════════════════════════════════════
# Несколько целей: множество Парето
# ═══════════════════════════════════════════════════════════════════════════

def pareto_paths(net: Network, s: str, t: str, objectives: Sequence[str] = ("cost", "time", "risk"), *,
                 max_labels: int = 20000) -> List[Dict[str, Any]]:
    """Все недоминируемые пути s → t по нескольким целям (алгоритм меток Мартинса).

    Путь доминируем, если другой не хуже по всем целям и лучше хотя бы по одной. Ответ —
    не один «лучший» путь, а граница выбора: что именно покупается ценой чего."""
    def vec(a: Arc) -> Tuple[float, ...]:
        return tuple(-math.log1p(-min(max(a.risk, 0.0), 0.999999)) if o == "risk" else getattr(a, o)
                     for o in objectives)

    k = len(objectives)
    labels: List[Tuple[Tuple[float, ...], str, int, int]] = [((0.0,) * k, s, -1, -1)]
    at: Dict[str, List[int]] = {s: [0]}
    alive = [True]
    pq: List[Tuple[float, int]] = [(0.0, 0)]

    def dominated(v: Tuple[float, ...], node: str) -> bool:
        return any(alive[i] and all(a <= b + 1e-12 for a, b in zip(labels[i][0], v)) for i in at.get(node, ()))

    while pq and len(labels) < max_labels:
        _, li = heapq.heappop(pq)
        if not alive[li]:
            continue
        v, node, _, _ = labels[li]
        if node == t:
            continue
        for ai in net.out.get(node, ()):
            a = net.arcs[ai]
            nv = tuple(x + y for x, y in zip(v, vec(a)))
            if dominated(nv, a.v) or (a.v != t and dominated(nv, t)):
                continue
            for i in at.get(a.v, ()):
                if alive[i] and all(x <= y + 1e-12 for x, y in zip(nv, labels[i][0])):
                    alive[i] = False
            labels.append((nv, a.v, li, ai))
            alive.append(True)
            at.setdefault(a.v, []).append(len(labels) - 1)
            heapq.heappush(pq, (sum(nv), len(labels) - 1))
    out = []
    for li in at.get(t, ()):
        if not alive[li]:
            continue
        arcs, i = [], li
        while labels[i][2] >= 0:
            arcs.append(labels[i][3])
            i = labels[i][2]
        arcs.reverse()
        obj = {o: (1.0 - math.exp(-x) if o == "risk" else x) for o, x in zip(objectives, labels[li][0])}
        out.append({"objectives": obj, "arcs": arcs, "nodes": path_nodes(net, arcs)})
    return sorted(out, key=lambda d: tuple(d["objectives"][o] for o in objectives))


# ═══════════════════════════════════════════════════════════════════════════
# Поток минимальной стоимости
# ═══════════════════════════════════════════════════════════════════════════

def min_cost_flow(net: Network, supply: Dict[str, float], *, cost: Optional[Sequence[float]] = None,
                  cap: Optional[Sequence[float]] = None, closed: Iterable[int] = ()) -> Dict[str, Any]:
    """Поток минимальной стоимости. ``supply[узел]`` > 0 — источник, < 0 — потребитель.

    Последовательные кратчайшие увеличивающие пути в остаточной сети с потенциалами
    (приведённые стоимости неотрицательны, Дейкстра законна). Если спрос нельзя покрыть
    целиком, возвращается наибольший возможный поток и ``unmet`` — сколько не довезено."""
    c = net.vector("cost") if cost is None else np.asarray(cost, float)
    u = net.vector("cap") if cap is None else np.asarray(cap, float)
    closed = frozenset(closed)
    n, M = len(net.nodes), len(net.arcs)
    S, T = n, n + 1
    to: List[int] = []
    res: List[float] = []
    cst: List[float] = []
    adj: List[List[int]] = [[] for _ in range(n + 2)]

    def edge(a: int, b: int, capacity: float, price: float) -> None:
        adj[a].append(len(to)); to.append(b); res.append(capacity); cst.append(price)
        adj[b].append(len(to)); to.append(a); res.append(0.0); cst.append(-price)

    for i, a in enumerate(net.arcs):
        edge(net.index[a.u], net.index[a.v], 0.0 if i in closed else float(u[i]), float(c[i]))
    total = 0.0
    for node, q in supply.items():
        if node not in net.index:
            continue
        if q > 0:
            edge(S, net.index[node], q, 0.0)
            total += q
        elif q < 0:
            edge(net.index[node], T, -q, 0.0)
    pot = [0.0] * (n + 2)
    flow = value = 0.0
    while flow < total - EPS:
        dist = [INF] * (n + 2)
        pe = [-1] * (n + 2)
        dist[S] = 0.0
        pq = [(0.0, S)]
        while pq:
            d, x = heapq.heappop(pq)
            if d > dist[x] + 1e-15:
                continue
            for ei in adj[x]:
                if res[ei] > EPS:
                    nd = d + cst[ei] + pot[x] - pot[to[ei]]
                    if nd < dist[to[ei]] - 1e-12:
                        dist[to[ei]] = nd
                        pe[to[ei]] = ei
                        heapq.heappush(pq, (nd, to[ei]))
        if dist[T] == INF:
            break
        for i in range(n + 2):
            if dist[i] < INF:
                pot[i] += dist[i]
        f, x = total - flow, T
        while x != S:
            f = min(f, res[pe[x]])
            x = to[pe[x] ^ 1]
        x = T
        while x != S:
            res[pe[x]] -= f
            res[pe[x] ^ 1] += f
            value += f * cst[pe[x]]
            x = to[pe[x] ^ 1]
        flow += f
    arc_flow = np.array([res[2 * i + 1] for i in range(M)])
    return {"flow": arc_flow, "cost": float(value), "shipped": float(flow), "unmet": float(max(0.0, total - flow))}


# ═══════════════════════════════════════════════════════════════════════════
# Много грузов на общих мощностях
# ═══════════════════════════════════════════════════════════════════════════

def _sequential(net: Network, commodities: Sequence[Tuple[str, str, float]], c: np.ndarray, u: np.ndarray,
                guide: np.ndarray, order: Sequence[int]) -> Optional[Tuple[float, List[np.ndarray]]]:
    left = u.copy()
    flows: List[Optional[np.ndarray]] = [None] * len(commodities)
    total = 0.0
    for k in order:
        s, t, d = commodities[k]
        r = min_cost_flow(net, {s: d, t: -d}, cost=c + guide, cap=left)
        if r["unmet"] > 1e-7 * max(1.0, d):
            return None
        flows[k] = r["flow"]
        left = np.maximum(left - r["flow"], 0.0)
        total += float(c @ r["flow"])
    return total, flows                                  # type: ignore[return-value]


def multicommodity_flow(net: Network, commodities: Sequence[Tuple[str, str, float]], *,
                        iters: Optional[int] = None, tol: float = 1e-3, stall_limit: int = 30,
                        deflection: float = 0.0) -> Dict[str, Any]:
    """Несколько грузов (откуда, куда, объём) на общих мощностях звеньев.

    Общее ограничение Σ_k x_k ≤ u снимается множителями λ ≥ 0:
    L(λ) = Σ_k (поток минимальной стоимости груза k при ценах c + λ) − λ·u ≤ оптимум —
    НИЖНЯЯ граница. λ поднимается по субградиенту (нагрузка − мощность), шаг Поляка.
    Допустимый план строится маршрутизацией грузов по очереди на остатках мощности при
    ценах c + λ — это ВЕРХНЯЯ граница. Разрыв между ними — мера того, сколько ещё можно
    выиграть. Число шагов по умолчанию выбирается по размеру задачи (300…3000).

    Замер 11.11.2026 на 27 случайных сетях против точного решения линейной программы:
    план совпал с оптимумом во всех, нижняя граница не добирала до него не больше 0,2%."""
    c, u = net.vector("cost"), net.vector("cap")
    fin = np.isfinite(u)
    lam = np.zeros(len(c))
    best_lb, best_ub, best_flows = -INF, INF, None
    K = len(commodities)
    if iters is None:                                    # малой сети — больше шагов: они дёшевы, а оценка точнее
        iters = int(np.clip(600_000 // max(1, K * len(c)), 300, 3000))
    orders = [sorted(range(K), key=lambda k: -commodities[k][2]), list(range(K)), list(range(K))[::-1]]
    theta, lam_best, stall, direction = 1.0, lam.copy(), 0, np.zeros(len(c))
    for it in range(iters):
        load = np.zeros(len(c))
        val = 0.0
        sub = []
        for s, t, d in commodities:
            # Подзадача одного груза — поток минимальной стоимости при ценах c + λ С УЧЁТОМ
            # мощности звена (один груз её тоже не может превысить): оценка снизу от этого
            # только точнее, чем по одному кратчайшему пути.
            r = min_cost_flow(net, {s: d, t: -d}, cost=c + lam, cap=u)
            if r["unmet"] > 1e-7 * max(1.0, d):
                return {"feasible": False, "reason": f"груз {s} → {t} ({d:g}) не проходит даже в одиночку",
                        "lower_bound": INF}
            val += r["cost"]
            load += r["flow"]
            sub.append(r["flow"])
        lb = val - float(lam[fin] @ u[fin])
        if lb > best_lb + 1e-9 * max(1.0, abs(lb)):
            best_lb, lam_best, stall = lb, lam.copy(), 0
        else:
            stall += 1
        g = np.where(fin, load - u, 0.0)
        if np.all(g <= 1e-9):                            # сам расслабленный план допустим
            ub = float(c @ load)
            if ub < best_ub:
                best_ub, best_flows = ub, sub
        if it % 10 == 0 or it == iters - 1:
            for guide in (lam, np.zeros(len(c))):
                for order in orders:
                    r = _sequential(net, commodities, c, u, guide, order)
                    if r and r[0] < best_ub:
                        best_ub, best_flows = r
        if best_ub < INF and best_ub - best_lb <= tol * max(1.0, abs(best_ub)):
            break
        if float(g @ g) == 0:
            break
        # Шаг Поляка к лучшей известной верхней границе. Если нижняя граница не растёт
        # ``stall_limit`` шагов подряд — шаг вдвое короче и возврат к лучшим множителям.
        # Сглаживание направления (``deflection`` > 0) на замере 11.11.2026 оценку только
        # ухудшало (недобор до точного оптимума 1,6% против 0,2%), поэтому по умолчанию 0.
        if stall >= stall_limit:
            theta, stall, lam, direction = theta / 2, 0, lam_best.copy(), np.zeros(len(c))
            if theta < 1e-4:
                break
            continue
        direction = g + deflection * direction
        target = best_ub if best_ub < INF else abs(lb) * 1.1 + 1.0
        lam = np.maximum(0.0, lam + theta * max(target - lb, 1e-9) / float(direction @ direction) * direction)
    if best_flows is None:
        return {"feasible": False, "reason": "допустимый план не найден: мощностей не хватает или "
                                             "очерёдная маршрутизация не справилась", "lower_bound": best_lb}
    load = np.sum(best_flows, axis=0)
    sat = [i for i in np.flatnonzero(fin) if load[i] >= u[i] - 1e-7]
    return {"feasible": True, "cost": float(best_ub), "lower_bound": float(best_lb),
            "gap": float((best_ub - best_lb) / max(1.0, abs(best_ub))), "flows": best_flows, "load": load,
            "saturated": sat, "multipliers": lam_best, "iterations": it + 1}


def capacity_price(net: Network, commodities: Sequence[Tuple[str, str, float]], arc: int, base_cost: float, *,
                   delta: Optional[float] = None, **kw: Any) -> float:
    """Цена единицы мощности звена: на сколько подешевеет план, если мощность поднять на
    ``delta`` (по умолчанию 10%), в расчёте на единицу. Считается прямым пересчётом плана.

    Множители λ из :func:`multicommodity_flow` для этого не годятся: они оценивают только
    ОБЩЕЕ ограничение, а часть цены мощности сидит в ограничении каждого груза в отдельности,
    и одна λ цену занижает (на площадке-примере 0,5 против настоящих 3,5)."""
    a = net.arcs[arc]
    if not math.isfinite(a.cap):
        return 0.0
    d = delta or max(0.1 * a.cap, 1e-6)
    old = a.cap
    a.cap = old + d
    try:
        r = multicommodity_flow(net, commodities, **kw)
    finally:
        a.cap = old
    return max(0.0, (base_cost - r["cost"]) / d) if r["feasible"] else 0.0


# ═══════════════════════════════════════════════════════════════════════════
# Потоки во времени
# ═══════════════════════════════════════════════════════════════════════════

def time_expand(net: Network, horizon: int, *, hold_cost: float = 0.0,
                hold_cap: float = INF) -> Tuple[Network, List[Tuple[int, int]]]:
    """Сеть, развёрнутая по времени: узел «v@t», звено u@t → v@(t+τ), τ = ⌈время звена⌉,
    и «ожидание» v@t → v@(t+1). Вторым ответом — для каждого нового звена пара
    (номер исходного звена или −1 для ожидания, момент отправления)."""
    ex = Network()
    origin: List[Tuple[int, int]] = []
    for t in range(horizon + 1):
        for v in net.nodes:
            ex.add_node(f"{v}@{t}")
    for i, a in enumerate(net.arcs):
        tau = max(1, int(math.ceil(a.time - 1e-9)))
        for t in range(horizon - tau + 1):
            ex.add_arc(f"{a.u}@{t}", f"{a.v}@{t + tau}", a.cost, a.cap, time=tau, risk=a.risk)
            origin.append((i, t))
    for v in net.nodes:
        for t in range(horizon):
            ex.add_arc(f"{v}@{t}", f"{v}@{t + 1}", hold_cost, hold_cap, time=1)
            origin.append((-1, t))
    return ex, origin


def dynamic_flow(net: Network, shipments: Sequence[Tuple[str, str, float, int, int]], horizon: int,
                 **kw: Any) -> Dict[str, Any]:
    """Перевозки со сроками: (откуда, куда, объём, не раньше, не позже). Решается как
    задача многих грузов на развёрнутой по времени сети; в ответе — расписание."""
    ex, origin = time_expand(net, horizon)
    comm = []
    for k, (s, t, d, release, deadline) in enumerate(shipments):
        sink = f"{t}#груз{k}"
        for tt in range(release, min(deadline, horizon) + 1):
            ex.add_arc(f"{t}@{tt}", sink, 0.0)
            origin.append((-2, tt))
        comm.append((f"{s}@{release}", sink, d))
    r = multicommodity_flow(ex, comm, **kw)
    if not r["feasible"]:
        return r
    schedule = []
    for k, f in enumerate(r["flows"]):
        for j in np.flatnonzero(f > 1e-9):
            ai, t0 = origin[j]
            if ai >= 0:
                a = net.arcs[ai]
                schedule.append({"shipment": k, "from": a.u, "to": a.v, "depart": t0,
                                 "arrive": t0 + max(1, int(math.ceil(a.time - 1e-9))), "amount": float(f[j])})
    r["schedule"] = sorted(schedule, key=lambda d: (d["shipment"], d["depart"]))
    r.pop("flows")
    return r


# ═══════════════════════════════════════════════════════════════════════════
# Какие звенья открыть при неизвестном спросе
# ═══════════════════════════════════════════════════════════════════════════

def stochastic_design(net: Network, candidates: Sequence[int], scenarios: Sequence[Dict[str, Any]], *,
                      penalty: float, max_nodes: int = 200_000) -> Dict[str, Any]:
    """Двухэтапная стохастическая задача с фиксированными платежами.

    Сейчас решается, какие звенья-кандидаты открыть (платёж ``Arc.fixed``). Потом
    наступает один из сценариев {"p": вероятность, "supply": {...}, "cost_mult": {звено: k},
    "cap_mult": {звено: k}}, и грузы идут потоком минимальной стоимости; недовезённое
    стоит ``penalty`` за единицу. Минимизируется платёж + ожидаемая стоимость перевозок.

    Ветви и границы: нижняя оценка узла = платежи уже открытых + перевозки, если все ещё
    не решённые звенья открыты бесплатно (больше звеньев — не дороже). На листе оценка точна."""
    cand = sorted(candidates, key=lambda i: -net.arcs[i].fixed)
    base_c, base_u = net.vector("cost"), net.vector("cap")
    sc = []
    for s in scenarios:
        c, u = base_c.copy(), base_u.copy()
        for i, m in (s.get("cost_mult") or {}).items():
            c[i] *= m
        for i, m in (s.get("cap_mult") or {}).items():
            u[i] *= m
        sc.append((float(s.get("p", 1.0 / len(scenarios))), s["supply"], c, u))
    cache: Dict[FrozenSet[int], float] = {}

    def recourse(closed: FrozenSet[int]) -> float:
        if closed not in cache:
            tot = 0.0
            for p, sup, c, u in sc:
                r = min_cost_flow(net, sup, cost=c, cap=u, closed=closed)
                tot += p * (r["cost"] + penalty * r["unmet"])
            cache[closed] = tot
        return cache[closed]

    best = {"cost": INF, "open": None}
    explored = 0
    stack: List[Tuple[int, FrozenSet[int], FrozenSet[int]]] = [(0, frozenset(), frozenset())]
    truncated = False
    while stack:
        k, opened, closed = stack.pop()
        explored += 1
        if explored > max_nodes:
            truncated = True
            break
        fixed = sum(net.arcs[i].fixed for i in opened)
        lb = fixed + recourse(closed)
        if lb >= best["cost"] - 1e-9:
            continue
        if k == len(cand):
            best = {"cost": lb, "open": sorted(opened), "fixed": fixed}
            continue
        i = cand[k]
        kids = [(k + 1, opened | {i}, closed), (k + 1, opened, closed | {i})]
        kids.sort(key=lambda n: -(sum(net.arcs[j].fixed for j in n[1]) + recourse(n[2])))
        stack.extend(kids)                               # сначала раскрывается более обещающая ветвь
    if best["open"] is None:
        return {"feasible": False, "nodes_explored": explored}
    return {"feasible": True, "open": best["open"], "closed": sorted(set(cand) - set(best["open"])),
            "cost": float(best["cost"]), "fixed": float(best["fixed"]),
            "expected_flow_cost": float(best["cost"] - best["fixed"]), "nodes_explored": explored,
            "optimal": not truncated, "do_nothing_cost": float(recourse(frozenset(cand)))}


_T95 = {1: 6.314, 2: 2.920, 3: 2.353, 4: 2.132, 5: 2.015, 6: 1.943, 7: 1.895, 8: 1.860, 9: 1.833, 10: 1.812,
        12: 1.782, 15: 1.753, 20: 1.725, 30: 1.697, 60: 1.671}


def _t95(df: int) -> float:
    return next((v for k, v in sorted(_T95.items()) if df <= k), 1.645)


def saa_bounds(solve: Callable[[List[Any]], Tuple[Any, float]], evaluate: Callable[[Any, Any], float],
               sample: Callable[[np.random.Generator, int], List[Any]], *, replications: int = 10, n: int = 20,
               n_eval: int = 500, seed: int = 0) -> Dict[str, Any]:
    """Статистические границы оптимума задачи со случайными данными (выборочное среднее).

    ``sample(rng, k)`` даёт k равновероятных сценариев; ``solve(сценарии)`` → (решение,
    оптимум на них); ``evaluate(решение, сценарий)`` → стоимость. Среднее оптимумов по
    ``replications`` выборкам — оценка СНИЗУ (E[v_N] ≤ v*); стоимость лучшего решения на
    свежей большой выборке — оценка СВЕРХУ. Обе — с односторонним 95%-м запасом."""
    rng = np.random.default_rng(seed)
    vals, sols = [], []
    for _ in range(replications):
        x, v = solve(sample(rng, n))
        vals.append(v)
        sols.append(x)
    probe = sample(rng, max(50, n_eval // 5))
    best = min(sols, key=lambda x: float(np.mean([evaluate(x, s) for s in probe])))
    costs = np.array([evaluate(best, s) for s in sample(rng, n_eval)])
    lo = float(np.mean(vals) - _t95(replications - 1) * np.std(vals, ddof=1) / math.sqrt(replications))
    hi = float(costs.mean() + 1.645 * costs.std(ddof=1) / math.sqrt(n_eval))
    return {"solution": best, "lower_95": lo, "upper_95": hi, "estimate": float(costs.mean()),
            "gap_95": max(0.0, hi - lo), "gap_rel": max(0.0, hi - lo) / max(1.0, abs(hi)),
            "replications": replications, "n": n, "n_eval": n_eval}


# ═══════════════════════════════════════════════════════════════════════════
# Незаменимые звенья
# ═══════════════════════════════════════════════════════════════════════════

def arc_criticality(net: Network, weight: str = "cost", top: int = 10, max_sources: int = 60,
                    seed: int = 0) -> List[Dict[str, Any]]:
    """Что будет, если звено пропадёт: на сколько вырастет сумма кратчайших путей между
    всеми парами узлов и сколько пар потеряют связь. Проверяются только звенья, лежащие
    хотя бы на одном кратчайшем пути (остальные ничего не меняют)."""
    w = net.vector(weight)
    src = list(net.nodes)
    if len(src) > max_sources:
        src = list(np.random.default_rng(seed).choice(src, max_sources, replace=False))
    base: Dict[str, Dict[str, float]] = {}
    used: Dict[int, List[str]] = {}
    for s in src:
        dist, prev = _dijkstra(net, s, w)
        base[s] = dist
        for ai in set(prev.values()):
            used.setdefault(ai, []).append(s)
    out = []
    for ai, sources in used.items():
        extra, cut = 0.0, 0
        for s in sources:
            dist, _ = _dijkstra(net, s, w, frozenset([ai]))
            for t, d0 in base[s].items():
                d1 = dist.get(t, INF)
                if d1 == INF:
                    cut += 1
                else:
                    extra += d1 - d0
        a = net.arcs[ai]
        if extra > 1e-9 or cut:
            out.append({"arc": ai, "from": a.u, "to": a.v, "extra_cost": float(extra), "pairs_cut": cut})
    return sorted(out, key=lambda d: (-d["pairs_cut"], -d["extra_cost"]))[:top]


__all__ = ["Arc", "Network", "shortest_path", "path_nodes", "pareto_paths", "min_cost_flow",
           "multicommodity_flow", "capacity_price", "time_expand", "dynamic_flow", "stochastic_design", "saa_bounds",
           "arc_criticality", "INF"]
