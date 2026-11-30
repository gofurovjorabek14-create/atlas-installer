# -*- coding: utf-8 -*-
"""Экспериментальный контур. Флаг ``IKI_EXPERIMENTS``.

Без него утверждение «кампания дала эффект» неотличимо от сезонного роста.
"""
from .design import (Design, Effect, difference_in_differences,
                     ExperimentStore, DesignLocked, MIN_UNITS, MIN_PRE_PERIODS)
from .synthetic import SyntheticControl, fit_synthetic, match_controls

__all__ = ["Design", "Effect", "difference_in_differences", "ExperimentStore",
           "DesignLocked", "MIN_UNITS", "MIN_PRE_PERIODS", "SyntheticControl",
           "fit_synthetic", "match_controls"]
