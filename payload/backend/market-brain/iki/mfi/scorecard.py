# -*- coding: utf-8 -*-
"""Скоринговая карта: WOE-биннинг, логистическая регрессия, калибровка.

Объяснимость здесь не пожелание, а требование: кредитный комитет обязан видеть
причину отказа, а заёмщик — иметь возможность её оспорить. Поэтому продакшн-
контур — логистическая регрессия на WOE-преобразованных признаках, а бустинг
остаётся челленджером и в решение не входит, пока не побьёт базу на
отложенной по времени выборке.

Три места, где обычно ломается кредитный скоринг, и что здесь сделано:

1. **Смещение отбора.** Модель учится на одобренных, а у отказанных исхода нет.
   Обучение только на одобренных даёт карту, которая хороша ровно там, где
   старая политика уже работала. Реализован простейший честный reject
   inference: отказанным приписывается исход по экстраполяции с явной пометкой
   ``inferred``, и отдельно считается, насколько результат от этого зависит.

2. **Некалиброванный балл.** Ранжирование (Gini) и вероятность — разные вещи.
   Модель может отлично ранжировать и при этом систематически завышать PD
   вдвое. Поэтому после обучения идёт калибровка Платта на отложенной части и
   отчёт ECE.

3. **Интервал вместо точки.** Выход — не «PD = 11%», а «PD ∈ [8%, 14%] при
   покрытии 90%», через существующий конформный слой платформы
   (:mod:`iki.accuracy.conformal`). Точка в кредитном решении создаёт ложную
   уверенность там, где выборка мала.

Бин с числом наблюдений ниже порога НЕ получает собственный WOE: он
объединяется с соседним. Иначе редкая категория с тремя дефолтами из трёх даёт
WOE в бесконечность, и один такой бин определяет всю карту.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import (Any, Callable, Dict, Iterable, List, Optional, Sequence,
                    Tuple)

#: минимум наблюдений в бине
MIN_BIN = 30

#: минимальная доля класса в бине, ниже которой применяется сглаживание
LAPLACE = 0.5

#: сколько бинов делать для числового признака
DEFAULT_BINS = 5

#: порог информационной ценности, ниже которого признак не берётся в модель.
#: Одного порога НЕДОСТАТОЧНО: на выборке в несколько сотен наблюдений
#: случайный шум набирает IV около 0.02 просто от подгонки границ бинов.
#: Поэтому кроме порога признак проходит перестановочную проверку — тем же
#: приёмом, что применяется к p-значениям в ``iki.causal.discovery``.
MIN_IV = 0.02

#: сколько перестановок меток для проверки значимости IV
IV_PERMUTATIONS = 20

#: во сколько раз IV признака должна превышать IV на перемешанных метках
IV_MARGIN = 1.3

#: доля истории под отложенную проверку (по времени)
HOLDOUT_SHARE = 0.3


@dataclass(frozen=True)
class Bin:
    """Один бин признака с его весом доказательства."""

    label: str
    lo: Optional[float]
    hi: Optional[float]
    n: int
    n_bad: int
    woe: float
    iv_part: float

    @property
    def bad_rate(self) -> float:
        return self.n_bad / max(1, self.n)

    def contains(self, value: Any) -> bool:
        if self.lo is None and self.hi is None:
            return str(value) == self.label
        if value is None:
            return False
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False
        lo = self.lo if self.lo is not None else -math.inf
        hi = self.hi if self.hi is not None else math.inf
        return lo <= v < hi

    def to_dict(self) -> Dict[str, Any]:
        return {"label": self.label, "lo": self.lo, "hi": self.hi, "n": self.n,
                "n_bad": self.n_bad, "bad_rate": round(self.bad_rate, 4),
                "woe": round(self.woe, 4), "iv_part": round(self.iv_part, 5)}


@dataclass
class FeatureBinning:
    """Биннинг одного признака и его информационная ценность."""

    name: str
    bins: List[Bin] = field(default_factory=list)
    iv: float = 0.0
    kind: str = "numeric"
    missing_woe: float = 0.0
    note: str = ""

    def transform(self, value: Any) -> float:
        """WOE значения. Пропуск получает СВОЙ вес, а не ноль.

        Ноль означал бы «нейтральное значение», а пропуск в кредитных данных
        нейтральным не бывает: незаполненное поле дохода само по себе сигнал.
        """
        if value is None or value == "":
            return self.missing_woe
        for b in self.bins:
            if b.contains(value):
                return b.woe
        return self.missing_woe

    def usable(self) -> bool:
        return self.iv >= MIN_IV and len(self.bins) >= 2

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "iv": round(self.iv, 5),
                "usable": self.usable(), "missing_woe": round(self.missing_woe, 4),
                "bins": [b.to_dict() for b in self.bins], "note": self.note}


def _woe(n_bad: int, n_good: int, tot_bad: int, tot_good: int) -> float:
    """WOE со сглаживанием Лапласа — иначе пустой класс даёт бесконечность."""
    pb = (n_bad + LAPLACE) / (tot_bad + 2 * LAPLACE)
    pg = (n_good + LAPLACE) / (tot_good + 2 * LAPLACE)
    return math.log(pg / pb) if pb > 0 and pg > 0 else 0.0


def bin_feature(values: Sequence[Any], bad: Sequence[bool], name: str,
                *, n_bins: int = DEFAULT_BINS, min_bin: int = MIN_BIN
                ) -> FeatureBinning:
    """Разбить признак на бины и посчитать WOE/IV.

    Числовой признак режется по квантилям, категориальный — по значениям с
    объединением редких в «прочие». Соседние бины с числом наблюдений ниже
    порога сливаются: бин из трёх наблюдений даёт WOE, который выглядит как
    сильнейший предиктор и является шумом.
    """
    pairs = [(v, b) for v, b in zip(values, bad) if v is not None and v != ""]
    missing = [b for v, b in zip(values, bad) if v is None or v == ""]
    tot_bad = sum(1 for _v, b in pairs if b)
    tot_good = len(pairs) - tot_bad
    fb = FeatureBinning(name=name)
    if len(pairs) < min_bin * 2 or tot_bad == 0 or tot_good == 0:
        fb.note = "наблюдений или дефолтов не хватает — признак не биннится"
        return fb

    numeric = all(isinstance(v, (int, float)) or _is_num(v) for v, _b in pairs)
    fb.kind = "numeric" if numeric else "categorical"

    groups: List[Tuple[str, Optional[float], Optional[float], List[bool]]] = []
    if numeric:
        vals = sorted(float(v) for v, _b in pairs)
        cuts = _quantile_cuts(vals, n_bins)
        for i in range(len(cuts) - 1):
            lo, hi = cuts[i], cuts[i + 1]
            sel = [b for v, b in pairs if lo <= float(v) < hi]
            groups.append(("[%.4g; %.4g)" % (lo, hi), lo, hi, sel))
    else:
        counts: Dict[str, List[bool]] = {}
        for v, b in pairs:
            counts.setdefault(str(v), []).append(b)
        rare: List[bool] = []
        for k in sorted(counts):
            if len(counts[k]) < min_bin:
                rare.extend(counts[k])
            else:
                groups.append((k, None, None, counts[k]))
        if rare:
            groups.append(("прочие", None, None, rare))

    merged = _merge_small(groups, min_bin)
    for label, lo, hi, sel in merged:
        nb = sum(1 for x in sel if x)
        ng = len(sel) - nb
        w = _woe(nb, ng, tot_bad, tot_good)
        pb = (nb + LAPLACE) / (tot_bad + 2 * LAPLACE)
        pg = (ng + LAPLACE) / (tot_good + 2 * LAPLACE)
        fb.bins.append(Bin(label, lo, hi, len(sel), nb, w, (pg - pb) * w))

    fb.iv = sum(b.iv_part for b in fb.bins)
    if missing:
        nb = sum(1 for x in missing if x)
        fb.missing_woe = _woe(nb, len(missing) - nb, tot_bad, tot_good)
        fb.note = "пропуски получили собственный вес (%d наблюдений)" % len(missing)
    return fb


def _is_num(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def _quantile_cuts(sorted_vals: Sequence[float], n_bins: int) -> List[float]:
    n = len(sorted_vals)
    cuts = [sorted_vals[0]]
    for i in range(1, n_bins):
        cuts.append(sorted_vals[min(n - 1, i * n // n_bins)])
    cuts.append(sorted_vals[-1] + 1e-9)
    return sorted(set(cuts))


def _merge_small(groups, min_bin: int):
    """Слить соседние бины, пока в каждом не наберётся минимум наблюдений."""
    out = list(groups)
    changed = True
    while changed and len(out) > 2:
        changed = False
        for i, (label, lo, hi, sel) in enumerate(out):
            if len(sel) >= min_bin:
                continue
            j = i + 1 if i + 1 < len(out) else i - 1
            l2, lo2, hi2, sel2 = out[j]
            merged = (("%s∪%s" % (label, l2)),
                      (min(x for x in (lo, lo2) if x is not None)
                       if lo is not None and lo2 is not None else None),
                      (max(x for x in (hi, hi2) if x is not None)
                       if hi is not None and hi2 is not None else None),
                      sel + sel2)
            out = [g for k, g in enumerate(out) if k not in (i, j)]
            out.insert(min(i, j), merged)
            changed = True
            break
    return out


# ==========================================================================
# Модель
# ==========================================================================
@dataclass
class Scorecard:
    """Обученная карта: биннинги, веса, калибровка."""

    binnings: Dict[str, FeatureBinning] = field(default_factory=dict)
    weights: Dict[str, float] = field(default_factory=dict)
    intercept: float = 0.0
    platt_a: float = 1.0
    platt_b: float = 0.0
    features: List[str] = field(default_factory=list)
    n_train: int = 0
    trained: bool = False
    note: str = ""

    def raw_score(self, row: Dict[str, Any]) -> float:
        z = self.intercept
        for f in self.features:
            fb = self.binnings.get(f)
            if fb is None:
                continue
            z += self.weights.get(f, 0.0) * fb.transform(row.get(f))
        return z

    def pd(self, row: Dict[str, Any]) -> float:
        """Калиброванная вероятность дефолта."""
        z = self.platt_a * self.raw_score(row) + self.platt_b
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))

    def explain(self, row: Dict[str, Any], top: int = 3
                ) -> List[Dict[str, Any]]:
        """Вклады признаков — то, что показывается комитету и заёмщику."""
        parts = []
        for f in self.features:
            fb = self.binnings.get(f)
            if fb is None:
                continue
            w = self.weights.get(f, 0.0)
            woe = fb.transform(row.get(f))
            parts.append({"feature": f, "value": row.get(f),
                          "contribution": round(w * woe, 5),
                          "direction": ("повышает риск" if w * woe < 0
                                        else "снижает риск")})
        parts.sort(key=lambda p: -abs(p["contribution"]))
        return parts[:top]

    def to_dict(self) -> Dict[str, Any]:
        return {"trained": self.trained, "n_train": self.n_train,
                "features": list(self.features),
                "weights": {k: round(v, 5) for k, v in sorted(self.weights.items())},
                "intercept": round(self.intercept, 5),
                "platt": [round(self.platt_a, 5), round(self.platt_b, 5)],
                "iv": {k: round(v.iv, 5) for k, v in sorted(self.binnings.items())},
                "note": self.note}


def _logistic_fit(X: Sequence[Sequence[float]], y: Sequence[int],
                  *, lr: float = 0.3, iters: int = 500, l2: float = 0.05
                  ) -> Tuple[List[float], float]:
    """Логистическая регрессия градиентным спуском.

    При наличии numpy идёт векторный путь — тот же приём, что в
    ``engine/vector.py``: на портфеле в пятьдесят тысяч договоров чистый Python
    считает минутами, векторный путь — секундами. Результаты совпадают с
    точностью арифметики (проверяется тестом паритета), поэтому выбор пути
    ни на что, кроме времени, не влияет.
    """
    try:
        import numpy as _np
    except Exception:                                # pragma: no cover
        _np = None
    if _np is not None and X:
        Xa = _np.asarray(X, dtype=float)
        ya = _np.asarray(y, dtype=float)
        n = max(1, len(ya))
        w = _np.zeros(Xa.shape[1], dtype=float)
        b = 0.0
        for _ in range(iters):
            z = _np.clip(Xa @ w + b, -30.0, 30.0)
            p = 1.0 / (1.0 + _np.exp(-z))
            e = p - ya
            w -= lr * ((Xa.T @ e) / n + l2 * w)
            b -= lr * float(e.sum()) / n
        return [float(x) for x in w], float(b)

    k = len(X[0]) if X else 0
    w = [0.0] * k
    b = 0.0
    n = max(1, len(y))
    for _ in range(iters):
        gw = [0.0] * k
        gb = 0.0
        for xi, yi in zip(X, y):
            z = b + sum(w[j] * xi[j] for j in range(k))
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
            e = p - yi
            for j in range(k):
                gw[j] += e * xi[j]
            gb += e
        for j in range(k):
            w[j] -= lr * (gw[j] / n + l2 * w[j])
        b -= lr * gb / n
    return w, b


def permuted_iv(values: Sequence[Any], bad: Sequence[bool], name: str,
                *, n_perm: int = IV_PERMUTATIONS, seed: int = 20260816,
                min_bin: int = MIN_BIN,
                binning: Optional[FeatureBinning] = None) -> float:
    """Какую IV даёт ТОТ ЖЕ биннинг на случайно перемешанных метках.

    Это планка шума: связи между признаком и перемешанным исходом нет по
    построению, и всё, что биннинг из неё извлекает, — артефакт подгонки.
    Признак обязан её превзойти с запасом, иначе он не признак.

    Границы бинов от меток НЕ зависят и считаются один раз: перестановке
    подвергается только распределение исходов по уже готовым бинам. Это и
    быстрее в разы, и методологически точнее — планка меряет шум при тех же
    границах, а не при заново подогнанных под каждую перестановку.
    """
    import random as _r
    fb = binning or bin_feature(values, bad, name, min_bin=min_bin)
    if not fb.bins:
        return 0.0
    # раскладываем наблюдения по бинам один раз
    slots: List[List[int]] = [[] for _ in fb.bins]
    labels: List[bool] = []
    for v, b in zip(values, bad):
        if v is None or v == "":
            continue
        idx = next((i for i, bn in enumerate(fb.bins) if bn.contains(v)), None)
        if idx is None:
            continue
        slots[idx].append(len(labels))
        labels.append(bool(b))

    rnd = _r.Random(seed)
    best = 0.0
    for _ in range(max(1, n_perm)):
        rnd.shuffle(labels)
        tot_bad = sum(1 for x in labels if x)
        tot_good = len(labels) - tot_bad
        if tot_bad == 0 or tot_good == 0:
            continue
        iv = 0.0
        for members in slots:
            nb = sum(1 for i in members if labels[i])
            ng = len(members) - nb
            w = _woe(nb, ng, tot_bad, tot_good)
            pb = (nb + LAPLACE) / (tot_bad + 2 * LAPLACE)
            pg = (ng + LAPLACE) / (tot_good + 2 * LAPLACE)
            iv += (pg - pb) * w
        best = max(best, iv)
    return best


def train(rows: Sequence[Dict[str, Any]], target: str, features: Sequence[str],
          *, min_iv: float = MIN_IV, min_bin: int = MIN_BIN,
          check_permutation: bool = True) -> Scorecard:
    """Обучить карту. Признаки со слабой IV отбрасываются с объяснением."""
    card = Scorecard()
    y = [1 if r.get(target) else 0 for r in rows]
    if len(rows) < min_bin * 4 or sum(y) < 10 or sum(y) == len(y):
        card.note = ("наблюдений %d, дефолтов %d — карта не обучается"
                     % (len(rows), sum(y)))
        return card

    used: List[str] = []
    for f in features:
        fb = bin_feature([r.get(f) for r in rows], [bool(v) for v in y], f,
                         min_bin=min_bin)
        card.binnings[f] = fb
        if not (fb.usable() and fb.iv >= min_iv):
            continue
        if check_permutation:
            noise = permuted_iv([r.get(f) for r in rows],
                                [bool(v) for v in y], f, min_bin=min_bin,
                                binning=fb)
            if fb.iv < noise * IV_MARGIN:
                fb.note = ((fb.note + "; ") if fb.note else "") + (
                    "IV %.4f не превосходит шумовую планку %.4f — признак "
                    "отброшен" % (fb.iv, noise))
                continue
        used.append(f)
    if not used:
        card.note = ("ни один признак не набрал IV ≥ %.3f сверх шумовой планки "
                     "— предсказывать нечем" % min_iv)
        return card

    X = [[card.binnings[f].transform(r.get(f)) for f in used] for r in rows]
    w, b = _logistic_fit(X, y)
    card.features = used
    card.weights = {f: w[i] for i, f in enumerate(used)}
    card.intercept = b
    card.n_train = len(rows)
    card.trained = True
    card.note = "обучено на %d наблюдениях, признаков %d" % (len(rows), len(used))
    return card


def calibrate_platt(card: Scorecard, rows: Sequence[Dict[str, Any]],
                    target: str) -> Tuple[float, float]:
    """Калибровка Платта на ОТЛОЖЕННОЙ части.

    Калибровать на обучающей выборке бессмысленно: там модель уже подогнана, и
    поправка получится нулевой при любом реальном смещении.
    """
    if not rows:
        return card.platt_a, card.platt_b
    z = [[card.raw_score(r)] for r in rows]
    y = [1 if r.get(target) else 0 for r in rows]
    if sum(y) == 0 or sum(y) == len(y):
        return card.platt_a, card.platt_b
    w, b = _logistic_fit(z, y, lr=0.5, iters=300, l2=0.0)
    return w[0], b


# ==========================================================================
# Качество
# ==========================================================================
def gini(card: Scorecard, rows: Sequence[Dict[str, Any]], target: str
         ) -> Optional[float]:
    """Gini = 2·AUC − 1. ``None`` — один класс, метрика не определена."""
    scored = [(card.pd(r), 1 if r.get(target) else 0) for r in rows]
    n_pos = sum(y for _s, y in scored)
    n_neg = len(scored) - n_pos
    if not n_pos or not n_neg:
        return None
    # AUC через средний ранг положительных (формула Манна–Уитни): O(n log n)
    # вместо попарного перебора. На портфеле в сотни тысяч договоров разница
    # между секундой и часом.
    order = sorted(range(len(scored)), key=lambda i: scored[i][0])
    ranks = [0.0] * len(scored)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scored[order[j + 1]][0] == scored[order[i]][0]:
            j += 1
        avg = (i + j) / 2.0 + 1.0            # средний ранг для связок
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    sum_pos = sum(ranks[i] for i in range(len(scored)) if scored[i][1] == 1)
    auc = (sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return 2.0 * auc - 1.0


def ece(card: Scorecard, rows: Sequence[Dict[str, Any]], target: str,
        n_bins: int = 10) -> Optional[float]:
    """Ошибка калибровки: средний разрыв между обещанной и фактической долей."""
    if not rows:
        return None
    scored = sorted(((card.pd(r), 1 if r.get(target) else 0) for r in rows),
                    key=lambda x: x[0])
    n = len(scored)
    total = 0.0
    for i in range(n_bins):
        chunk = scored[i * n // n_bins:(i + 1) * n // n_bins]
        if not chunk:
            continue
        mean_p = statistics.fmean(p for p, _y in chunk)
        actual = statistics.fmean(y for _p, y in chunk)
        total += len(chunk) / n * abs(mean_p - actual)
    return total


@dataclass(frozen=True)
class RejectInference:
    """Насколько результат зависит от досочинённых исходов отказанных."""

    n_approved: int
    n_rejected: int
    gini_approved_only: Optional[float]
    gini_with_inferred: Optional[float]
    sensitivity: Optional[float]
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"n_approved": self.n_approved, "n_rejected": self.n_rejected,
                "gini_approved_only": self.gini_approved_only,
                "gini_with_inferred": self.gini_with_inferred,
                "sensitivity": (None if self.sensitivity is None
                                else round(self.sensitivity, 4)),
                "note": self.note}


def with_reject_inference(approved: Sequence[Dict[str, Any]],
                          rejected: Sequence[Dict[str, Any]], target: str,
                          features: Sequence[str],
                          *, bad_multiplier: float = 2.0
                          ) -> Tuple[Scorecard, RejectInference]:
    """Обучить карту с учётом отказанных и измерить чувствительность к допущению.

    Отказанным приписывается исход по модели, обученной на одобренных, с
    множителем риска ``bad_multiplier`` (их отказали не случайно). Это ДОПУЩЕНИЕ,
    и главное здесь — не сама карта, а ``sensitivity``: насколько результат
    меняется от того, что мы досочинили. Большая чувствительность означает, что
    карта держится на допущении, а не на данных, и это обязано быть видно.
    """
    base = train(approved, target, features)
    if not base.trained or not rejected:
        return base, RejectInference(len(approved), len(rejected),
                                     gini(base, approved, target), None, None,
                                     "отказанных нет или база не обучилась")

    augmented = list(approved)
    for r in rejected:
        p = min(0.99, base.pd(r) * bad_multiplier)
        row = dict(r)
        row[target] = p >= 0.5
        row["inferred"] = True
        augmented.append(row)

    full = train(augmented, target, features)
    g_a = gini(base, approved, target)
    g_f = gini(full, approved, target) if full.trained else None
    sens = (abs(g_f - g_a) if (g_a is not None and g_f is not None) else None)
    note = "чувствительность к допущению о отказанных"
    if sens is not None and g_a and sens > 0.1 * abs(g_a):
        note += ": ВЫСОКАЯ — карта держится на досочинённых исходах"
    return (full if full.trained else base), RejectInference(
        len(approved), len(rejected), g_a, g_f, sens, note)


def conformal_interval(card: Scorecard, calib_rows: Sequence[Dict[str, Any]],
                       target: str, row: Dict[str, Any],
                       alpha: float = 0.1) -> Tuple[float, float, float]:
    """PD с конформным интервалом покрытия ``1 − alpha``.

    Ширина берётся из фактических остатков на калибровочной выборке, а не из
    предположения о нормальности: распределение ошибок PD скошено, и
    симметричный интервал по σ систематически не накрывает хвост.
    """
    p = card.pd(row)
    if not calib_rows:
        return p, p, p
    resid = sorted(abs((1 if r.get(target) else 0) - card.pd(r))
                   for r in calib_rows)
    k = min(len(resid) - 1, max(0, int(math.ceil((1 - alpha) * (len(resid) + 1))) - 1))
    q = resid[k]
    return p, max(0.0, p - q), min(1.0, p + q)


__all__ = ["Bin", "FeatureBinning", "bin_feature", "Scorecard", "train",
           "calibrate_platt", "gini", "ece", "RejectInference",
           "with_reject_inference", "conformal_interval", "MIN_BIN", "MIN_IV"]
