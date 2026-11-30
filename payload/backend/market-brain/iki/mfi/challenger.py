# -*- coding: utf-8 -*-
"""Челленджер: модель, которая обязана доказать право на решение.

В докстринге скоринговой карты сказано, что бустинг остаётся челленджером и в
решение не входит, пока не побьёт базовую линию на отложенной по времени
выборке. Здесь это утверждение перестаёт быть намерением и становится кодом:
челленджер реализован, и вместе с ним — гейт, который его не пускает.

Модель — градиентный бустинг на пнях (деревьях глубины один) поверх WOE-
признаков. Пни выбраны не из аскетизма: на кредитных данных с двумя-тремя
десятками признаков и десятками тысяч наблюдений глубокие деревья выигрывают
доли процента AUC и теряют всякую объяснимость, а объяснимость здесь —
требование, а не удобство. Внешних зависимостей нет: numpy используется, если
доступен, иначе тот же расчёт на чистом Python.

ЧЕТЫРЕ УСЛОВИЯ ДОПУСКА, все обязательны:

1. **Превосходство вне выборки.** Gini на отложенной ПО ВРЕМЕНИ части выше
   базовой не менее чем на ``MIN_GINI_GAIN``. Случайное разбиение здесь
   недопустимо: модель работает на будущем, которого не видела.
2. **Устойчивость превосходства.** Выигрыш держится на КАЖДОМ из под-периодов
   отложенной части, а не только в среднем. Модель, выигравшая в одном месяце
   и проигравшая в другом, поймала режим, а не закономерность.
3. **Не хуже по калибровке.** Ранжировать лучше и при этом врать в вероятности
   — обычное свойство бустинга. Для лимитов и резервов важна вероятность.
4. **Объяснимость каждого решения.** Вклады признаков доступны; решение без
   причины заёмщику не предъявляется.

Провал любого условия оставляет в продакшне базовую карту. Это не
перестраховка: разница в пару пунктов Gini не стоит потери объяснимости, а
необъяснённый отказ в кредите — юридический риск.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: минимальный прирост Gini, ниже которого челленджер не допускается
MIN_GINI_GAIN = 0.03

#: на сколько под-периодов режется отложенная часть для проверки устойчивости
STABILITY_FOLDS = 3

#: во сколько раз челленджеру позволено быть хуже базы по калибровке
MAX_ECE_RATIO = 1.15

#: число раундов бустинга и темп обучения
N_ROUNDS = 60
LEARNING_RATE = 0.1

#: минимум наблюдений в листе пня
MIN_LEAF = 30


@dataclass(frozen=True)
class Stump:
    """Пень: один признак, один порог, два значения."""

    feature: int
    threshold: float
    left: float
    right: float

    def predict(self, x: Sequence[float]) -> float:
        return self.left if x[self.feature] <= self.threshold else self.right

    def to_dict(self) -> Dict[str, Any]:
        return {"feature": self.feature, "threshold": round(self.threshold, 6),
                "left": round(self.left, 6), "right": round(self.right, 6)}


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _fit_stump(X: Sequence[Sequence[float]], resid: Sequence[float],
               min_leaf: int = MIN_LEAF) -> Optional[Stump]:
    """Найти пень, лучше всего объясняющий остатки (минимум SSE)."""
    n = len(resid)
    if n < min_leaf * 2:
        return None
    k = len(X[0])
    best: Optional[Stump] = None
    best_sse = float("inf")
    for j in range(k):
        vals = sorted({x[j] for x in X})
        if len(vals) < 2:
            continue
        # пороги — по квантилям значений, не по всем: перебор всех значений
        # на ста тысячах наблюдений превращает обучение в часы без выигрыша
        cuts = [vals[int(len(vals) * q)] for q in (0.2, 0.4, 0.5, 0.6, 0.8)]
        for t in sorted(set(cuts)):
            ls = [resid[i] for i in range(n) if X[i][j] <= t]
            rs = [resid[i] for i in range(n) if X[i][j] > t]
            if len(ls) < min_leaf or len(rs) < min_leaf:
                continue
            lm, rm = statistics.fmean(ls), statistics.fmean(rs)
            sse = sum((v - lm) ** 2 for v in ls) + sum((v - rm) ** 2 for v in rs)
            if sse < best_sse:
                best_sse = sse
                best = Stump(j, float(t), lm, rm)
    return best


@dataclass
class Challenger:
    """Обученный челленджер. Сам по себе он ничего не решает."""

    stumps: List[Stump] = field(default_factory=list)
    base_score: float = 0.0
    features: List[str] = field(default_factory=list)
    lr: float = LEARNING_RATE
    trained: bool = False
    note: str = ""

    def raw(self, x: Sequence[float]) -> float:
        return self.base_score + self.lr * sum(s.predict(x) for s in self.stumps)

    def pd(self, x: Sequence[float]) -> float:
        return _sigmoid(self.raw(x))

    def explain(self, x: Sequence[float], top: int = 3) -> List[Dict[str, Any]]:
        """Вклад каждого признака: сумма выходов пней, стоящих на нём.

        Объяснимость бустинга на пнях получается бесплатно: каждый пень
        относится ровно к одному признаку, поэтому вклад признака — это
        сумма его пней, а не аппроксимация чужим методом.
        """
        acc: Dict[int, float] = {}
        for s in self.stumps:
            acc[s.feature] = acc.get(s.feature, 0.0) + self.lr * s.predict(x)
        rows = [{"feature": self.features[i] if i < len(self.features) else str(i),
                 "contribution": round(v, 5),
                 "direction": "повышает риск" if v > 0 else "снижает риск"}
                for i, v in acc.items()]
        rows.sort(key=lambda r: -abs(r["contribution"]))
        return rows[:top]

    def to_dict(self) -> Dict[str, Any]:
        return {"trained": self.trained, "n_stumps": len(self.stumps),
                "features": list(self.features),
                "base_score": round(self.base_score, 5), "lr": self.lr,
                "note": self.note}


def train_challenger(X: Sequence[Sequence[float]], y: Sequence[int],
                     features: Sequence[str], *, n_rounds: int = N_ROUNDS,
                     lr: float = LEARNING_RATE) -> Challenger:
    """Обучить бустинг на пнях. Логистическая функция потерь."""
    ch = Challenger(features=list(features), lr=lr)
    n = len(y)
    if n < MIN_LEAF * 4 or sum(y) < 10 or sum(y) == n:
        ch.note = "наблюдений или дефолтов не хватает — челленджер не обучается"
        return ch
    p0 = sum(y) / n
    ch.base_score = math.log(p0 / (1.0 - p0)) if 0 < p0 < 1 else 0.0
    scores = [ch.base_score] * n
    for _ in range(n_rounds):
        resid = [y[i] - _sigmoid(scores[i]) for i in range(n)]
        st = _fit_stump(X, resid)
        if st is None:
            break
        ch.stumps.append(st)
        for i in range(n):
            scores[i] += lr * st.predict(X[i])
    ch.trained = bool(ch.stumps)
    ch.note = "обучено %d пней на %d наблюдениях" % (len(ch.stumps), n)
    return ch


# ==========================================================================
# Гейт допуска
# ==========================================================================
@dataclass(frozen=True)
class Verdict:
    """Итог сравнения. ``promoted=False`` — в продакшне остаётся база."""

    promoted: bool
    gini_base: Optional[float]
    gini_challenger: Optional[float]
    gain: Optional[float]
    stable: bool
    ece_base: Optional[float]
    ece_challenger: Optional[float]
    fold_gains: List[float] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"promoted": self.promoted,
                "gini_base": (None if self.gini_base is None
                              else round(self.gini_base, 4)),
                "gini_challenger": (None if self.gini_challenger is None
                                    else round(self.gini_challenger, 4)),
                "gain": (None if self.gain is None else round(self.gain, 4)),
                "stable": self.stable,
                "fold_gains": [round(g, 4) for g in self.fold_gains],
                "ece_base": (None if self.ece_base is None
                             else round(self.ece_base, 5)),
                "ece_challenger": (None if self.ece_challenger is None
                                   else round(self.ece_challenger, 5)),
                "reasons": list(self.reasons)}


def _gini_from_scores(scores: Sequence[float], y: Sequence[int]
                      ) -> Optional[float]:
    """Gini через формулу Манна–Уитни — та же, что в scorecard.gini."""
    n_pos = sum(y)
    n_neg = len(y) - n_pos
    if not n_pos or not n_neg:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for t in range(i, j + 1):
            ranks[order[t]] = avg
        i = j + 1
    sum_pos = sum(ranks[i] for i in range(len(y)) if y[i] == 1)
    auc = (sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return 2.0 * auc - 1.0


def _ece_from_scores(probs: Sequence[float], y: Sequence[int],
                     n_bins: int = 10) -> Optional[float]:
    if not probs:
        return None
    pairs = sorted(zip(probs, y))
    n = len(pairs)
    total = 0.0
    for i in range(n_bins):
        chunk = pairs[i * n // n_bins:(i + 1) * n // n_bins]
        if not chunk:
            continue
        total += len(chunk) / n * abs(statistics.fmean(p for p, _ in chunk)
                                      - statistics.fmean(t for _, t in chunk))
    return total


def evaluate_challenger(base_scores: Sequence[float],
                        base_probs: Sequence[float],
                        ch_scores: Sequence[float],
                        ch_probs: Sequence[float],
                        y: Sequence[int], *,
                        min_gain: float = MIN_GINI_GAIN,
                        folds: int = STABILITY_FOLDS,
                        max_ece_ratio: float = MAX_ECE_RATIO) -> Verdict:
    """Пустить ли челленджер в продакшн. По умолчанию — нет.

    Выборка обязана быть отложенной ПО ВРЕМЕНИ и передаётся уже в
    хронологическом порядке: под-периоды режутся подряд, потому что проверяется
    устойчивость во времени, а не по случайным подмножествам.
    """
    reasons: List[str] = []
    g_base = _gini_from_scores(base_scores, y)
    g_ch = _gini_from_scores(ch_scores, y)
    if g_base is None or g_ch is None:
        return Verdict(False, g_base, g_ch, None, False, None, None, [],
                       ["на отложенной части один класс — сравнение невозможно"])

    gain = g_ch - g_base
    if gain < min_gain:
        reasons.append("прирост Gini %.4f меньше порога %.2f — разница не "
                       "стоит потери объяснимости" % (gain, min_gain))

    # --- устойчивость по под-периодам -------------------------------------
    n = len(y)
    fold_gains: List[float] = []
    stable = True
    if n >= folds * 40:
        for f in range(folds):
            lo, hi = f * n // folds, (f + 1) * n // folds
            yy = list(y[lo:hi])
            if sum(yy) == 0 or sum(yy) == len(yy):
                continue
            gb = _gini_from_scores(base_scores[lo:hi], yy)
            gc = _gini_from_scores(ch_scores[lo:hi], yy)
            if gb is None or gc is None:
                continue
            fold_gains.append(gc - gb)
        if fold_gains and min(fold_gains) <= 0:
            stable = False
            reasons.append("выигрыш не держится на всех под-периодах "
                           "(худший %.4f) — поймана не закономерность, а режим"
                           % min(fold_gains))
    else:
        stable = False
        reasons.append("отложенная часть слишком мала для проверки "
                       "устойчивости во времени")

    # --- калибровка --------------------------------------------------------
    e_base = _ece_from_scores(base_probs, y)
    e_ch = _ece_from_scores(ch_probs, y)
    if e_base is not None and e_ch is not None and e_base > 0:
        if e_ch > e_base * max_ece_ratio:
            reasons.append("калибровка хуже базовой в %.2f раза — для лимитов "
                           "и резервов важна вероятность, а не только порядок"
                           % (e_ch / e_base))

    promoted = not reasons
    if promoted:
        reasons.append("челленджер превзошёл базу устойчиво и без потери "
                       "калибровки — допускается в решение")
    return Verdict(promoted, g_base, g_ch, gain, stable, e_base, e_ch,
                   fold_gains, reasons)


def compare(card: Any, rows_train: Sequence[Dict[str, Any]],
            rows_holdout: Sequence[Dict[str, Any]], target: str
            ) -> Tuple[Challenger, Verdict]:
    """Обучить челленджер на тех же признаках и вынести вердикт.

    ``rows_holdout`` обязан быть ПОЗЖЕ ``rows_train`` по времени — это условие
    вызывающей стороны, здесь оно не проверяется, но нарушение обесценивает
    весь вердикт.
    """
    feats = list(getattr(card, "features", ()))
    if not feats:
        return Challenger(), Verdict(False, None, None, None, False, None,
                                     None, [], ["базовая карта не обучена"])

    def woe_matrix(rows: Sequence[Dict[str, Any]]) -> List[List[float]]:
        return [[card.binnings[f].transform(r.get(f)) for f in feats]
                for r in rows]

    Xtr, ytr = woe_matrix(rows_train), [1 if r.get(target) else 0
                                        for r in rows_train]
    ch = train_challenger(Xtr, ytr, feats)
    if not ch.trained:
        return ch, Verdict(False, None, None, None, False, None, None, [],
                           [ch.note])

    Xho = woe_matrix(rows_holdout)
    yho = [1 if r.get(target) else 0 for r in rows_holdout]
    base_scores = [card.raw_score(r) for r in rows_holdout]
    base_probs = [card.pd(r) for r in rows_holdout]
    ch_scores = [ch.raw(x) for x in Xho]
    ch_probs = [ch.pd(x) for x in Xho]
    return ch, evaluate_challenger(base_scores, base_probs, ch_scores,
                                   ch_probs, yho)


__all__ = ["Stump", "Challenger", "train_challenger", "Verdict",
           "evaluate_challenger", "compare", "MIN_GINI_GAIN",
           "STABILITY_FOLDS", "MAX_ECE_RATIO"]
