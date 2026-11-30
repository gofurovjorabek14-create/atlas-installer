# -*- coding: utf-8 -*-
"""Многопериодная игра поверх однопериодного ядра.

Ядро (:mod:`iki.engine.market_game`) даёт статическую задачу: при заданных
ценах — доли и наилучший ответ. Этого хватает на вопрос «что если мы снизим
ставку». Не хватает на вопрос «что будет через год»: там конкурент отвечает не
на наш последний ход, а на СЛОЖИВШУЮСЯ у него картину нашего поведения.

Наивная best-response динамика («он ответил — мы ответили — он ответил») на
дуополии с близкими издержками не сходится, а зацикливается: это классический
ценовой пинг-понг. Fictitious play отвечает на эмпирическое среднее прошлых
ходов соперника и сходится там, где наивная динамика колеблется.

НЕСХОДИМОСТЬ — ВАЛИДНЫЙ РЕЗУЛЬТАТ, а не ошибка. Она означает «устойчивой цены
на этом рынке нет, любой ход запускает колебания» — то есть «не ходить». Отсюда
``converged`` в возвращаемом значении: молча вернуть последнюю цену как ответ
означало бы выдать результат там, где его нет.

Ядро не изменено ни на строку: ``best_response`` вызывается как есть.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..engine.market_game import best_response, market_share
from ..engine.market_models import FirmSpec, MarketConfig, RegulatorSpec

#: длина окна эмпирического среднего. Короткое окно вырождается в наивную
#: динамику (и зацикливается), слишком длинное делает игрока неотзывчивым.
BELIEF_WINDOW = 10

#: предел итераций. Порог сходимости — по максимальному сдвигу цены.
MAX_ITERS = 80
PRICE_TOL = 1e-6

#: размах колебаний, выше которого профиль признаётся осциллирующим, а не
#: просто медленно сходящимся.
OSCILLATION_BAND = 5e-3


@dataclass(frozen=True)
class PlayResult:
    """Итог поиска устойчивого профиля цен."""

    prices: List[float]
    converged: bool
    iters: int
    oscillating: bool
    shares: List[float]
    profits: List[float]
    cesaro: List[float]                       # среднее по хвосту, если колеблется
    path: List[List[float]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"prices": [round(p, 6) for p in self.prices],
                "converged": self.converged, "iters": self.iters,
                "oscillating": self.oscillating,
                "shares": [round(s, 6) for s in self.shares],
                "profits": [round(x, 6) for x in self.profits],
                "cesaro": [round(p, 6) for p in self.cesaro]}


def _mean_cols(rows: Sequence[Sequence[float]]) -> List[float]:
    if not rows:
        return []
    n = len(rows)
    k = len(rows[0])
    return [sum(r[j] for r in rows) / n for j in range(k)]


def profits_at(prices: Sequence[float], firms: Sequence[FirmSpec],
               cfg: MarketConfig) -> Tuple[List[float], List[float]]:
    """Доли и прибыли всех фирм при данном профиле цен.

    Использует ``market_share`` ядра — та же логит-форма, что в реактивном
    контуре, чтобы варргейминг и ``Report.dynamics`` не расходились в
    арифметике долей.
    """
    import numpy as _np
    p = _np.asarray(list(prices), dtype=float)
    w = _np.asarray([f.weight for f in firms], dtype=float)
    shares = market_share(p, w, cfg.gamma)
    profits = [float((p[k] - firms[k].cost) * shares[k] * cfg.total_reach)
               for k in range(len(firms))]
    return [float(s) for s in shares], profits


def fictitious_play(firms: Sequence[FirmSpec], cfg: MarketConfig,
                    reg: RegulatorSpec,
                    start: Optional[Sequence[float]] = None,
                    iters: int = MAX_ITERS,
                    window: int = BELIEF_WINDOW) -> PlayResult:
    """Итеративный поиск устойчивого профиля цен.

    На каждой итерации фирма отвечает на эмпирическое среднее последних
    ``window`` профилей, а не на последний. Наша фирма (``is_ours``) не
    оптимизируется — её цена задана решением клиента, ровно как в ядре.
    """
    prices: List[float] = ([float(x) for x in start] if start
                           else [float(f.price0) for f in firms])
    path: List[List[float]] = [list(prices)]

    converged = False
    used = 0
    for it in range(1, iters + 1):
        used = it
        belief = _mean_cols(path[-min(len(path), window):])
        nxt = list(prices)
        for k, firm in enumerate(firms):
            if firm.is_ours:
                continue
            probe = list(belief)
            probe[k] = prices[k]
            import numpy as _np
            nxt[k] = float(best_response(k, _np.asarray(probe, dtype=float),
                                         list(firms), cfg, reg))
        shift = max(abs(nxt[k] - prices[k]) for k in range(len(prices)))
        prices = nxt
        path.append(list(prices))
        if shift < PRICE_TOL:
            converged = True
            break

    tail = path[-min(len(path), window):]
    cesaro = _mean_cols(tail)
    spread = 0.0
    for j in range(len(cesaro)):
        col = [r[j] for r in tail]
        spread = max(spread, max(col) - min(col))
    oscillating = (not converged) and spread > OSCILLATION_BAND

    shares, profits = profits_at(prices, firms, cfg)
    return PlayResult(prices=prices, converged=converged, iters=used,
                      oscillating=oscillating, shares=shares, profits=profits,
                      cesaro=cesaro, path=path)


def response_to_move(firms: Sequence[FirmSpec], cfg: MarketConfig,
                     reg: RegulatorSpec, our_idx: int, new_our_price: float,
                     rival_idx: int) -> Tuple[float, PlayResult]:
    """Ответ конкурента на наш ход: наша цена зафиксирована, ищем его устойчивую.

    Возвращает (цена ответа конкурента, полный результат игры). Второе нужно
    вызывающей стороне, чтобы увидеть ``converged``: ответ, найденный в
    несошедшейся игре, — не прогноз, а снимок колебания.
    """
    start = [float(f.price0) for f in firms]
    start[our_idx] = float(new_our_price)
    pinned = []
    for k, f in enumerate(firms):
        pinned.append(f if k != our_idx else
                      FirmSpec(firm_id=f.firm_id, label=f.label, is_ours=True,
                               price0=float(new_our_price), cost=f.cost,
                               grid=f.grid, weight=f.weight,
                               objective=f.objective))
    res = fictitious_play(pinned, cfg, reg, start=start)
    return res.prices[rival_idx], res


__all__ = ["PlayResult", "fictitious_play", "response_to_move", "profits_at",
           "BELIEF_WINDOW", "MAX_ITERS", "OSCILLATION_BAND"]
