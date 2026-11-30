# -*- coding: utf-8 -*-
"""Игра на N игроков: рынок МФО — не дуополия.

Парная игра отвечает на вопрос «что сделает конкретный конкурент». На рынке из
восьми организаций важнее другое: наш ход перераспределяет долю между ВСЕМИ, и
отвечают не только те, на кого он направлен. Слабый игрок может уйти совсем,
сильный — забрать больше нас.

Три вещи, которых не бывает в парной игре:

* **одновременный ответ всех** — ищется профиль, где никто не хочет отклоняться
  (равновесие), а не реакция одного;
* **коалиционная устойчивость** — проверка, есть ли группа игроков, которой
  выгодно ответить согласованно. Мы не координируем ничего и не предлагаем это;
  мы считаем, ВЫДЕРЖИТ ли наш ход такой ответ, если он случится;
* **вклад каждого** — значение Шепли по коалициям, чтобы видеть, чью долю мы
  на самом деле забираем. Ход, забирающий у уходящего с рынка игрока, и ход,
  забирающий у сильнейшего, — разные ходы с одинаковым приростом доли.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from ..engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
from .game import fictitious_play, profits_at

#: предел числа игроков для полного перебора коалиций: 2^N растёт быстро,
#: а рынок МФО одной страны редко даёт больше десятка значимых игроков
MAX_PLAYERS_EXACT = 10

#: максимальный размер проверяемой коалиции. Согласованный ответ втроём на
#: реальном рынке уже маловероятен, вчетвером — практически не встречается.
MAX_COALITION = 3


@dataclass(frozen=True)
class NashCheck:
    """Проверка профиля на устойчивость: кто и насколько хочет отклониться."""

    is_equilibrium: bool
    max_gain: float
    deviator: str
    gains: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"is_equilibrium": self.is_equilibrium,
                "max_gain": round(self.max_gain, 6), "deviator": self.deviator,
                "gains": {k: round(v, 6) for k, v in sorted(self.gains.items())}}


def check_equilibrium(prices: Sequence[float], firms: Sequence[FirmSpec],
                      cfg: MarketConfig, tol: float = 1e-6) -> NashCheck:
    """Есть ли у кого-то выгодное одностороннее отклонение.

    Проверка перебором сетки — точная, а не эвристическая: сетки конечны, и
    честнее перебрать их целиком, чем объявить равновесием точку, из которой
    кто-то уйдёт на первом же шаге.
    """
    _shares, base = profits_at(prices, firms, cfg)
    gains: Dict[str, float] = {}
    for k, firm in enumerate(firms):
        if firm.is_ours:
            continue                        # наша цена — решение клиента, не игра
        best = base[k]
        probe = list(prices)
        for p in firm.grid:
            probe[k] = float(p)
            _s, pr = profits_at(probe, firms, cfg)
            if pr[k] > best:
                best = pr[k]
        probe[k] = prices[k]
        gains[firm.firm_id] = best - base[k]
    if not gains:
        return NashCheck(True, 0.0, "", {})
    dev = max(gains.items(), key=lambda kv: (kv[1], kv[0]))
    return NashCheck(dev[1] <= tol, dev[1], dev[0] if dev[1] > tol else "", gains)


@dataclass(frozen=True)
class CoalitionRisk:
    """Худшая коалиция: кто мог бы ответить согласованно и что мы теряем."""

    members: Tuple[str, ...]
    our_loss: float
    their_gain: float
    stable: bool                 # выгодно ли им ЖЕ держать эту коалицию
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"members": list(self.members),
                "our_loss": round(self.our_loss, 6),
                "their_gain": round(self.their_gain, 6),
                "stable": self.stable, "note": self.note}


def worst_coalition(prices: Sequence[float], firms: Sequence[FirmSpec],
                    cfg: MarketConfig, our_idx: int,
                    max_size: int = MAX_COALITION) -> Optional[CoalitionRisk]:
    """Найти коалицию, согласованный ответ которой хуже всего для нас.

    Мы НЕ моделируем сговор как рекомендацию и ничего не координируем. Это
    оценка устойчивости нашего хода к худшему из правдоподобных сценариев:
    если ход выживает против согласованного ответа тройки — он выживет и
    против разрозненных.
    """
    others = [k for k in range(len(firms)) if k != our_idx]
    if not others:
        return None
    _s, base = profits_at(prices, firms, cfg)
    worst: Optional[CoalitionRisk] = None

    for size in range(1, min(max_size, len(others)) + 1):
        for combo in itertools.combinations(others, size):
            best_profile: Optional[List[float]] = None
            best_joint = -math.inf
            # согласованный ответ ищется перебором ОБЩЕЙ сетки: коалиция
            # максимизирует суммарную прибыль, а не индивидуальную
            grids = [firms[k].grid for k in combo]
            for point in itertools.product(*grids):
                probe = list(prices)
                for k, p in zip(combo, point):
                    probe[k] = float(p)
                _sh, pr = profits_at(probe, firms, cfg)
                joint = sum(pr[k] for k in combo)
                if joint > best_joint:
                    best_joint = joint
                    best_profile = list(probe)
            if best_profile is None:
                continue
            _sh, pr = profits_at(best_profile, firms, cfg)
            our_loss = base[our_idx] - pr[our_idx]
            their_gain = best_joint - sum(base[k] for k in combo)
            # коалиция устойчива, если ни одному участнику не выгодно выйти
            stable = True
            for k in combo:
                solo = list(best_profile)
                best_solo = pr[k]
                for p in firms[k].grid:
                    solo[k] = float(p)
                    _s2, pr2 = profits_at(solo, firms, cfg)
                    if pr2[k] > best_solo + 1e-9:
                        best_solo = pr2[k]
                        stable = False
                        break
                if not stable:
                    break
            cand = CoalitionRisk(tuple(firms[k].firm_id for k in combo),
                                 our_loss, their_gain, stable)
            if worst is None or cand.our_loss > worst.our_loss:
                worst = cand
    if worst is not None and not worst.stable:
        worst = CoalitionRisk(worst.members, worst.our_loss, worst.their_gain,
                              False, "коалиция неустойчива: участнику выгодно выйти")
    return worst


def share_attribution(prices_before: Sequence[float],
                      prices_after: Sequence[float],
                      firms_before: Sequence[FirmSpec],
                      firms_after: Sequence[FirmSpec],
                      cfg: MarketConfig, our_idx: int) -> Dict[str, float]:
    """У кого именно мы забрали долю. Сумма по конкурентам = наш прирост.

    Простая разность долей, а не Шепли: игроки здесь не образуют коалиций для
    ФОРМИРОВАНИЯ нашего прироста, они просто теряют. Шепли применяется к
    вкладу факторов (``iki.causal.attribution``), и подменять им арифметику
    долей значило бы усложнять там, где сложность ничего не добавляет.
    """
    before, _p1 = profits_at(prices_before, firms_before, cfg)
    after, _p2 = profits_at(prices_after, firms_after, cfg)
    out: Dict[str, float] = {}
    for k, f in enumerate(firms_before):
        if k == our_idx:
            continue
        out[f.firm_id] = before[k] - after[k]
    return out


@dataclass(frozen=True)
class MarketPlay:
    """Итог многопользовательского прогона."""

    prices: List[float]
    shares: List[float]
    profits: List[float]
    converged: bool
    equilibrium: NashCheck
    coalition: Optional[CoalitionRisk]
    firm_ids: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {"prices": [round(p, 6) for p in self.prices],
                "shares": [round(s, 6) for s in self.shares],
                "profits": [round(x, 6) for x in self.profits],
                "converged": self.converged,
                "equilibrium": self.equilibrium.to_dict(),
                "coalition": self.coalition.to_dict() if self.coalition else None,
                "firm_ids": list(self.firm_ids)}


def play_market(firms: Sequence[FirmSpec], cfg: MarketConfig,
                reg: RegulatorSpec, our_idx: int = 0,
                check_coalitions: bool = True) -> MarketPlay:
    """Прогнать рынок из N игроков и проверить устойчивость итога."""
    if len(firms) > MAX_PLAYERS_EXACT:
        check_coalitions = False           # 2^N: честнее отказаться, чем считать вечно
    res = fictitious_play(firms, cfg, reg)
    eq = check_equilibrium(res.prices, firms, cfg)
    coal = (worst_coalition(res.prices, firms, cfg, our_idx)
            if check_coalitions else None)
    return MarketPlay(prices=res.prices, shares=res.shares, profits=res.profits,
                      converged=res.converged, equilibrium=eq, coalition=coal,
                      firm_ids=[f.firm_id for f in firms])


__all__ = ["NashCheck", "check_equilibrium", "CoalitionRisk", "worst_coalition",
           "share_attribution", "MarketPlay", "play_market",
           "MAX_PLAYERS_EXACT", "MAX_COALITION"]
