"""Многопериодная динамика принятия с сетевыми эффектами (engine-spec 8).

Базовый движок (``engine.decide``) считает ОДНОШАГОВОЕ решение отдельного
агента. По требованию заказчика модель дополнена динамикой во времени и
взаимодействием между агентами: решение распространяется по социальному
графу как «сарафанное радио» (word-of-mouth), и доля «да» меняется от
периода к периоду, пока не стабилизируется.

Механика (диффузия по сети, детерминированная, векторная при numpy):

* период 0 — личные решения агентов из движка (латентный индекс V);
* период t — каждый агент смотрит на долю принявших среди своих связей
  (работа/окружение/соцсети, ``social.py``) и корректирует своё решение;
  перевес окружения добавляет социальное слагаемое, взвешенное личной
  внушаемостью и обратно — силой собственного мнения (убеждённых сеть не
  двигает). Ранние принявшие «тянут» колеблющихся — образуется S-кривая.

Возвращает кривую принятия по периодам (для отчёта и описания процесса) и
сводку: старт, финал, пик, прирост за счёт сети, период стабилизации.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..models import AgentProfile, ProductSpec, Scenario
from .engine import decide_many
from .social import SocialGraph, build_graph
from .survey import CONVICTION_CAP, SOCIAL_WEIGHT, _susceptibility

#: число периодов диффузии по умолчанию (кварталы условного горизонта)
DYNAMICS_PERIODS = 8
#: инерция: доля прежнего социального давления, переносимая в новый период
#: (сглаживает кривую — принятие растёт постепенно, а не скачком)
_INERTIA = 0.5


def _diffuse_step(src, dst, w, den, dec_a, susc_a, atten, prev_social,
                  inertia, n):
    """Один шаг соц-диффузии (numpy): социальное слагаемое на период.

    Вынесено дословно из цикла ``simulate_dynamics`` (та же арифметика Якоби),
    чтобы реактивное ядро (:mod:`iki.engine.reactive`) переиспользовало ровно ту
    же механику влияния окружения, не дублируя её. Возвращает вектор social;
    решение (``V + social >= 0``) считает вызывающий — в реактиве V меняется
    каждый период, поэтому порог применяется снаружи.
    """
    import numpy as np
    num = np.zeros(n)
    np.add.at(num, src, w * dec_a[dst])
    p_yes = np.divide(num, den, out=np.full(n, 0.5), where=den > 0)
    target = np.where(den > 0,
                      SOCIAL_WEIGHT * susc_a * atten * (2.0 * p_yes - 1.0), 0.0)
    return inertia * prev_social + (1.0 - inertia) * target


@dataclass
class DynamicsResult:
    """Итог многопериодной диффузии решения по сети."""

    periods: int
    trajectory: List[float]      # доля «да» на периодах 0..T
    initial_yes: float
    final_yes: float
    peak_yes: float
    network_delta: float         # финал − старт: вклад сетевых эффектов
    converged_at: int            # период выхода на плато (шаг < 0.5 п.п.)
    flips_total: int             # сколько агентов сменили решение за счёт сети

    def to_dict(self) -> Dict[str, Any]:
        return {
            "periods": self.periods,
            "trajectory": [round(x, 4) for x in self.trajectory],
            "initial_yes": round(self.initial_yes, 4),
            "final_yes": round(self.final_yes, 4),
            "peak_yes": round(self.peak_yes, 4),
            "network_delta": round(self.network_delta, 4),
            "converged_at": self.converged_at,
            "flips_total": self.flips_total,
        }


def simulate_dynamics(agents: Sequence[AgentProfile], scenario: Scenario,
                      product: ProductSpec,
                      income_ref_map: Optional[Dict[str, float]] = None,
                      graph: Optional[SocialGraph] = None,
                      periods: int = DYNAMICS_PERIODS,
                      seed: int = 0) -> DynamicsResult:
    """Прогнать диффузию решения по социальному графу за ``periods`` периодов."""
    agents = list(agents)
    n = len(agents)
    base = decide_many(agents, scenario, product, income_ref_map)
    dec0 = [d.decision for d in base]
    V0 = [d.V for d in base]
    if n == 0:
        return DynamicsResult(periods, [0.0], 0.0, 0.0, 0.0, 0.0, 0, 0)

    initial_yes = sum(dec0) / n
    if graph is None:
        graph = build_graph(agents, seed)
    susc = [_susceptibility(a) for a in agents]

    traj = [initial_yes]
    flips_total, converged_at = 0, periods

    try:
        import numpy as np
    except ImportError:
        np = None

    if np is not None:
        src = np.asarray(graph.src, dtype=np.int64)
        dst = np.asarray(graph.dst, dtype=np.int64)
        w = np.asarray(graph.weight)
        den = np.zeros(n)
        np.add.at(den, src, w)
        V0_a = np.asarray(V0)
        susc_a = np.asarray(susc)
        atten = np.clip(1.0 - np.abs(V0_a) / CONVICTION_CAP, 0.0, 1.0)
        dec_a = np.asarray(dec0, dtype=np.int64)
        prev_social = np.zeros(n)
        for t in range(1, periods + 1):
            # инерция: давление окружения нарастает постепенно (динамика)
            social = _diffuse_step(src, dst, w, den, dec_a, susc_a, atten,
                                   prev_social, _INERTIA, n)
            new_dec = (V0_a + social >= 0).astype(np.int64)
            flips_total += int((new_dec != dec_a).sum())
            yes_rate = float(new_dec.mean())
            if abs(yes_rate - traj[-1]) < 0.005 and converged_at == periods:
                converged_at = t
            traj.append(yes_rate)
            dec_a, prev_social = new_dec, social
    else:
        den = [0.0] * n
        for e in range(len(graph.src)):
            den[graph.src[e]] += graph.weight[e]
        atten = [min(max(1.0 - abs(v) / CONVICTION_CAP, 0.0), 1.0) for v in V0]
        dec = list(dec0)
        prev_social = [0.0] * n
        for t in range(1, periods + 1):
            num = [0.0] * n
            for e in range(len(graph.src)):
                num[graph.src[e]] += graph.weight[e] * dec[graph.dst[e]]
            new_dec = list(dec)
            social = [0.0] * n
            for i in range(n):
                if den[i] > 0:
                    p_yes = num[i] / den[i]
                    tgt = SOCIAL_WEIGHT * susc[i] * atten[i] * (2.0 * p_yes - 1.0)
                else:
                    tgt = 0.0
                social[i] = _INERTIA * prev_social[i] + (1.0 - _INERTIA) * tgt
                nd = 1 if V0[i] + social[i] >= 0 else 0
                if nd != dec[i]:
                    flips_total += 1
                new_dec[i] = nd
            yes_rate = sum(new_dec) / n
            if abs(yes_rate - traj[-1]) < 0.005 and converged_at == periods:
                converged_at = t
            traj.append(yes_rate)
            dec, prev_social = new_dec, social

    final_yes = traj[-1]
    return DynamicsResult(
        periods=periods, trajectory=traj, initial_yes=initial_yes,
        final_yes=final_yes, peak_yes=max(traj),
        network_delta=final_yes - initial_yes,
        converged_at=converged_at, flips_total=flips_total,
    )
