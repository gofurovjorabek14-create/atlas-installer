# -*- coding: utf-8 -*-
"""Двухскоростной пересчёт весов: быстрый — масштаб, медленный — структура.

Разделение не косметическое. Единичное отклонение почти всегда означает «мы
неверно оценили величину» и почти никогда — «связи не существует». Смешать эти
два вывода в одном обновлении значит переписывать причинный граф по шуму;
именно поэтому в ``macro/loop.py`` уже стоит ``MIN_OUTCOMES_FOR_LESSON``.

Быстрый контур — рекурсивный МНК с забывающим фактором λ:

    K = P·x / (λ + xᵀ·P·x),   w ← w + K·(y − xᵀw),   P ← (P − K·xᵀ·P) / λ

Эффективная память ≈ 1/(1−λ). При λ=0.97 это ~33 наблюдения: реакция начинается
с первого факта, но полный разворот весов требует накопления. Это и есть
управляемый ответ на требование «мгновенности» — мгновенная реакция без
мгновенного забвения всего, что известно.

Медленный контур структуру САМ не меняет: он вызывает существующий
``causal.discovery.discover`` с его перестановочными p-значениями и BH-FDR.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .. import config

#: забывающий фактор быстрого контура
LAMBDA = 0.97

#: стартовая «неуверенность» ковариации: большая P означает «весов ещё нет,
#: учись быстро»
P0 = 100.0

#: во сколько раз раздувается ковариация при смене режима
REGIME_INFLATION = 5.0

#: порог CUSUM-статистики невязок, выше которого объявляется смена режима
REGIME_BREAK_THRESHOLD = 4.0

#: минимум закрытых пар, ниже которого структура не пересматривается
MIN_PAIRS_FOR_STRUCTURE = 12


@dataclass
class TwoSpeedUpdater:
    """Веса быстрого контура + журнал невязок для детектора режима."""

    keys: List[str]
    w: List[float] = field(default_factory=list)
    P: List[List[float]] = field(default_factory=list)
    lam: float = LAMBDA
    n_updates: int = 0
    cusum_hi: float = 0.0
    cusum_lo: float = 0.0
    regime_breaks: int = 0
    residuals: List[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        k = len(self.keys)
        if not self.w:
            self.w = [0.0] * k
        if not self.P:
            self.P = [[P0 if i == j else 0.0 for j in range(k)] for i in range(k)]

    # -- быстрый контур ---------------------------------------------------
    def fast_update(self, x: Sequence[float], y: float) -> float:
        """Один шаг RLS. Возвращает невязку ДО обновления (ошибку прогноза)."""
        k = len(self.w)
        Px = [sum(self.P[i][j] * x[j] for j in range(k)) for i in range(k)]
        denom = self.lam + sum(x[i] * Px[i] for i in range(k))
        if denom <= 1e-12:
            return 0.0
        K = [Px[i] / denom for i in range(k)]
        pred = sum(self.w[i] * x[i] for i in range(k))
        err = float(y) - pred
        self.w = [self.w[i] + K[i] * err for i in range(k)]
        self.P = [[(self.P[i][j] - K[i] * Px[j]) / self.lam for j in range(k)]
                  for i in range(k)]
        self.n_updates += 1
        self.residuals.append(err)
        self._track_regime(err)
        return err

    def predict(self, x: Sequence[float]) -> float:
        return sum(self.w[i] * x[i] for i in range(len(self.w)))

    # -- детектор смены режима -------------------------------------------
    def _track_regime(self, err: float) -> None:
        """CUSUM по невязкам: систематический сдвиг ошибки = смена режима.

        При срабатывании ковариация РАЗДУВАЕТСЯ, но веса НЕ обнуляются.
        Обнуление весов означало бы потерю всего накопленного знания из-за
        одного шока — а шок проходит, знание нет.
        """
        scale = self._residual_scale()
        z = err / scale
        self.cusum_hi = max(0.0, self.cusum_hi + z - 0.5)
        self.cusum_lo = max(0.0, self.cusum_lo - z - 0.5)
        if max(self.cusum_hi, self.cusum_lo) >= REGIME_BREAK_THRESHOLD:
            k = len(self.w)
            self.P = [[self.P[i][j] * REGIME_INFLATION for j in range(k)]
                      for i in range(k)]
            self.cusum_hi = self.cusum_lo = 0.0
            self.regime_breaks += 1

    def _residual_scale(self) -> float:
        tail = self.residuals[-40:]
        if len(tail) < 5:
            return 1.0
        mean = sum(tail) / len(tail)
        var = sum((r - mean) ** 2 for r in tail) / len(tail)
        return max(math.sqrt(var), 1e-6)

    def rmse(self, last: int = 40) -> Optional[float]:
        tail = self.residuals[-last:]
        if not tail:
            return None
        return math.sqrt(sum(r * r for r in tail) / len(tail))

    # -- медленный контур -------------------------------------------------
    def slow_update(self, geo: str, product_ref: str,
                    n_pairs: int) -> Dict[str, Any]:
        """Пересмотр СТРУКТУРЫ через существующий causal.discovery.

        Ничего не изобретает: вся статистика — перестановочные p-значения и
        контроль FDR — уже реализована в ядре. Здесь только условие вызова.
        """
        if n_pairs < MIN_PAIRS_FOR_STRUCTURE:
            return {"applied": False,
                    "reason": "пар %d < %d: структура не пересматривается"
                              % (n_pairs, MIN_PAIRS_FOR_STRUCTURE)}
        try:
            from ..causal.discovery import discover, CandidateStore
        except Exception as e:                       # pragma: no cover
            return {"applied": False,
                    "reason": "каузальный слой недоступен: %s" % type(e).__name__}
        try:
            rep = discover(geo, product_ref)
            path = CandidateStore().publish(rep)
            return {"applied": True, "published": str(path),
                    "edges": len(getattr(rep, "edges", []) or [])}
        except Exception as e:
            return {"applied": False, "reason": "%s" % type(e).__name__}

    # -- персистентность --------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {"keys": self.keys, "w": self.w, "P": self.P, "lam": self.lam,
                "n_updates": self.n_updates, "regime_breaks": self.regime_breaks,
                "residuals": self.residuals[-200:]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TwoSpeedUpdater":
        return cls(keys=list(d.get("keys") or []), w=list(d.get("w") or []),
                   P=[list(r) for r in (d.get("P") or [])],
                   lam=float(d.get("lam", LAMBDA)),
                   n_updates=int(d.get("n_updates", 0)),
                   regime_breaks=int(d.get("regime_breaks", 0)),
                   residuals=list(d.get("residuals") or []))

    @staticmethod
    def _path(geo: str, product_ref: str, root: Optional[Path] = None) -> Path:
        base = Path(root) if root else config.ffc_dir()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in product_ref)
        return base / ("weights.%s.%s.json" % (geo.upper(), safe or "all"))

    def save(self, geo: str, product_ref: str,
             root: Optional[Path] = None) -> Path:
        p = self._path(geo, product_ref, root)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        return p

    @classmethod
    def load(cls, geo: str, product_ref: str, keys: Sequence[str],
             root: Optional[Path] = None) -> "TwoSpeedUpdater":
        p = cls._path(geo, product_ref, root)
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as f:
                    return cls.from_dict(json.load(f))
            except (OSError, json.JSONDecodeError):
                pass
        return cls(keys=list(keys))


__all__ = ["TwoSpeedUpdater", "LAMBDA", "REGIME_INFLATION",
           "REGIME_BREAK_THRESHOLD", "MIN_PAIRS_FOR_STRUCTURE"]
