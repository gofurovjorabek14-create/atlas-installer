# -*- coding: utf-8 -*-
"""Челленджер: обучается, объясняет и по умолчанию НЕ допускается в решение."""
import math
import random
import statistics

import pytest

from iki.mfi.challenger import (MIN_GINI_GAIN, Challenger, compare,
                                evaluate_challenger, train_challenger)
from iki.mfi.scorecard import train


def _linear(n=1500, seed=3):
    """Линейная зависимость: база на WOE её ловит, бустингу нечего добавить."""
    r = random.Random(seed)
    out = []
    for _ in range(n):
        dsti = r.uniform(0.1, 0.9)
        income = r.uniform(1e6, 9e6)
        z = -2.0 + 3.0 * dsti - 0.2 * (income / 1e6)
        out.append({"dsti": dsti, "income": income,
                    "bad": r.random() < 1 / (1 + math.exp(-z))})
    return out


def _nonlinear(n=1500, seed=4):
    """Взаимодействие признаков: аддитивная карта его поймать не может."""
    r = random.Random(seed)
    out = []
    for _ in range(n):
        dsti = r.uniform(0.1, 0.9)
        income = r.uniform(1e6, 9e6)
        # риск высок только при СОЧЕТАНИИ высокого ПДН и низкого дохода
        both = (dsti > 0.55) and (income < 4e6)
        z = -2.5 + (3.0 if both else 0.0)
        out.append({"dsti": dsti, "income": income,
                    "bad": r.random() < 1 / (1 + math.exp(-z))})
    return out


def _matrix(rows, card, feats):
    return [[card.binnings[f].transform(r.get(f)) for f in feats] for r in rows]


# --- обучение --------------------------------------------------------------
def test_challenger_trains():
    rows = _nonlinear()
    X = [[r["dsti"], r["income"] / 1e6] for r in rows]
    y = [1 if r["bad"] else 0 for r in rows]
    ch = train_challenger(X, y, ["dsti", "income"])
    assert ch.trained and ch.stumps


def test_thin_data_refuses():
    ch = train_challenger([[0.1]] * 50, [0] * 50, ["x"])
    assert ch.trained is False and "не хватает" in ch.note


def test_challenger_explains_each_decision():
    """Решение без причины заёмщику не предъявляется — вклад доступен."""
    rows = _nonlinear()
    X = [[r["dsti"], r["income"] / 1e6] for r in rows]
    y = [1 if r["bad"] else 0 for r in rows]
    ch = train_challenger(X, y, ["dsti", "income"])
    ex = ch.explain([0.8, 2.0])
    assert ex and "contribution" in ex[0]
    assert ex[0]["direction"] in ("повышает риск", "снижает риск")


def test_stumps_are_single_feature():
    rows = _nonlinear()
    X = [[r["dsti"], r["income"] / 1e6] for r in rows]
    y = [1 if r["bad"] else 0 for r in rows]
    ch = train_challenger(X, y, ["dsti", "income"])
    assert all(0 <= s.feature < 2 for s in ch.stumps)


# --- гейт допуска ----------------------------------------------------------
def _scores(n=600, base_gini=0.3, ch_gini=0.3, seed=1):
    """Синтетические баллы с заданной различающей способностью."""
    r = random.Random(seed)
    y, bs, cs = [], [], []
    for _ in range(n):
        label = 1 if r.random() < 0.3 else 0
        y.append(label)
        bs.append(r.gauss(base_gini * label, 1.0))
        cs.append(r.gauss(ch_gini * label, 1.0))
    return bs, cs, y


def test_no_gain_is_not_promoted():
    """Одинаковые баллы → прироста ровно ноль → в решение не пускаем."""
    bs, _cs, y = _scores(base_gini=0.5)
    probs = [1 / (1 + math.exp(-s)) for s in bs]
    v = evaluate_challenger(bs, probs, list(bs), probs, y)
    assert v.promoted is False
    assert v.gain == pytest.approx(0.0, abs=1e-9)
    assert any("прирост Gini" in rr for rr in v.reasons)


def test_small_holdout_blocks_promotion():
    bs, cs, y = _scores(n=50, base_gini=0.2, ch_gini=2.0)
    probs = [1 / (1 + math.exp(-s)) for s in bs]
    v = evaluate_challenger(bs, probs, cs, probs, y)
    assert v.promoted is False
    assert any("слишком мала" in rr for rr in v.reasons)


def test_unstable_gain_blocks_promotion():
    """Выигрыш в одном под-периоде и проигрыш в другом — это режим, не модель."""
    r = random.Random(9)
    y, bs, cs = [], [], []
    for i in range(600):
        label = 1 if r.random() < 0.3 else 0
        y.append(label)
        bs.append(r.gauss(0.5 * label, 1.0))
        # челленджер силён в первой трети и слаб в остальных
        strength = 3.0 if i < 200 else -0.5
        cs.append(r.gauss(strength * label, 1.0))
    probs = [1 / (1 + math.exp(-s)) for s in bs]
    v = evaluate_challenger(bs, probs, cs, probs, y)
    assert v.promoted is False
    assert v.stable is False


def test_worse_calibration_blocks_promotion():
    r = random.Random(11)
    y, bs, cs = [], [], []
    for _ in range(600):
        label = 1 if r.random() < 0.3 else 0
        y.append(label)
        bs.append(r.gauss(2.0 * label, 1.0))
        cs.append(r.gauss(2.6 * label, 1.0))
    base_probs = [1 / (1 + math.exp(-s)) for s in bs]
    # челленджер ранжирует лучше, но систематически завышает вероятность
    ch_probs = [min(0.999, 1 / (1 + math.exp(-s)) * 2.5) for s in cs]
    v = evaluate_challenger(bs, base_probs, cs, ch_probs, y)
    assert v.promoted is False
    assert any("алибровка хуже" in rr for rr in v.reasons)


def test_single_class_holdout_refuses_comparison():
    v = evaluate_challenger([1.0] * 10, [0.5] * 10, [1.0] * 10, [0.5] * 10,
                            [1] * 10)
    assert v.promoted is False and "один класс" in v.reasons[0]


def _calibrated(scores, y, n_bins=10):
    """Вероятности, откалиброванные по фактической доле в группах балла.

    Одного сдвига мало: у модели с более разбросанными баллами сигмоида даёт
    более крайние вероятности, и ошибка калибровки растёт вместе с качеством
    ранжирования. Гейт это справедливо блокирует (проверяется отдельным
    тестом), поэтому здесь калибровка делается по-настоящему — иначе нельзя
    проверить сам факт допуска достойного челленджера.
    """
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    probs = [0.0] * len(scores)
    for b in range(n_bins):
        idx = order[b * len(order) // n_bins:(b + 1) * len(order) // n_bins]
        if not idx:
            continue
        rate = sum(y[i] for i in idx) / len(idx)
        for i in idx:
            probs[i] = rate
    return probs


def test_genuine_winner_is_promoted():
    """Устойчивый выигрыш без потери калибровки — челленджер допускается."""
    r = random.Random(21)
    y, bs, cs = [], [], []
    for _ in range(900):
        label = 1 if r.random() < 0.3 else 0
        y.append(label)
        bs.append(r.gauss(0.6 * label, 1.0))
        cs.append(r.gauss(2.2 * label, 1.0))
    bp = _calibrated(bs, y)
    cp = _calibrated(cs, y)
    v = evaluate_challenger(bs, bp, cs, cp, y)
    assert v.gain > MIN_GINI_GAIN
    assert v.promoted is True, v.reasons
    assert "допускается" in v.reasons[-1]


# --- сравнение с реальной картой -------------------------------------------
def test_compare_on_linear_data_keeps_base():
    """На линейных данных бустингу нечего добавить — база остаётся."""
    rows = _linear()
    cut = int(len(rows) * 0.7)
    card = train(rows[:cut], "bad", ["dsti", "income"],
                 check_permutation=False)
    assert card.trained
    _ch, v = compare(card, rows[:cut], rows[cut:], "bad")
    assert v.promoted is False


def test_compare_returns_verdict_on_nonlinear():
    rows = _nonlinear(2000)
    cut = int(len(rows) * 0.7)
    card = train(rows[:cut], "bad", ["dsti", "income"],
                 check_permutation=False)
    if not card.trained:
        pytest.skip("база не обучилась на этой синтетике")
    ch, v = compare(card, rows[:cut], rows[cut:], "bad")
    assert ch.trained
    assert isinstance(v.promoted, bool)
    assert v.gini_base is not None and v.gini_challenger is not None


def test_compare_without_trained_base():
    class _Empty:
        features = ()
    _ch, v = compare(_Empty(), [], [], "bad")
    assert v.promoted is False and "не обучена" in v.reasons[0]


def test_verdict_serializes():
    bs, cs, y = _scores()
    probs = [1 / (1 + math.exp(-s)) for s in bs]
    d = evaluate_challenger(bs, probs, cs, probs, y).to_dict()
    assert "promoted" in d and "reasons" in d and "fold_gains" in d
