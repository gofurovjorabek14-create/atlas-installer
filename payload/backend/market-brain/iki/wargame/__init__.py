# -*- coding: utf-8 -*-
"""Варргейминг: игра с конкурентом и точка слома. Флаг ``IKI_WARGAME``.

Припаян к :mod:`iki.engine.market_game` — вызывает его, ядро о нём не знает.
"""
from .state import (TYPES, ASYMMETRY_EPSILON, RivalBelief, Move,
                    MoveEvaluation, update_type)
from .breakpoint import (LiquidityFilter, BreakEstimate, break_probability,
                         marker_matrix)
from .game import PlayResult, fictitious_play, response_to_move, profits_at
from .guard import gate_move, war_probability, DOMINANCE_WATCH
from .evaluate import evaluate_move, rank_moves
from .store import WargameStore
from .multiplayer import (NashCheck, check_equilibrium, CoalitionRisk,
                          worst_coalition, share_attribution, MarketPlay,
                          play_market)
from .stochastic import (REGIMES, OUParams, MarketProcess, Distribution,
                         simulate_move, regime_probabilities, make_rngs)

__all__ = ["TYPES", "ASYMMETRY_EPSILON", "RivalBelief", "Move",
           "MoveEvaluation", "update_type", "LiquidityFilter", "BreakEstimate",
           "break_probability", "marker_matrix", "PlayResult",
           "fictitious_play", "response_to_move", "profits_at", "gate_move",
           "war_probability", "DOMINANCE_WATCH", "evaluate_move", "rank_moves",
           "WargameStore", "NashCheck", "check_equilibrium", "CoalitionRisk",
           "worst_coalition", "share_attribution", "MarketPlay", "play_market",
           "REGIMES", "OUParams", "MarketProcess", "Distribution",
           "simulate_move", "regime_probabilities", "make_rngs"]
