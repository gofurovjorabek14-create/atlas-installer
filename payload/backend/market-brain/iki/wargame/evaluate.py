# -*- coding: utf-8 -*-
"""Оценка хода: сводит игру, точку слома и предохранители в один вердикт.

Критерий асимметрии — центральное место модуля. Симметричный ход (мы снизили
ставку, он снизил в ответ) переносит деньги от обоих игроков к клиентам и
заканчивается там же, где начался, только с меньшей маржой у всех.

Формулировать асимметрию как «ответ дороже молчания» НЕЛЬЗЯ: наилучший ответ по
определению не хуже бездействия — иначе он не был бы наилучшим. Такое условие
не выполнялось бы никогда, и критерий молча блокировал бы всё.

Асимметрия — это отсутствие у конкурента спасающего ответа:

    ΔΠ_rival(его лучший ответ) < −ε   И   ΔΠ_our(после его ответа) > 0

То есть даже оптимально отвечая, он остаётся в минусе относительно исходной
позиции, а мы после его ответа остаёмся в плюсе. Тогда ход стоит делать: отвечать
ему нечем, а не отвечать — дороже.

Проверка идёт на ХУДШЕМ конце интервала его издержек (дешёвый конкурент
отвечает охотнее). Если ход асимметричен только при оптимистичной оценке чужих
издержек — он не асимметричен: издержки конкурента никто не наблюдал.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
from .breakpoint import BreakEstimate, LiquidityFilter, break_probability
from .game import PlayResult, fictitious_play, profits_at, response_to_move
from .guard import gate_move, war_probability
from .state import ASYMMETRY_EPSILON, Move, MoveEvaluation, RivalBelief


#: виды ходов, действующих через цену
_PRICE_KINDS = ("rate", "price", "discount", "fee")


def _apply_move(price: float, move: Move) -> Tuple[float, float]:
    """Как ход меняет нашу цену и нашу привлекательность.

    Ценовой ход двигает цену. Неценовой (скорость решения, покрытие, продукт,
    канал) цену не трогает — он двигает ВЕС в логит-доле, то есть готовность
    выбрать нас при той же цене. Без этого канала неценовые ходы не влияли бы
    ни на что и всегда проваливали бы критерий асимметрии — а это ровно те
    ходы, которые остаются доступны при высокой доле рынка.
    """
    if move.kind in _PRICE_KINDS:
        return price * (1.0 + move.magnitude), 1.0
    return price, max(0.05, 1.0 + move.magnitude)


def _with_weight(firms: Sequence[FirmSpec], idx: int,
                 mult: float) -> List[FirmSpec]:
    """Копия набора фирм с изменённой привлекательностью одной из них."""
    if mult == 1.0:
        return list(firms)
    out = list(firms)
    f = out[idx]
    out[idx] = FirmSpec(firm_id=f.firm_id, label=f.label, is_ours=f.is_ours,
                        price0=f.price0, cost=f.cost, grid=f.grid,
                        weight=f.weight * mult, objective=f.objective)
    return out


def _rival_profit(prices: Sequence[float], firms: Sequence[FirmSpec],
                  cfg: MarketConfig, rival_idx: int, rival_cost: float) -> float:
    """Прибыль конкурента при ЗАДАННЫХ его издержках (конец интервала)."""
    probe = list(firms)
    f = probe[rival_idx]
    probe[rival_idx] = FirmSpec(firm_id=f.firm_id, label=f.label,
                                is_ours=f.is_ours, price0=f.price0,
                                cost=float(rival_cost), grid=f.grid,
                                weight=f.weight, objective=f.objective)
    _shares, profits = profits_at(prices, probe, cfg)
    return profits[rival_idx]


def evaluate_move(move: Move, *, firms: Sequence[FirmSpec], cfg: MarketConfig,
                  reg: RegulatorSpec, our_idx: int, rival_idx: int,
                  belief: RivalBelief,
                  liquidity: Optional[LiquidityFilter] = None,
                  horizons_days: Sequence[int] = (90, 180, 365)
                  ) -> MoveEvaluation:
    """Полная оценка одного хода.

    Порядок намеренный: сначала предохранители, потом расчёт. Заблокированный
    ход всё равно считается — руководителю нужно видеть не только «нельзя»,
    но и «что мы этим теряем»; иначе запрет читается как каприз системы.
    """
    # Точка отсчёта — РАВНОВЕСИЕ до хода, а не стартовые цены. Иначе конкурент
    # «зарабатывает» на любом нашем ходе просто тем, что доезжает до своего
    # оптимума, в котором он и так должен был находиться, и ни один ход
    # никогда не признаётся асимметричным.
    base_play = fictitious_play(firms, cfg, reg)
    base_prices = list(base_play.prices)
    base_shares, base_profits = profits_at(base_prices, firms, cfg)

    our_new, weight_mult = _apply_move(base_prices[our_idx], move)
    # ход меняет либо цену, либо привлекательность — дальше вся арифметика
    # идёт на «мире после хода», а базовая остаётся точкой отсчёта
    after = _with_weight(firms, our_idx, weight_mult)
    allowed, reason = gate_move(move, our_price=our_new,
                                our_cost=firms[our_idx].cost,
                                our_share=base_shares[our_idx], belief=belief)

    # --- сценарий «конкурент молчит»: его цена не меняется ----------------
    silent_prices = list(base_prices)
    silent_prices[our_idx] = our_new
    _s_shares, silent_profits = profits_at(silent_prices, after, cfg)

    # --- сценарий «конкурент отвечает»: ищем его устойчивый ответ ---------
    rival_price, play = response_to_move(after, cfg, reg, our_idx, our_new,
                                         rival_idx)
    resp_prices = list(silent_prices)
    resp_prices[rival_idx] = rival_price
    _r_shares, resp_profits = profits_at(resp_prices, after, cfg)

    # --- наша прибыль: интервал по неизвестным издержкам конкурента -------
    # Нижний конец — когда конкурент дешёвый (жёстче отвечает), верхний —
    # когда дорогой. Интервал, а не точка: его издержки не наблюдались.
    our_lo = min(resp_profits[our_idx], silent_profits[our_idx]) - base_profits[our_idx]
    our_hi = max(resp_profits[our_idx], silent_profits[our_idx]) - base_profits[our_idx]

    # --- критерий асимметрии на ХУДШЕМ конце его издержек -----------------
    worst_cost = belief.cost_lo          # дешёвый конкурент отвечает охотнее
    base_rival = _rival_profit(base_prices, firms, cfg, rival_idx, worst_cost)
    d_respond = (_rival_profit(resp_prices, after, cfg, rival_idx, worst_cost)
                 - base_rival)
    d_silent = (_rival_profit(silent_prices, after, cfg, rival_idx, worst_cost)
                - base_rival)
    # у конкурента нет спасающего ответа И мы после его ответа в плюсе
    our_after_response = resp_profits[our_idx] - base_profits[our_idx]
    asymmetric = bool(d_respond < -ASYMMETRY_EPSILON
                      and our_after_response > 0.0)

    # --- точка слома ------------------------------------------------------
    brk: Dict[int, float] = {}
    notes: List[str] = []
    if liquidity is not None:
        est = break_probability(liquidity, horizons_days)
        if est.known:
            brk = est.by_horizon
        else:
            notes.append(est.note)

    if not play.converged:
        notes.append("игра не сошлась: устойчивой цены нет, ответ конкурента "
                     "не прогноз, а снимок колебания")
    if play.oscillating:
        notes.append("профиль цен осциллирует — ход запускает ценовой пинг-понг")
    if reason:
        notes.append(reason)

    return MoveEvaluation(
        move=move,
        our_dprofit_lo=our_lo, our_dprofit_hi=our_hi,
        rival_response_price=rival_price,
        rival_dprofit_if_responds=d_respond,
        rival_dprofit_if_silent=d_silent,
        asymmetric=asymmetric,
        war_probability=war_probability(belief, move),
        break_probability=brk,
        allowed=allowed,
        blocked_reason="" if allowed else reason,
        belief_entropy=belief.type_entropy(),
        converged=play.converged,
        notes=tuple(notes))


def rank_moves(moves: Sequence[Move], **kw) -> List[MoveEvaluation]:
    """Оценить набор ходов и отсортировать детерминированно.

    Порядок: сначала разрешённые, затем асимметричные, затем по худшему концу
    нашей прибыли (не по среднему — ход оценивается по тому, что будет, если
    всё пойдёт не так), затем по имени хода для устойчивости сортировки.
    """
    evals = [evaluate_move(m, **kw) for m in moves]
    evals.sort(key=lambda e: (not e.allowed, not e.asymmetric,
                              -e.our_dprofit_worst, e.move.kind,
                              e.move.segment, e.move.magnitude))
    return evals


__all__ = ["evaluate_move", "rank_moves"]
