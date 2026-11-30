# -*- coding: utf-8 -*-
"""Стохастическая среда игры: рынок не детерминирован.

Игра из :mod:`iki.wargame.game` детерминирована: при одних ценах — один исход.
Реальный рынок так себя не ведёт. Спрос колеблется, режимы переключаются
(нормальный / ужесточение / отток фондирования), приходят редкие крупные шоки —
девальвация, закрытие коридора переводов, внезапная норма регулятора.

Реализованы три процесса, каждый отдельно тестируем:

* **Орнштейна–Уленбека** для спроса — возвращение к среднему. Броуновское
  движение здесь неверно: спрос на микрозаймы не уходит в бесконечность, он
  колеблется вокруг уровня, задаваемого доходами населения.
* **Марковское переключение режимов** — матрица переходов с УСТОЙЧИВЫМИ
  состояниями (высокая вероятность остаться), потому что режим рынка меняется
  редко, а модель со свободным переключением даёт дрожащий бессмысленный
  прогноз.
* **Скачки Пуассона** — редкие крупные события. Именно они, а не колебания,
  определяют, переживёт ли конкурент год.

Итог — не средний исход, а РАСПРЕДЕЛЕНИЕ, из которого берутся квантили. Средний
исход по стохастическому рынку — величина, которая почти никогда не наступает.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

#: режимы рынка. Совпадают по смыслу с ``MarketState.regime`` ядра, чтобы
#: стохастический слой и реактивный контур говорили об одном и том же.
REGIMES = ("normal", "tightening", "funding_stress")

#: матрица переходов режимов за месяц. Диагональ высокая: режим — состояние
#: рынка, а не настроение; он держится кварталами.
REGIME_TRANSITION: Dict[str, Dict[str, float]] = {
    "normal": {"normal": 0.90, "tightening": 0.07, "funding_stress": 0.03},
    "tightening": {"normal": 0.20, "tightening": 0.72, "funding_stress": 0.08},
    "funding_stress": {"normal": 0.15, "tightening": 0.25, "funding_stress": 0.60},
}

#: множители спроса по режимам
REGIME_DEMAND = {"normal": 1.0, "tightening": 0.82, "funding_stress": 0.65}

#: интенсивность редких шоков (событий в месяц) и их средний размер
JUMP_INTENSITY = 0.05
JUMP_MEAN = -0.25


@dataclass(frozen=True)
class OUParams:
    """Параметры возвращения к среднему."""

    theta: float = 0.35        # скорость возврата
    mu: float = 1.0            # уровень
    sigma: float = 0.12        # волатильность

    def step(self, x: float, z: float, dt: float = 1.0) -> float:
        """Один шаг Эйлера–Маруямы."""
        return (x + self.theta * (self.mu - x) * dt
                + self.sigma * math.sqrt(dt) * z)


@dataclass
class MarketProcess:
    """Совместный процесс: спрос (ОУ) × режим (Марков) × скачки (Пуассон)."""

    ou: OUParams = field(default_factory=OUParams)
    regime: str = "normal"
    demand: float = 1.0
    jump_intensity: float = JUMP_INTENSITY
    jump_mean: float = JUMP_MEAN
    n_jumps: int = 0

    def step(self, rnd: Callable[[], float],
             unif: Callable[[], float]) -> Tuple[float, str, bool]:
        """Шаг процесса. Возвращает ``(спрос, режим, был_ли_скачок)``.

        Порядок намеренный: сначала режим (медленное состояние), потом спрос в
        нём, потом скачок. Обратный порядок дал бы скачок, размазанный по
        режиму, которого в момент скачка ещё не было.
        """
        u = unif()
        acc = 0.0
        row = REGIME_TRANSITION[self.regime]
        for r in REGIMES:                      # фиксированный порядок → детерминизм
            acc += row[r]
            if u <= acc:
                self.regime = r
                break
        self.demand = self.ou.step(self.demand, rnd())
        jumped = False
        if unif() < self.jump_intensity:
            self.demand *= (1.0 + self.jump_mean * abs(rnd()))
            self.n_jumps += 1
            jumped = True
        self.demand = max(0.05, self.demand)
        return self.demand * REGIME_DEMAND[self.regime], self.regime, jumped


@dataclass(frozen=True)
class Distribution:
    """Распределение исхода: квантили, а не среднее."""

    n: int
    mean: float
    q05: float
    q25: float
    q50: float
    q75: float
    q95: float
    p_loss: float                  # доля траекторий с отрицательным исходом
    worst: float

    def to_dict(self) -> Dict[str, Any]:
        return {"n": self.n, "mean": round(self.mean, 6),
                "q05": round(self.q05, 6), "q25": round(self.q25, 6),
                "q50": round(self.q50, 6), "q75": round(self.q75, 6),
                "q95": round(self.q95, 6), "p_loss": round(self.p_loss, 4),
                "worst": round(self.worst, 6)}

    @classmethod
    def of(cls, xs: Sequence[float]) -> "Distribution":
        s = sorted(xs)
        n = len(s)
        if n == 0:
            return cls(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        def q(p: float) -> float:
            i = min(n - 1, max(0, int(round(p * (n - 1)))))
            return s[i]

        return cls(n=n, mean=sum(s) / n, q05=q(0.05), q25=q(0.25), q50=q(0.50),
                   q75=q(0.75), q95=q(0.95),
                   p_loss=sum(1 for x in s if x < 0) / n, worst=s[0])


def make_rngs(seed: int) -> Tuple[Callable[[], float], Callable[[], float]]:
    """Пара генераторов: нормальный и равномерный, детерминированные по seed."""
    try:
        import numpy as _np
        g = _np.random.default_rng(seed)
        return (lambda: float(g.standard_normal()), lambda: float(g.random()))
    except Exception:                                # pragma: no cover
        import random as _r
        r = _r.Random(seed)
        return (lambda: r.gauss(0.0, 1.0), lambda: r.random())


def simulate_move(payoff_fn: Callable[[float, str], float], *,
                  periods: int = 12, n_paths: int = 2000,
                  seed: int = 20260816,
                  process: Optional[MarketProcess] = None) -> Distribution:
    """Прогнать ход через стохастический рынок.

    ``payoff_fn(спрос, режим)`` — выигрыш за период при данном состоянии рынка.
    Вызывающая сторона обычно передаёт сюда результат детерминированной игры,
    масштабированный текущим спросом: игра отвечает «сколько мы возьмём», а
    процесс — «сколько там будет, что брать».
    """
    rnd, unif = make_rngs(seed)
    out: List[float] = []
    for _ in range(n_paths):
        proc = MarketProcess(ou=(process.ou if process else OUParams()),
                             regime=(process.regime if process else "normal"),
                             demand=(process.demand if process else 1.0),
                             jump_intensity=(process.jump_intensity if process
                                             else JUMP_INTENSITY),
                             jump_mean=(process.jump_mean if process
                                        else JUMP_MEAN))
        total = 0.0
        for _p in range(periods):
            d, reg, _j = proc.step(rnd, unif)
            total += payoff_fn(d, reg)
        out.append(total)
    return Distribution.of(out)


def regime_probabilities(start: str = "normal", periods: int = 12
                         ) -> Dict[str, float]:
    """Распределение режимов через ``periods`` месяцев (степень матрицы).

    Считается точно, а не Монте-Карло: цепь конечная, и приближать точную
    величину выборкой значило бы добавить шум без причины.
    """
    dist = {r: (1.0 if r == start else 0.0) for r in REGIMES}
    for _ in range(max(0, periods)):
        nxt = {r: 0.0 for r in REGIMES}
        for src, p in dist.items():
            for dst, q in REGIME_TRANSITION[src].items():
                nxt[dst] += p * q
        dist = nxt
    return {r: round(dist[r], 6) for r in REGIMES}


__all__ = ["REGIMES", "REGIME_TRANSITION", "REGIME_DEMAND", "OUParams",
           "MarketProcess", "Distribution", "simulate_move",
           "regime_probabilities", "make_rngs"]
