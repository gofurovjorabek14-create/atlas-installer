# -*- coding: utf-8 -*-
"""Сквозной разбор без подсказок: папка сырых данных → состояние системы → решения.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Три модуля — приём (`iki/ingestion`), динамика
(`iki/math_core`) и потоки (этот пакет) — по отдельности отвечают на свои вопросы. Здесь
они соединены в один проход, которому не нужен человек-переводчик:

1. принять всё, что лежит в папке, вывести схему и связи;
2. восстановить движение объектов и рабочие циклы, найти, где теряется время;
3. по каждому ряду во времени — уравнения, устойчивость, признаки перелома, прогноз с полосами;
4. по сети и заявкам — план перевозок с границами, узкие звенья и их цена, что будет при
   потере половины мощности самого узкого звена, незаменимые звенья.

ЧТО ЗНАЧИТ «САМОСТОЯТЕЛЬНО» — И ЧТО НЕ ЗНАЧИТ. Проходу не нужны объяснения и вопросы:
он сам читает, считает и пишет отчёт. Но он ничего не ИСПОЛНЯЕТ: не пишет в хранилище
онтологии, не рассылает распоряжений. Действие в Атласе идёт по наряду и остаётся за
человеком. Всё принятое по соглашению, а не по доказательству, перечислено в разделе
«Допущения» отчёта — чтобы человек видел, где проход мог понять данные неверно.

Запуск::

    python -m iki.optimization.synthesis <папка> [--out <куда>] [--demo]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..ingestion import auto_ingest as ai
from ..math_core import forward_dynamics as fd
from . import path_optimizer as po


def regular_series(t: ai.Table, max_points: int = 1500, max_vars: int = 6
                   ) -> Optional[Tuple[np.ndarray, float, List[str], bool]]:
    """Показатели таблицы на равномерной сетке времени: (X, шаг, имена, была ли сетка ровной).
    Помеченные выбросы заменяются интерполяцией; несколько объектов — берётся самый длинный."""
    tc = t.col("time")
    if tc is None:
        return None
    mask = np.isfinite(tc.values)
    en = t.col("entity")
    if en is not None:
        vals = en.values.astype(str)
        top = max(set(vals[mask]), key=lambda e: int((vals == e).sum()))
        mask &= vals == top
    idx = np.flatnonzero(mask)
    idx = idx[np.argsort(tc.values[idx], kind="stable")]
    tt = tc.values[idx]
    keep = np.concatenate([[True], np.diff(tt) > 0]) if len(tt) else np.zeros(0, bool)
    idx, tt = idx[keep], tt[keep]
    if len(tt) < 60:
        return None
    steps = np.diff(tt)
    dt = float(np.median(steps))
    even = bool(np.median(np.abs(steps - dt)) < 0.2 * dt)
    grid = np.arange(tt[0], tt[-1] + dt / 2, dt)[-max_points:]
    cols, names = [], []
    for c in t.by_role("measure"):
        v = c.values[idx].astype(float).copy()
        if c.anomalies is not None:
            v[c.anomalies[idx]] = np.nan
        ok = np.isfinite(v)
        if ok.mean() < 0.8 or np.nanstd(v) == 0:
            continue
        cols.append(np.interp(grid, tt[ok], v[ok]))
        names.append(c.name)
        if len(cols) >= max_vars:
            break
    return (np.column_stack(cols), dt, names, even) if cols else None


def _network_block(res: ai.IngestResult) -> Optional[Dict[str, Any]]:
    nv = res.network_view()
    if not nv["arcs"]:
        return None
    net = po.Network.from_arcs(nv["arcs"])
    arc = lambda i: {"from": net.arcs[i].u, "to": net.arcs[i].v, "cost": net.arcs[i].cost, "capacity": net.arcs[i].cap}
    out: Dict[str, Any] = {"nodes": len(net.nodes), "arcs": len(net.arcs),
                           "critical": po.arc_criticality(net, top=5)}
    dem = [(s, t, q) for s, t, q in nv["demands"] if s in net.index and t in net.index and q > 0 and s != t]
    skipped = len(nv["demands"]) - len(dem)
    if not dem:
        return out
    plan = po.multicommodity_flow(net, dem)
    out["demands"] = [{"from": s, "to": t, "amount": q} for s, t, q in dem]
    if skipped:
        out["demands_skipped"] = skipped
    if not plan["feasible"]:
        out["plan"] = {"feasible": False, "reason": plan["reason"]}
        return out
    routes = []
    for (s, t, q), f in zip(dem, plan["flows"]):
        routes.append({"from": s, "to": t, "amount": q,
                       "legs": [{**arc(int(i)), "flow": float(f[i])} for i in np.flatnonzero(f > 1e-9)]})
    price = {int(i): po.capacity_price(net, dem, int(i), plan["cost"]) for i in plan["saturated"][:8]}
    sat = sorted(({**arc(int(i)), "arc": int(i), "load": float(plan["load"][i]), "shadow_price": price.get(int(i), 0.0)}
                  for i in plan["saturated"]), key=lambda d: -d["shadow_price"])
    out["plan"] = {"feasible": True, "cost": plan["cost"], "lower_bound": plan["lower_bound"], "gap": plan["gap"],
                   "routes": routes, "saturated": sat}
    if sat:                                               # что если самое дорогое узкое звено сдаст вдвое
        worst = sat[0]["arc"]
        net2 = po.Network.from_arcs([(a.u, a.v, a.cost, a.cap * (0.5 if i == worst else 1.0))
                                     for i, a in enumerate(net.arcs)])
        alt = po.multicommodity_flow(net2, dem)
        out["what_if"] = {"arc": arc(int(worst)), "change": "пропускная способность вдвое ниже",
                          "feasible": alt["feasible"],
                          "cost": alt.get("cost"), "extra_cost": (alt["cost"] - plan["cost"]) if alt["feasible"] else None,
                          "reason": alt.get("reason")}
    return out


def synthesize(path: Any, out_dir: Any = None, *, seed: int = 0) -> Dict[str, Any]:
    """Весь проход. Возвращает словарь результата; при ``out_dir`` пишет туда
    ``synthesis.json`` и ``отчёт.md``."""
    t0 = time.time()
    res = ai.ingest(path)
    out: Dict[str, Any] = {"source": str(path), "ingest": res.to_dict(), "dynamics": [], "status_dynamics": fd.STATUS}
    assumptions: List[str] = []
    for t in res.tables:
        for c in t.columns.values():
            if c.role and c.confidence < 1:
                assumptions.append(f"«{t.name}», столбец «{c.name}» принят как {c.role} "
                                   f"(уверенность {c.confidence:.1f}): {c.evidence}")
        assumptions += [f"«{t.name}»: {n}" for n in t.notes]
    for t in res.tables:
        if t.kind != "timeseries":
            continue
        rs = regular_series(t)
        if rs is None:
            continue
        X, dt, names, even = rs
        try:
            a = fd.analyze_state(X, dt, names, seed=seed)
        except Exception as e:                            # noqa: BLE001 — один ряд не роняет проход
            a = {"error": f"{type(e).__name__}: {e}"}
        a["table"] = t.name
        if not even:
            assumptions.append(f"«{t.name}»: отсчёты времени неровные, ряд приведён к шагу {dt:g} с интерполяцией")
        out["dynamics"].append(a)
    out["network"] = _network_block(res)
    out["assumptions"] = assumptions
    out["seconds"] = round(time.time() - t0, 2)
    out = ai._js(out)
    if out_dir:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "synthesis.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "отчёт.md").write_text(render_markdown(out), encoding="utf-8")
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Отчёт словами
# ═══════════════════════════════════════════════════════════════════════════

def _n(x: Any, d: int = 2) -> str:
    if x is None:
        return "—"
    if isinstance(x, float) and not math.isfinite(x):
        return "без предела"
    s = f"{x:.{d}f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)
    return s.replace(".", ",")


def _dur(s: float) -> str:
    return f"{s / 60:.0f} мин" if s >= 90 else f"{s:.0f} с"


ROLE_RU = {"time": "время", "lat": "широта", "lon": "долгота", "alt": "высота", "entity": "объект",
           "state": "состояние", "src": "откуда", "dst": "куда", "cost": "стоимость", "capacity": "мощность",
           "amount": "объём", "key": "ключ", "name": "название", "measure": "показатель"}
KIND_RU = {"track": "трек", "network": "сеть", "flows": "заявки", "events": "события", "timeseries": "ряд во времени",
           "registry": "реестр", "table": "таблица"}


def render_markdown(o: Dict[str, Any]) -> str:
    ing = o["ingest"]
    L = ["# Разбор площадки без подсказок", "",
         f"Источник: `{o['source']}`. Время разбора: {_n(o['seconds'])} с.", "",
         "## 1. Что принято", "", "| Таблица | Формат | Вид | Строк | Роли столбцов |", "|---|---|---|---|---|"]
    for t in ing["tables"]:
        roles = "; ".join(f"{c['name']} — {ROLE_RU.get(c['role'], c['role'])}" for c in t["columns"] if c["role"])
        L.append(f"| {t['name']} | {t['format']} | {KIND_RU.get(t['kind'], t['kind'])} | {t['rows']} | {roles or '—'} |")
    bad = [f for f in ing["files"] if f.get("error")]
    for f in bad:
        L.append(f"\nНе прочитан: `{Path(f['file']).name}` — {f['error']}")
    rel = ing["ontology"]["relations"]
    L += ["", "## 2. Связи между источниками", ""]
    L += [f"- **{r['kind']}**: {r['from']} → {r['to']} — {r['evidence']}." for r in rel] or ["Связей не найдено."]

    if ing["tracks"]:
        L += ["", "## 3. Движение", "", "| Объект | Точек | Выбросов | Путь, км | Стоянок | Шум, м |", "|---|---|---|---|---|---|"]
        for tr in ing["tracks"]:
            L.append(f"| {tr['entity']} | {tr['points']} | {tr['outliers']} | {_n(tr['length_m'] / 1000)} | "
                     f"{len(tr['stops'])} | {_n(tr['noise_m'], 1)} |")
        hot = [h for h in ing["hotspots"] if h["bottleneck"]]
        for h in hot:
            L.append(f"\n**Место задержки:** {_n(h['lat'], 5)}, {_n(h['lon'], 5)} — заходов {h['visits']}, "
                     f"обычная стоянка {_dur(h['dwell_median_s'])}, всего {_dur(h['dwell_total_s'])}.")
    if ing["workflows"]:
        L += ["", "## 4. Рабочие циклы", ""]
        for w in ing["workflows"]:
            top = w["states"][0]
            L.append(f"- **{w['table']}**: больше всего времени — «{top['state']}» ({_n(top['share'] * 100, 0)}%).")
            for s in w.get("slow_entities", [])[:3]:
                L.append(f"  - «{s['entity']}» на шаге «{s['state']}»: {_dur(s['median_s'])} против {_dur(s['others_median_s'])} "
                         f"у остальных; потеряно {_dur(s['lost_s'])}.")
    if o["dynamics"]:
        L += ["", "## 5. Динамика рядов", "", f"Статус: {o['status_dynamics']}.", ""]
        for a in o["dynamics"]:
            L.append(f"### {a['table']}")
            if a.get("error"):
                L += [f"Не посчитано: {a['error']}", ""]
                continue
            st, pr = a["stability"], a["predictability"]
            L += ["", "Уравнения (в стандартизованных переменных):", ""] + [f"- `{e}`" for e in a["model"]["equations"]]
            fate = (f"устойчиво; запас {_n(st['margin'], 4)}; возмущение гаснет в e раз за {_n(st['return_time'], 1)} с"
                    if st["stable"] else f"НЕУСТОЙЧИВО (запас {_n(st['margin'], 4)}): возмущения нарастают")
            hz = pr["horizon_time"]
            L += ["", f"- Равновесие {fate}" + ("; есть колебания." if st["oscillatory"] else "."),
                  f"- Старший показатель Ляпунова {_n(pr['lyapunov_max'], 4)}; горизонт предсказуемости: "
                  + (f"{_n(hz, 1)} с." if isinstance(hz, (int, float)) else "разбеганием траекторий не ограничен.")]
            warn = [k for k, v in a["early_warning"].items() if v["warning"]]
            L.append("- Ранние признаки перелома: " + (", ".join(warn) if warn else "нет") + ".")
            if a["energy"]["exists"]:
                L.append(f"- Запасённая энергия отклонения сейчас {_n(a['energy']['now'], 3)} "
                         f"(максимум в окне {_n(a['energy']['window_max'], 3)}).")
            for l in a.get("information_flow", {}).get("links", [])[:3]:
                L.append(f"- Поток информации {l['from']} → {l['to']}: {_n(l['bits'], 3)} бит (p = {_n(l['p_value'], 3)}).")
            fc = a["forecast"]
            last = len(fc["t"]) - 1
            for j, v in enumerate(a["variables"]):
                L.append(f"- Прогноз «{v}» через {_n(fc['t'][last], 1)} с: {_n(fc['q50'][last][j])} "
                         f"(90%: {_n(fc['q05'][last][j])} … {_n(fc['q95'][last][j])})"
                         + ("" if fc["reliable"] else " — ансамбль расходится, полосе не верить") + ".")
            L.append("")
    net = o.get("network")
    if net:
        L += ["## 6. Сеть и перевозки", "", f"Узлов {net['nodes']}, звеньев {net['arcs']}."]
        p = net.get("plan")
        if p and p["feasible"]:
            L += ["", f"**План перевозок:** стоимость {_n(p['cost'])}; нижняя граница {_n(p['lower_bound'])}; "
                      f"разрыв {_n(p['gap'] * 100, 2)}%.", ""]
            for r in p["routes"]:
                legs = ", ".join(f"{l['from']}→{l['to']} {_n(l['flow'])}" for l in r["legs"])
                L.append(f"- {r['from']} → {r['to']}, {_n(r['amount'])}: {legs}")
            for s in p["saturated"]:
                L.append(f"- **Узкое звено** {s['from']}→{s['to']}: загрузка {_n(s['load'])} из {_n(s['capacity'])}; "
                         f"цена единицы мощности {_n(s['shadow_price'])}." if s["shadow_price"] > 1e-9 else
                         f"- Звено {s['from']}→{s['to']} загружено полностью ({_n(s['load'])}), но план от этого не дорожает.")
            w = net.get("what_if")
            if w:
                L.append(f"- **Что если** звено {w['arc']['from']}→{w['arc']['to']} теряет половину мощности: "
                         + (f"план дорожает на {_n(w['extra_cost'])}." if w["feasible"] else f"заявки не выполнить ({w['reason']})."))
        elif p:
            L.append(f"\nПлан не построен: {p['reason']}.")
        if net["critical"]:
            L += ["", "Незаменимые звенья (что будет при потере):"]
            L += [f"- {c['from']}→{c['to']}: пути дорожают в сумме на {_n(c['extra_cost'])}, пар без связи {c['pairs_cut']}."
                  for c in net["critical"]]
    L += ["", "## 7. Допущения и границы", ""]
    L += [f"- {a}" for a in o["assumptions"]] or ["- Ролей, принятых по соглашению, нет."]
    L += ["- Числа раздела 5 верны внутри опознанных уравнений; на данных Атласа слепой проверки нет.",
          "- План перевозок точен относительно принятых данных; разрыв до нижней границы указан.",
          "- Проход ничего не исполняет и не пишет в хранилище онтологии."]
    return "\n".join(L) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="synthesis", description="Сквозной разбор папки данных без подсказок")
    ap.add_argument("path")
    ap.add_argument("--out", help="куда записать synthesis.json и отчёт.md (по умолчанию <папка>/_разбор)")
    ap.add_argument("--demo", action="store_true", help="сначала создать в папке синтетическую площадку")
    a = ap.parse_args(argv)
    if a.demo:
        from .demo_data import make_demo
        make_demo(a.path)
    out_dir = Path(a.out) if a.out else Path(a.path).parent / (Path(a.path).name + "_разбор")
    o = synthesize(a.path, out_dir)
    print(render_markdown(o))
    print(f"Записано: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
