"""Каузальный каскад: решение → состояние → актор видит и действует → агенты…

Это то, ради чего дистиллировались книги: каждый механизм — передаточная функция
«как состояние X влияет на состояние Y». Каскад прогоняет возмущение РЕШЕНИЯ через
книжные механизмы хоп-за-хопом и восстанавливает реальную цепочку влияний:

    Решение → X → Y → [актор видит Y и действует] → B → давление на агентов →
    [агенты влияют друг на друга] → … (с петлями обратной связи)

Часть акторов уже зашита в движок (``engine/reactive.py``: конкуренты best-response,
регулятор по порогам, СМИ/доверие, соц-диффузия ``_diffuse_step``). Здесь книжные
механизмы вплетаются в ту же логику как ДОПОЛНИТЕЛЬНЫЕ передаточные рёбра, а хопы,
попадающие на рычаг актора или на пиров, помечаются — чтобы цепочка читалась как
последовательность «состояние → актор → агенты», а не как плоский сдвиг числа.

Детерминированно, без сети. ``form`` ребра задаёт темпоральный характер хопа
(delay — лаг, feedback/reinforcing — раскрутка петли, saturating — насыщение).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .schema import Mechanism
from . import bindings

_EPS = 1e-12

#: рычаги акторов (по ключу состояния) — для чтения цепочки как «актор действует».
ACTOR_OF_KEY: Dict[str, str] = {}
for _actor, _keys in {
    "Конкурент": ("substitutes", "competition", "competitor_price",
                  "market.competitor_rate_rel", "market_share"),
    "Регулятор": ("regulation", "comply", "policy_intervention",
                  "policy_resistance", "compliance_cost", "institution_quality"),
    "СМИ": ("media.sentiment", "sentiment", "optimism", "media_attention",
            "media", "narrative"),
    "Агенты (пиры)": ("peer_adoption", "social_norm", "network_diffusion",
                      "diffusion", "social_proof", "adoption", "adoption_level",
                      "tipping_point"),
}.items():
    for _k in _keys:
        ACTOR_OF_KEY[_k] = _actor

#: человекочитаемый глагол хопа по форме передаточной функции.
_FORM_VERB = {
    "delay": "с задержкой влияет на", "feedback": "раскручивает",
    "reinforcing_feedback": "усиливает", "balancing_feedback": "гасит",
    "saturating": "насыщающе поднимает", "threshold": "по порогу переключает",
    "mediated": "через посредника влияет на", "linear": "влияет на",
    "log": "влияет на", "nonlinear": "нелинейно влияет на",
}


def _edge_weight(m: Mechanism) -> float:
    mag = abs(m.magnitude) if m.magnitude is not None else 1.0
    return m.sign * mag


def _book_of(m: Mechanism) -> str:
    src = getattr(getattr(m, "provenance", None), "source_ref", "") or ""
    return src.split(";")[0].strip()[:60]


def _actor_note(key: str) -> Optional[str]:
    return ACTOR_OF_KEY.get(key)


def trace(mechs: List[Mechanism], roots: Dict[str, float],
          max_hops: int = 6, damping: float = 0.6,
          top_chains: int = 4) -> Dict[str, Any]:
    """Восстановить сильнейшие каузальные цепочки от решения до доли «да».

    Возвращает список цепочек (последовательности хопов с книгой/актором на
    каждом шаге) и достигнутые стоки. Пусто, если решение сценария ничего не
    возмущает или книжный граф не доводит сигнал до прогноза.
    """
    # candidate ИНЕРТЕН (не может быть доминантной цепочкой в инсайте); retired исключён
    active = [m for m in mechs if m.confidence in ("reference", "promoted")]
    adj: Dict[str, List[Mechanism]] = defaultdict(list)
    for m in active:
        adj[m.cause_key].append(m)

    seeds = bindings.scenario_seeds(roots)
    if not seeds:
        return {"enabled": True, "chains": [], "reached_yes_rate": False,
                "note": "решение сценария не возмущает ни одного корня — каскад пуст"}

    # доминантный простой путь до каждого узла: (|уровень|-максимизирующий предок)
    best: Dict[str, Dict[str, Any]] = {}
    for k, v in seeds.items():
        best[k] = {"level": v, "edge": None, "prev": None, "path": (k,)}
    frontier = dict(seeds)

    for _hop in range(max_hops):
        nxt: Dict[str, float] = {}
        for cause in sorted(frontier, key=lambda x: (-abs(frontier[x]), x)):
            lvl = best[cause]["level"]
            for m in adj.get(cause, ()):
                nl = damping * _edge_weight(m) * lvl
                eff = m.effect_key
                if abs(nl) < _EPS or eff in best[cause]["path"]:
                    continue  # затухло / цикл в этом пути
                if eff not in best or abs(nl) > abs(best[eff]["level"]) + _EPS:
                    best[eff] = {"level": nl, "edge": m, "prev": cause,
                                 "path": best[cause]["path"] + (eff,)}
                    nxt[eff] = nl
        if not nxt:
            break
        frontier = nxt

    def _reconstruct(target: str) -> Optional[Dict[str, Any]]:
        if target not in best or best[target]["edge"] is None:
            return None
        steps: List[Dict[str, Any]] = []
        cur = target
        guard = 0
        while best.get(cur, {}).get("edge") is not None and guard < max_hops + 2:
            node = best[cur]
            m: Mechanism = node["edge"]
            steps.append({
                "from": m.cause_key, "to": m.effect_key,
                "direction": "рост" if node["level"] > 0 else "снижение",
                "verb": _FORM_VERB.get(m.form, "влияет на"),
                "form": m.form, "discipline": m.discipline,
                "book": _book_of(m), "mechanism_id": m.id,
                "actor": _actor_note(m.effect_key),
            })
            cur = node["prev"]
            guard += 1
        steps.reverse()
        return {"target": target, "seed": cur,
                "seed_from_decision": cur in seeds,
                "strength": round(abs(best[target]["level"]), 6),
                "final_direction": "рост" if best[target]["level"] > 0 else "снижение",
                "hops": steps}

    # цели: сама доля «да» + сильнейшие достигнутые стоки-принятия
    targets: List[str] = []
    if "yes_rate" in best and best["yes_rate"].get("edge") is not None:
        targets.append("yes_rate")
    sinks = sorted(
        (k for k in best if k != "yes_rate" and best[k].get("edge") is not None
         and bindings.sink_polarity(k) != 0),
        key=lambda k: (-abs(best[k]["level"]), k))
    targets.extend(sinks)

    chains: List[Dict[str, Any]] = []
    seen_paths = set()
    for t in targets:
        ch = _reconstruct(t)
        if not ch or not ch["hops"]:
            continue
        sig = tuple((h["from"], h["to"]) for h in ch["hops"])
        if sig in seen_paths:
            continue
        seen_paths.add(sig)
        chains.append(ch)
        if len(chains) >= top_chains:
            break

    return {
        "enabled": True,
        "decision_injections": {k: round(v, 6) for k, v in sorted(seeds.items())},
        "reached_yes_rate": "yes_rate" in best and best["yes_rate"].get("edge") is not None,
        "n_states_touched": len(best),
        "chains": chains,
        "note": ("книжные механизмы как передаточные функции: решение → состояния → "
                 "акторы → агенты; хопы актора/пиров помечены (actor)"),
    }


__all__ = ["trace", "ACTOR_OF_KEY"]
