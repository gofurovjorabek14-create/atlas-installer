"""Единый оценщик: движок и «Мозг» как ОДНО целое (полное слияние).

Решение владельца: движок — одна из линз, прогноз = примирённая фузия всех
перспектив. Слияние чтит неотменяемые инварианты, иначе оно бы уничтожило ту
самую защиту от самообмана, ради которой всё строилось:

* **движок** — код-верифицированный якорь: задаёт *уровень* прогноза ``y0`` (через
  переигрывание того же движка, ``graph.eval_world``) и своё направление на
  возмущение сценария. Это сильнейшая перспектива — она проверена кодом/тестами;
* **дисциплины Мозга** — направленное давление, двигающее уровень В ЖЁСТКИХ
  ГРАНИЦАХ (``KAPPA``). Вес перспективы = её эпистемический статус: ``promoted`` и
  движок — полный, ``reference`` — ограниченный, ``candidate`` — НОЛЬ. Так
  губернатор анти-самообмана выживает как κ и тир-веса даже в «полном слиянии»;
* **противоречие движок↔Мозг** — не подавляется, а становится МОСТОМ: явная запись
  (что говорит движок и почему, что говорит Мозг и какими механизмами), сжатие
  допустимого хода (κ уменьшается) и сдвиг доверия (интервал расширяется). Мозг не
  вправе перебросить число за якорь движка — он его уточняет, а конфликт поднимает.

Детерминировано, без сети, обратимо: модуль грузится только под ``IKI_BRAIN``; при
OFF единый оценщик не вызывается и выдача байт-в-байт прежняя.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..causal import graph
from ..causal.attribution import pinned_subsample
from .schema import PROMOTED, REFERENCE, CANDIDATE


#: вес перспективы по эпистемическому статусу (губернатор анти-самообмана).
TIER_WEIGHT: Dict[str, float] = {PROMOTED: 1.0, REFERENCE: 0.5, CANDIDATE: 0.0}
#: движок — код-верифицированный якорь (наравне с promoted).
ENGINE_WEIGHT = 1.0
#: максимальный АБСОЛЮТНЫЙ сдвиг доли «да», который Мозг вправе внести при полном
#: согласии всех reference-линз (движок остаётся якорем уровня).
KAPPA = 0.10
#: при противоречии движок↔Мозг допустимый ход сжимается (мост, а не переворот).
CONTRADICTION_SHRINK = 0.5


def _engine_lens(agents: List[Any], base_scenario, product,
                 roots: Dict[str, float],
                 income_ref_map: Optional[Dict[str, float]],
                 trust0: float) -> Dict[str, Any]:
    """Движок как линза: уровень ``y0`` при сценарии и направление vs do-baseline."""
    sub = pinned_subsample(agents)
    y_scen = graph.eval_world(sub, base_scenario, product, roots,
                              income_ref_map, trust0)
    y_base = graph.eval_world(sub, base_scenario, product,
                              graph.reference_vector(), income_ref_map, trust0)
    d = y_scen - y_base
    direction = 0 if abs(d) < 1e-9 else (1 if d > 0 else -1)
    return {"kind": "engine", "name": "Движок (утилита рынка)",
            "y_scenario": round(y_scen, 6), "y_baseline": round(y_base, 6),
            "direction": direction, "magnitude": round(abs(d), 6),
            "weight": ENGINE_WEIGHT, "tier": "code_verified"}


def _lens_tier_weight(evidence_ids: List[str],
                      tier_by_id: Dict[str, str]) -> float:
    """Средний тир-вес активных механизмов линзы (candidate тянет вес к нулю)."""
    if not evidence_ids:
        return 0.0
    ws = [TIER_WEIGHT.get(tier_by_id.get(mid, CANDIDATE), 0.0)
          for mid in evidence_ids]
    return sum(ws) / len(ws)


def fuse(agents: List[Any], base_scenario, product,
         roots: Dict[str, float], mechs: List[Any],
         ensemble: Dict[str, Any],
         income_ref_map: Optional[Dict[str, float]] = None,
         trust0: float = 0.5) -> Dict[str, Any]:
    """Свести движок и линзы Мозга в один прогноз + мосты противоречий.

    ``ensemble`` — результат :func:`lenses.run_ensemble` (направления/силы дисциплин).
    Возвращает единый блок: якорный прогноз движка, интегрированный прогноз,
    список перспектив (движок среди них), мосты противоречий и сдвиг доверия.
    """
    if not agents:
        return {"enabled": False,
                "note": "нет агентов — единый оценщик пропущен (нужен уровень движка)"}

    engine = _engine_lens(agents, base_scenario, product, roots,
                          income_ref_map, trust0)
    y0 = engine["y_scenario"]
    tier_by_id = {m.id: m.confidence for m in mechs}

    # активные дисциплины Мозга как направленное давление, взвешенное тиром
    brain_views = [v for v in ensemble.get("views", []) if v.get("direction")]
    perspectives: List[Dict[str, Any]] = [engine]
    weighted = []
    total_mag = 0.0
    for v in brain_views:
        tw = _lens_tier_weight(v.get("evidence", []), tier_by_id)
        if tw <= 0.0:
            continue
        mag = float(v.get("magnitude", 0.0))
        total_mag += mag
        weighted.append((v, tw, mag))

    brain_signed = 0.0
    for v, tw, mag in weighted:
        share = (mag / total_mag) if total_mag > 1e-12 else 0.0
        contrib = tw * v["direction"] * share
        brain_signed += contrib
        perspectives.append({
            "kind": "discipline", "name": v.get("name", ""),
            "discipline": v.get("discipline"), "direction": v["direction"],
            "magnitude": round(mag, 6), "weight": round(tw, 4),
            "share": round(share, 4)})

    # согласие/противоречие с якорем движка
    brain_dir = 0 if abs(brain_signed) < 1e-9 else (1 if brain_signed > 0 else -1)
    contradiction = (engine["direction"] != 0 and brain_dir != 0
                     and brain_dir != engine["direction"])

    # мосты: каждая дисциплина, спорящая с движком, — явная запись примирения
    bridges = []
    for v, tw, mag in weighted:
        if engine["direction"] != 0 and v["direction"] != engine["direction"]:
            bridges.append({
                "between": ["Движок", v.get("name", "")],
                "engine_says": engine["direction"],
                "brain_says": v["direction"],
                "discipline": v.get("discipline"),
                "weight": round(tw, 4),
                "sample_mechanisms": list(v.get("evidence", []))[:5],
                "resolution": ("движок — код-верифицированный якорь уровня; ход Мозга "
                               "сжат (κ×{:.2f}) и записан как гипотеза к проверке "
                               "исходами (L4)".format(CONTRADICTION_SHRINK)),
            })

    kappa_eff = KAPPA * (CONTRADICTION_SHRINK if contradiction else 1.0)
    adjustment = kappa_eff * brain_signed
    y_final = max(0.0, min(1.0, y0 + adjustment))

    if brain_dir == 0:
        shift = "neutral"
    elif contradiction:
        shift = "widen"          # конфликт → честно расширяем неопределённость
    else:
        shift = "tighten"        # согласие движка и дисциплин → уплотняем

    # доля веса Мозга, согласная с движком (0..1) — читаемый скор согласия
    aligned = sum(tw for v, tw, _m in weighted
                  if v["direction"] == engine["direction"] and engine["direction"] != 0)
    total_w = sum(tw for _v, tw, _m in weighted)
    agreement = round(aligned / total_w, 4) if total_w > 1e-12 else None

    return {
        "enabled": True,
        "forecast_engine": round(y0, 6),
        "forecast_integrated": round(y_final, 6),
        "adjustment": round(y_final - y0, 6),
        "cap": KAPPA,
        "cap_effective": round(kappa_eff, 6),
        "engine_lens": engine,
        "perspectives": perspectives,
        "brain_pressure": round(brain_signed, 6),
        "brain_direction": brain_dir,
        "agreement_with_engine": agreement,
        "contradiction": contradiction,
        "bridges": bridges,
        "confidence_shift": shift,
        "governor_note": ("движок/promoted — полный вес; reference ограничен κ; "
                          "candidate = 0. Мозг уточняет якорь движка в границах, "
                          "не переворачивает его; противоречия → мосты и сдвиг доверия"),
    }


__all__ = ["fuse", "TIER_WEIGHT", "ENGINE_WEIGHT", "KAPPA", "CONTRADICTION_SHRINK"]
