# -*- coding: utf-8 -*-
"""Единый стратегический контур: четыре слоя за один вызов.

Здесь четыре припаянных модуля перестают быть четырьмя библиотеками и
становятся одним контуром:

    наблюдения (groundtruth/osint)
        → индекс сжатия конкурента
        → убеждение о конкуренте и точка слома (wargame)
        → оценка ходов с предохранителями
        → проверка мандата (mandate)
        → директива с записанным прогнозом

Каждый переход — отказуемый. Если наблюдений не хватило, контур не строит
убеждение; без убеждения не считает ход; без сработавшего мандата не выпускает
директиву. Ни один шаг не подменяет отсутствие данных значением по умолчанию —
контур честно возвращает, где он остановился и почему.

Флаг всего контура — ``IKI_STRATEGIC``; каждый слой дополнительно уважает свой.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..groundtruth.distress import distress_index
from ..groundtruth.schema import CHANNELS, Observation, to_series
from ..mandate.directive import Directive, from_action
from ..mandate.policy import MandateCheck, MandatePolicy, Verdict, check
from ..wargame.breakpoint import LiquidityFilter, break_probability
from ..wargame.evaluate import rank_moves
from ..wargame.state import Move, RivalBelief

#: индекс сжатия, ниже которого ход против конкурента не рассматривается:
#: слабый сигнал не должен порождать действие только потому, что он посчитан
DISTRESS_FLOOR = 0.25


@dataclass
class ContourResult:
    """Итог прогона. ``stopped_at`` — где контур остановился и почему."""

    stopped_at: str = ""
    reason: str = ""
    distress: Dict[str, Any] = field(default_factory=dict)
    breakpoint: Dict[str, Any] = field(default_factory=dict)
    evaluations: List[Dict[str, Any]] = field(default_factory=list)
    mandate: Dict[str, Any] = field(default_factory=dict)
    directive: Optional[Dict[str, Any]] = None

    @property
    def completed(self) -> bool:
        return self.directive is not None

    def to_dict(self) -> Dict[str, Any]:
        return {"completed": self.completed, "stopped_at": self.stopped_at,
                "reason": self.reason, "distress": self.distress,
                "breakpoint": self.breakpoint, "evaluations": self.evaluations,
                "mandate": self.mandate, "directive": self.directive}


def run(*, observations: Sequence[Observation], rival_id: str,
        belief: RivalBelief, moves: Sequence[Move], firms, cfg, reg,
        our_idx: int, rival_idx: int, metrics: Dict[str, float],
        policies: Sequence[MandatePolicy], mandate_secret: str,
        forecast_id: str, owner_role: str = "head_of_risk",
        liquidity: Optional[LiquidityFilter] = None,
        n_episodes: int = 0, echo_channels: Sequence[str] = (),
        directive_id: str = "", now: Optional[float] = None,
        distress_floor: float = DISTRESS_FLOOR) -> ContourResult:
    """Прогнать контур целиком.

    ``forecast_id`` обязателен: директива без записанного прогноза не
    выпускается вовсе (инвариант :mod:`iki.mandate.directive`). Он приходит
    снаружи — из леджера ``iki.decision``, который уже есть в платформе.
    """
    now = time.time() if now is None else now
    res = ContourResult()

    # 1. наблюдения → индекс сжатия
    series = {ch: to_series(observations, rival_id, ch) for ch in CHANNELS}
    idx = distress_index(series, n_episodes=n_episodes,
                         echo_channels=echo_channels)
    res.distress = idx.to_dict()
    if idx.status == "insufficient":
        res.stopped_at = "distress"
        res.reason = idx.note
        return res

    # 2. точка слома — только если фильтр наполнен наблюдениями
    if liquidity is not None:
        est = break_probability(liquidity)
        res.breakpoint = est.to_dict()

    # 3. ходы. Слабый сигнал не порождает действие
    if idx.value < distress_floor:
        res.stopped_at = "moves"
        res.reason = ("индекс сжатия %.2f ниже порога %.2f: ход не "
                      "рассматривается" % (idx.value, distress_floor))
        return res

    evals = rank_moves(moves, firms=firms, cfg=cfg, reg=reg, our_idx=our_idx,
                       rival_idx=rival_idx, belief=belief,
                       liquidity=liquidity)
    res.evaluations = [e.to_dict() for e in evals]
    allowed = [e for e in evals if e.allowed and e.asymmetric]
    if not allowed:
        res.stopped_at = "moves"
        res.reason = ("ни один ход не прошёл предохранители и критерий "
                      "асимметрии")
        return res

    # 4. мандат
    chk = check(metrics, policies, secret=mandate_secret, now=now)
    res.mandate = chk.to_dict()
    if chk.verdict == Verdict.HARD_BLOCK:
        res.stopped_at = "mandate"
        res.reason = "мандат запрещает решение: " + "; ".join(chk.reasons)
        return res

    # 5. директива
    best = allowed[0]

    class _Action:
        title = ("Ход: %s %+.1f%% по сегменту «%s»"
                 % (best.move.kind, best.move.magnitude * 100.0,
                    best.move.segment))

    because = [
        "индекс сжатия конкурента %.2f (каналы: %s)"
        % (idx.value, ", ".join(idx.fired_channels) or "—"),
        "ответ конкурента дороже молчания (критерий асимметрии выполнен)",
    ]
    if res.breakpoint.get("known"):
        by = res.breakpoint.get("by_horizon", {})
        if by:
            k = sorted(by)[-1]
            because.append("вероятность слома конкурента на горизонте %s дн.: %s"
                           % (k, by[k]))

    # Интервал ожидания не может быть вырожденным: два сценария (ответ и
    # молчание) иногда дают одинаковую нашу прибыль, но это не значит, что
    # исход известен точно — неопределённость остаётся в убеждении о
    # конкуренте. Ширина берётся не меньше того, чего стоит наше незнание.
    lo, hi = best.our_dprofit_lo, best.our_dprofit_hi
    min_width = max(abs(lo), abs(hi)) * (0.15 + 0.35 * best.belief_entropy)
    if hi - lo < min_width:
        mid = (lo + hi) / 2.0
        half = max(min_width, 1e-6) / 2.0
        lo, hi = mid - half, mid + half

    d = from_action(_Action(), directive_id=directive_id or ("DIR-%s" % rival_id),
                    forecast_id=forecast_id, check=chk, metric="market_share",
                    expected=(lo, hi),
                    cost_of_inaction=(abs(best.our_dprofit_lo),
                                      abs(best.our_dprofit_hi) + 1.0),
                    owner_role=owner_role, because=because,
                    confidence=max(0.0, 1.0 - best.belief_entropy),
                    reversible=best.move.reversible, now=now)
    res.directive = d.to_dict()
    res.stopped_at = "done"
    res.reason = "директива выпущена и привязана к записанному прогнозу"
    return res


__all__ = ["ContourResult", "run", "DISTRESS_FLOOR"]
