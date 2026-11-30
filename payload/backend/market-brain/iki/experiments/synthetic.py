# -*- coding: utf-8 -*-
"""Синтетический контроль: когда контрольных единиц слишком мало для DiD.

У МФО районов бывает восемь, а не восемьдесят. Разность-разностей на четырёх
контрольных районах даёт стандартную ошибку шире любого правдоподобного
эффекта — формально метод применим, практически бесполезен.

Синтетический контроль решает это иначе: вместо усреднения контрольных единиц
строится ИХ ВЗВЕШЕННАЯ КОМБИНАЦИЯ, повторяющая поведение подопытной единицы
до воздействия. Веса неотрицательны и суммируются в единицу — это не
техническое ограничение, а содержательное: контроль должен оставаться
интерполяцией существующих районов, а не экстраполяцией в несуществующий.

Отсюда честная граница метода: если ни одна комбинация не воспроизводит
предпериод, синтетического контроля не существует, и модуль возвращает
``fitted=False`` вместо подгонки. Плохо подогнанный предпериод означает, что
и «эффект» после воздействия — просто продолжение несовпадения.

Значимость оценивается перестановочным тестом: то же построение применяется к
каждой контрольной единице, как если бы воздействовали на неё. Если эффект
подопытной не выделяется на фоне этих плацебо, эффекта нет.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: предел итераций подгонки весов
MAX_ITERS = 400

#: шаг проекционного градиентного спуска
STEP = 0.05

#: отношение ошибки подгонки к разбросу ряда, выше которого контроль признан
#: непостроенным
MAX_PRE_RMSE_RATIO = 0.5

#: минимум доноров: из двух рядов «комбинация» вырождается
MIN_DONORS = 3


@dataclass(frozen=True)
class SyntheticControl:
    """Построенный контроль и оценка эффекта."""

    fitted: bool
    weights: Dict[str, float]
    pre_rmse: float
    effect: float
    effect_path: List[float]
    placebo_ranks: Optional[float] = None      # доля плацебо со слабее эффектом
    note: str = ""

    @property
    def significant(self) -> bool:
        """Значим, если сильнее ≥90% плацебо. Без плацебо — не значим."""
        return bool(self.fitted and self.placebo_ranks is not None
                    and self.placebo_ranks >= 0.9)

    def to_dict(self) -> Dict[str, Any]:
        return {"fitted": self.fitted,
                "weights": {k: round(v, 4)
                            for k, v in sorted(self.weights.items()) if v > 1e-4},
                "pre_rmse": round(self.pre_rmse, 6),
                "effect": round(self.effect, 6),
                "effect_path": [round(x, 6) for x in self.effect_path],
                "placebo_ranks": (None if self.placebo_ranks is None
                                  else round(self.placebo_ranks, 4)),
                "significant": self.significant, "note": self.note}


def _rmse(a: Sequence[float], b: Sequence[float]) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return float("inf")
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(n)) / n)


def _fit_weights(target: Sequence[float],
                 donors: Dict[str, Sequence[float]],
                 iters: int = MAX_ITERS, step: float = STEP
                 ) -> Dict[str, float]:
    """Подобрать веса симплекса экспоненциированным градиентом.

    Симплекс (веса ≥ 0, сумма = 1) удерживает контроль внутри выпуклой оболочки
    доноров. Свободный МНК подогнал бы предпериод точнее, но с отрицательными
    весами — то есть «контрольным районом» стал бы район с обратным знаком
    динамики, чего в реальности не существует.

    Проекционный спуск здесь неустойчив: у рядов есть общий уровень, градиент
    по абсолютной величине сравним с самими весами, и после обнуления
    отрицательных компонент решение колеблется, так и не сойдясь.
    Мультипликативное обновление ``w ← w·exp(−η·g)`` живёт на симплексе по
    построению и не требует проекции; градиент нормируется по максимуму, чтобы
    шаг не зависел от масштаба данных (у одного клиента суммы в сумах, у
    другого — в тысячах).
    """
    keys = sorted(donors)
    n = len(keys)
    w = [1.0 / n] * n
    T = len(target)
    eta = max(step, 1e-6) * 10.0
    for _ in range(iters):
        grad = [0.0] * n
        for t in range(T):
            pred = sum(w[j] * donors[keys[j]][t] for j in range(n))
            err = pred - target[t]
            for j in range(n):
                grad[j] += 2.0 * err * donors[keys[j]][t] / T
        gmax = max(abs(g) for g in grad) or 1.0
        w = [w[j] * math.exp(-eta * grad[j] / gmax) for j in range(n)]
        s = sum(w)
        w = [x / s for x in w] if s > 0 else [1.0 / n] * n
    return {keys[j]: w[j] for j in range(n)}


def fit_synthetic(target: Sequence[float], donors: Dict[str, Sequence[float]],
                  n_pre: int, *, placebo: bool = True) -> SyntheticControl:
    """Построить синтетический контроль для одной подопытной единицы.

    Args:
        target: ряд подопытной единицы (предпериод + период воздействия).
        donors: ряды контрольных единиц той же длины.
        n_pre: сколько первых точек относятся к предпериоду.
        placebo: гонять ли перестановочный тест по донорам.
    """
    donors = {k: list(v) for k, v in donors.items() if len(v) >= len(target)}
    if len(donors) < MIN_DONORS:
        return SyntheticControl(False, {}, float("inf"), 0.0, [], None,
                                "доноров %d < %d — комбинация вырождается"
                                % (len(donors), MIN_DONORS))
    if n_pre < 3 or n_pre >= len(target):
        return SyntheticControl(False, {}, float("inf"), 0.0, [], None,
                                "предпериод должен быть не короче 3 точек и "
                                "не покрывать весь ряд")

    pre_target = list(target[:n_pre])
    pre_donors = {k: v[:n_pre] for k, v in donors.items()}
    w = _fit_weights(pre_target, pre_donors)

    synth = [sum(w[k] * donors[k][t] for k in donors) for t in range(len(target))]
    pre_rmse = _rmse(pre_target, synth[:n_pre])
    spread = statistics.pstdev(pre_target) if len(pre_target) > 1 else 0.0
    if spread > 0 and pre_rmse / spread > MAX_PRE_RMSE_RATIO:
        return SyntheticControl(False, w, pre_rmse, 0.0, [], None,
                                "предпериод не воспроизводится (RMSE %.4f при "
                                "разбросе %.4f) — синтетического контроля не "
                                "существует" % (pre_rmse, spread))

    path = [target[t] - synth[t] for t in range(n_pre, len(target))]
    effect = statistics.fmean(path) if path else 0.0

    ranks = None
    if placebo and len(donors) >= MIN_DONORS:
        stronger = 0
        total = 0
        for held in sorted(donors):
            rest = {k: v for k, v in donors.items() if k != held}
            if len(rest) < MIN_DONORS - 1:
                continue
            sub = fit_synthetic(donors[held], rest, n_pre, placebo=False)
            if not sub.fitted:
                continue
            total += 1
            if abs(sub.effect) < abs(effect):
                stronger += 1
        ranks = (stronger / total) if total else None

    note = "контроль построен"
    if ranks is None:
        note += "; плацебо-тест не проведён — значимость не установлена"
    elif ranks < 0.9:
        note += ("; эффект не выделяется на фоне плацебо (%.0f%%)"
                 % (ranks * 100))
    return SyntheticControl(True, w, pre_rmse, effect, path, ranks, note)


def match_controls(target: Sequence[float],
                   candidates: Dict[str, Sequence[float]], n_pre: int,
                   k: int = 5) -> List[str]:
    """Отобрать доноров, ближайших к подопытной единице по предпериоду.

    Отбор по ПРЕДПЕРИОДУ — принципиально: отбирать по периоду воздействия
    значит выбирать доноров, похожих на результат, и гарантированно занулять
    эффект.
    """
    pre = list(target[:n_pre])
    scored: List[Tuple[float, str]] = []
    for name, series in candidates.items():
        if len(series) < n_pre:
            continue
        scored.append((_rmse(pre, list(series)[:n_pre]), name))
    scored.sort()
    return [name for _d, name in scored[:max(1, k)]]


__all__ = ["SyntheticControl", "fit_synthetic", "match_controls", "MIN_DONORS",
           "MAX_PRE_RMSE_RATIO"]
