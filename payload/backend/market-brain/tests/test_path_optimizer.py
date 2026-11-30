# -*- coding: utf-8 -*-
"""Оптимизатор потоков (iki/optimization/path_optimizer.py) и сквозной разбор
(iki/optimization/synthesis.py). Точные алгоритмы сверяются с линейным программированием
(scipy есть на машине разработчика; в поставке не нужен) и с полным перебором."""

from __future__ import annotations

import itertools
import math
import re

import numpy as np
import pytest

from iki.optimization import demo_data, path_optimizer as po, synthesis


def _random_net(rng, n=7, p=0.45):
    net = po.Network()
    for i in range(n):
        net.add_node(f"n{i}")
    for i in range(n):
        for j in range(n):
            if i != j and rng.random() < p:
                net.add_arc(f"n{i}", f"n{j}", float(rng.integers(1, 10)), float(rng.integers(2, 9)))
    return net


def _lp(net, commodities):
    """Точный оптимум многопродуктовой задачи линейным программированием."""
    opt = pytest.importorskip("scipy.optimize")
    M, K, N = len(net.arcs), len(commodities), len(net.nodes)
    c = np.tile(net.vector("cost"), K)
    A_eq, b_eq = np.zeros((K * N, K * M)), np.zeros(K * N)
    for k, (s, t, d) in enumerate(commodities):
        for i, a in enumerate(net.arcs):
            A_eq[k * N + net.index[a.u], k * M + i] += 1
            A_eq[k * N + net.index[a.v], k * M + i] -= 1
        b_eq[k * N + net.index[s]], b_eq[k * N + net.index[t]] = d, -d
    A_ub = np.hstack([np.eye(M)] * K)
    r = opt.linprog(c, A_ub=A_ub, b_ub=net.vector("cap"), A_eq=A_eq, b_eq=b_eq, bounds=(0, None), method="highs")
    return r.fun if r.status == 0 else None


def test_shortest_and_min_cost_flow_by_hand():
    net = po.Network()
    cheap = net.add_arc("A", "B", 1.0, 3.0)
    net.add_arc("A", "B", 5.0, 10.0)
    r = po.min_cost_flow(net, {"A": 5, "B": -5})
    assert r["cost"] == 3 * 1 + 2 * 5 and r["flow"].tolist() == [3.0, 2.0] and r["unmet"] == 0
    assert po.shortest_path(net, "A", "B") == (1.0, [cheap])
    assert po.shortest_path(net, "A", "B", closed=[cheap])[0] == 5.0
    assert po.shortest_path(net, "B", "A") == (math.inf, [])
    short = po.min_cost_flow(net, {"A": 20, "B": -20})
    assert short["shipped"] == 13 and short["unmet"] == 7, "спрос больше мощности: довезено сколько можно"


def test_min_cost_flow_equals_linear_program():
    rng = np.random.default_rng(0)
    checked = 0
    for _ in range(25):
        net = _random_net(rng)
        cap = po.min_cost_flow(net, {"n0": 1e6, "n6": -1e6})["shipped"]
        if cap < 2:
            continue
        d = round(0.7 * cap, 2)
        ours = po.min_cost_flow(net, {"n0": d, "n6": -d})
        ref = _lp(net, [("n0", "n6", d)])
        assert ours["unmet"] < 1e-9 and ours["cost"] == pytest.approx(ref, rel=1e-7)
        bal = np.zeros(len(net.nodes))
        for i, a in enumerate(net.arcs):
            bal[net.index[a.u]] += ours["flow"][i]
            bal[net.index[a.v]] -= ours["flow"][i]
        assert bal[0] == pytest.approx(d) and np.allclose(bal[1:6], 0, atol=1e-9)
        assert np.all(ours["flow"] <= net.vector("cap") + 1e-9)
        checked += 1
    assert checked >= 15


def test_multicommodity_bounds_bracket_the_true_optimum():
    rng = np.random.default_rng(1)
    solved, gaps = 0, []
    for _ in range(30):
        net = _random_net(rng, p=0.5)
        comm = []
        for _k in range(3):
            s, t = rng.choice(7, 2, replace=False)
            comm.append((f"n{s}", f"n{t}", float(rng.integers(1, 4))))
        ref = _lp(net, comm)
        r = po.multicommodity_flow(net, comm)
        if ref is None:
            assert not r["feasible"]
            continue
        if not r["feasible"]:                              # очерёдная маршрутизация может не найти план — это сказано
            continue
        assert r["lower_bound"] <= ref + 1e-6 <= r["cost"] + 2e-6
        assert np.all(r["load"] <= net.vector("cap") + 1e-7)
        for (s, t, d), f in zip(comm, r["flows"]):
            out = sum(f[i] for i in net.out[s]) - sum(f[i] for i, a in enumerate(net.arcs) if a.v == s)
            assert out == pytest.approx(d, abs=1e-7)
        gaps.append(r["gap"])
        solved += 1
    assert solved >= 15 and float(np.median(gaps)) < 0.005 and max(gaps) < 0.02, (solved, max(gaps))


def test_shared_capacity_is_priced():
    net = po.Network()
    shared = net.add_arc("X", "Y", 1.0, 5.0)
    for s in ("A", "B"):
        net.add_arc(s, "X", 1.0)
        net.add_arc(s, "Y", 10.0)                          # дорогой обход общего звена
    net.add_arc("Y", "T", 1.0)
    r = po.multicommodity_flow(net, [("A", "T", 4.0), ("B", "T", 4.0)])
    assert r["feasible"] and r["cost"] == pytest.approx(5 * 3 + 3 * 11) and r["gap"] < 1e-3
    assert shared in r["saturated"] and r["multipliers"][shared] == pytest.approx(8.0, abs=0.5)
    comm = [("A", "T", 4.0), ("B", "T", 4.0)]
    assert po.capacity_price(net, comm, shared, r["cost"]) == pytest.approx(8.0, abs=1e-6), "единица мощности экономит 11 − 3"
    assert net.arcs[shared].cap == 5.0, "сеть после пересчёта не изменена"
    assert not po.multicommodity_flow(net, [("T", "A", 1.0)])["feasible"]


def test_pareto_front_drops_dominated_paths():
    net = po.Network()
    for mid, cost, time, risk in (("p", 1, 10, 0.0), ("q", 5, 5, 0.0), ("r", 10, 1, 0.3), ("z", 6, 6, 0.0)):
        net.add_arc("S", mid, cost / 2, time=time / 2, risk=risk)
        net.add_arc(mid, "T", cost / 2, time=time / 2, risk=risk)
    front = po.pareto_paths(net, "S", "T", ("cost", "time"))
    assert [(f["objectives"]["cost"], f["objectives"]["time"]) for f in front] == [(1, 10), (5, 5), (10, 1)]
    assert [f["nodes"][1] for f in front] == ["p", "q", "r"], "путь через z хуже q по обеим целям"
    three = po.pareto_paths(net, "S", "T")
    fast = next(f for f in three if f["nodes"][1] == "r")
    assert fast["objectives"]["risk"] == pytest.approx(1 - 0.7 * 0.7), "риск пути: 1 − Π(1 − r)"


def test_time_expanded_flow_respects_deadlines():
    net = po.Network()
    net.add_arc("A", "B", 1.0, 1.0, time=1)
    net.add_arc("B", "C", 1.0, 1.0, time=1)
    ok = po.dynamic_flow(net, [("A", "C", 3.0, 0, 4)], horizon=5)
    assert ok["feasible"] and ok["cost"] == pytest.approx(6.0)
    dep = sorted(s["depart"] for s in ok["schedule"] if s["from"] == "A")
    assert dep == [0, 1, 2] and max(s["arrive"] for s in ok["schedule"]) <= 4
    assert not po.dynamic_flow(net, [("A", "C", 3.0, 0, 3)], horizon=5)["feasible"], "к сроку 3 успевают только две партии"
    ex, origin = po.time_expand(net, 3)
    assert len(ex.nodes) == 3 * 4 and len(ex.arcs) == len(origin) == 2 * 3 + 3 * 3


def test_stochastic_design_matches_exhaustive_search():
    rng = np.random.default_rng(2)
    for trial in range(6):
        net = _random_net(rng, n=6, p=0.5)
        cand = list(rng.choice(len(net.arcs), 6, replace=False))
        for i in cand:
            net.arcs[i].fixed = float(rng.integers(3, 25))
        scen = [{"p": 0.25, "supply": {"n0": q, "n5": -q}, "cost_mult": {int(cand[0]): m}}
                for q, m in ((2.0, 1.0), (4.0, 1.0), (6.0, 2.0), (8.0, 1.5))]
        r = po.stochastic_design(net, cand, scen, penalty=40.0)
        best = math.inf
        for k in range(len(cand) + 1):
            for opened in itertools.combinations(cand, k):
                closed = set(cand) - set(opened)
                c = np.array([a.cost for a in net.arcs])
                val = sum(net.arcs[i].fixed for i in opened)
                for s in scen:
                    cc = c.copy()
                    for i, m in s["cost_mult"].items():
                        cc[i] *= m
                    f = po.min_cost_flow(net, s["supply"], cost=cc, closed=closed)
                    val += s["p"] * (f["cost"] + 40.0 * f["unmet"])
                best = min(best, val)
        assert r["optimal"] and r["cost"] == pytest.approx(best, rel=1e-9), trial
        assert r["cost"] <= r["do_nothing_cost"] + 1e-9 and r["nodes_explored"] < 2 ** 7
        assert r["cost"] == pytest.approx(r["fixed"] + r["expected_flow_cost"])


def test_saa_bounds_contain_the_known_optimum():
    # Газетчик: закупка x по цене 1, нехватка стоит 4 за единицу, спрос равномерен на [0, 100].
    # Оптимум x* = 75 (квантиль 1 − 1/4), стоимость 75 + 4·E[(D − 75)⁺] = 75 + 4·3,125 = 87,5.
    cost = lambda x, d: x + 4.0 * max(d - x, 0.0)
    solve = lambda ds: (lambda x: (x, float(np.mean([cost(x, d) for d in ds]))))(float(np.quantile(ds, 0.75)))
    r = po.saa_bounds(solve, cost, lambda rng, k: list(rng.uniform(0, 100, k)), replications=20, n=60, n_eval=4000)
    assert r["lower_95"] <= 87.5 <= r["upper_95"] and r["gap_rel"] < 0.08
    assert abs(r["solution"] - 75) < 10 and r["lower_95"] < r["upper_95"]


def test_criticality_finds_the_bridge_and_routing_adapter():
    net = po.Network()
    for a, b in (("A", "B"), ("B", "C"), ("C", "A")):
        net.add_arc(a, b, 1.0, both=True)
    for a, b in (("D", "E"), ("E", "F"), ("F", "D")):
        net.add_arc(a, b, 1.0, both=True)
    net.add_arc("C", "D", 1.0, both=True)                  # единственный мост между двумя треугольниками
    top = po.arc_criticality(net)[:2]
    assert {(c["from"], c["to"]) for c in top} == {("C", "D"), ("D", "C")} and top[0]["pairs_cut"] == 9
    from iki.routing.graph import sample_network
    rn = sample_network()
    conv = po.Network.from_routing(rn)
    assert len(conv.arcs) == sum(len(v) for v in rn.adj.values()) and set(conv.nodes) == set(rn.nodes)
    assert max(a.risk for a in conv.arcs) == max(e.clamped_risk() for v in rn.adj.values() for e in v)


def test_end_to_end_synthesis_on_demo_site(tmp_path):
    truth = demo_data.make_demo(tmp_path / "площадка")
    o = synthesis.synthesize(tmp_path / "площадка", tmp_path / "итог")
    plan = o["network"]["plan"]
    assert plan["feasible"] and plan["lower_bound"] <= plan["cost"] + 1e-6 and plan["gap"] < 0.05
    assert sum(r["amount"] for r in plan["routes"]) == truth["orders_total"]
    tight = plan["saturated"][0]
    detour = (round(demo_data.km("D1", "D2"), 1) + round(demo_data.km("D2", "D5"), 1)
              - round(demo_data.km("D1", "D5"), 1))
    assert (tight["from"], tight["to"]) == truth["tight_arc"]
    assert tight["shadow_price"] == pytest.approx(detour, abs=1e-6), "цена мощности = длина объезда через D2"
    assert o["network"]["what_if"]["arc"]["from"] == "D1" and o["network"]["what_if"]["extra_cost"] > 0
    dyn = {a["table"]: a for a in o["dynamics"]}
    s = dyn["sensors"]
    assert s["stability"]["stable"] and s["stability"]["oscillatory"] and s["energy"]["exists"]
    assert abs(s["stability"]["equilibrium"][0] - 100.0) < 1.0
    assert len(s["forecast"]["q50"]) == len(s["forecast"]["t"]) and s["forecast"]["reliable"]
    assert any(l["from"] == "давление" and l["to"] == "температура" for l in s["information_flow"]["links"])
    text = (tmp_path / "итог" / "отчёт.md").read_text(encoding="utf-8")
    for part in ("## 1. Что принято", "## 3. Движение", "## 5. Динамика рядов", "## 6. Сеть и перевозки",
                 "## 7. Допущения и границы", "Место задержки", "«M2» на шаге «WAIT_MATERIAL»", "D1→D5"):
        assert part in text, part
    assert not re.search(r"(?<![A-Za-zА-Яа-я])(ИИ|AI)(?![A-Za-zА-Яа-я])", text), "Атлас не называет себя ИИ"
    assert (tmp_path / "итог" / "synthesis.json").stat().st_size > 10_000
