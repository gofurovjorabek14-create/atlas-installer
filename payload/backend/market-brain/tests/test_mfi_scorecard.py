# -*- coding: utf-8 -*-
"""Скоринговая карта: биннинг, обучение, калибровка, reject inference."""
import random

import pytest

from iki.mfi.scorecard import (MIN_IV, bin_feature, calibrate_platt,
                               conformal_interval, ece, gini, train,
                               with_reject_inference)


def _rows(n=1200, seed=7):
    """Синтетика с ЗАШИТОЙ зависимостью: риск растёт с ПДН и падает с доходом."""
    r = random.Random(seed)
    out = []
    for i in range(n):
        dsti = r.uniform(0.1, 0.9)
        income = r.uniform(1_000_000, 10_000_000)
        region = r.choice(["Ташкент", "Фергана", "Бухара", "Хорезм"])
        p = 0.05 + 0.5 * dsti - 0.25 * (income / 10_000_000)
        out.append({"dsti": dsti, "income": income, "region": region,
                    "bad": r.random() < max(0.01, min(0.95, p))})
    return out


# --- биннинг --------------------------------------------------------------
def test_binning_finds_monotone_signal():
    rows = _rows()
    fb = bin_feature([r["dsti"] for r in rows], [r["bad"] for r in rows], "dsti")
    assert fb.usable() and fb.iv > MIN_IV
    rates = [b.bad_rate for b in fb.bins]
    assert rates[-1] > rates[0]


def test_noise_feature_has_low_iv():
    rows = _rows()
    r = random.Random(1)
    fb = bin_feature([r.random() for _ in rows], [x["bad"] for x in rows],
                     "шум")
    assert fb.iv < 0.1


def test_small_bins_are_merged():
    vals = [1.0] * 200 + [2.0] * 3
    bad = [i % 4 == 0 for i in range(203)]
    fb = bin_feature(vals, bad, "почти константа")
    assert all(b.n >= 30 or len(fb.bins) <= 2 for b in fb.bins)


def test_missing_gets_own_weight_not_zero():
    rows = _rows(600)
    vals = [None if i % 5 == 0 else r["dsti"] for i, r in enumerate(rows)]
    fb = bin_feature(vals, [r["bad"] for r in rows], "dsti")
    assert "пропуски получили собственный вес" in fb.note
    assert fb.transform(None) == fb.missing_woe


def test_categorical_binning():
    rows = _rows()
    fb = bin_feature([r["region"] for r in rows], [r["bad"] for r in rows],
                     "region")
    assert fb.kind == "categorical"


def test_thin_data_refuses_binning():
    fb = bin_feature([1, 2, 3], [True, False, True], "мало")
    assert fb.usable() is False and "не хватает" in fb.note


# --- обучение -------------------------------------------------------------
def test_card_trains_and_ranks():
    rows = _rows()
    card = train(rows, "bad", ["dsti", "income", "region"])
    assert card.trained
    g = gini(card, rows, "bad")
    assert g is not None and g > 0.3


def test_weak_features_are_dropped():
    rows = _rows()
    r = random.Random(3)
    for x in rows:
        x["шум"] = r.random()
    card = train(rows, "bad", ["dsti", "шум"])
    assert "dsti" in card.features
    assert "шум" not in card.features or card.binnings["шум"].iv < MIN_IV


def test_no_usable_features_refuses():
    r = random.Random(5)
    rows = [{"шум": r.random(), "bad": r.random() < 0.3} for _ in range(500)]
    card = train(rows, "bad", ["шум"])
    assert card.trained is False and "предсказывать нечем" in card.note


def test_thin_data_refuses_training():
    card = train(_rows(40), "bad", ["dsti"])
    assert card.trained is False


def test_explanation_lists_contributions():
    rows = _rows()
    card = train(rows, "bad", ["dsti", "income"])
    ex = card.explain({"dsti": 0.85, "income": 1_200_000})
    assert ex and "contribution" in ex[0]
    assert ex[0]["direction"] in ("повышает риск", "снижает риск")


def test_high_dsti_scores_riskier():
    rows = _rows()
    card = train(rows, "bad", ["dsti", "income"])
    risky = card.pd({"dsti": 0.85, "income": 1_200_000})
    safe = card.pd({"dsti": 0.15, "income": 9_000_000})
    assert risky > safe


# --- калибровка -----------------------------------------------------------
def test_platt_calibration_improves_ece():
    rows = _rows(1500)
    cut = int(len(rows) * 0.7)
    train_rows, hold = rows[:cut], rows[cut:]
    card = train(train_rows, "bad", ["dsti", "income"])
    before = ece(card, hold, "bad")
    card.platt_a, card.platt_b = calibrate_platt(card, hold, "bad")
    after = ece(card, hold, "bad")
    assert after <= before + 1e-6


def test_ece_is_none_on_empty():
    card = train(_rows(), "bad", ["dsti"])
    assert ece(card, [], "bad") is None


def test_gini_none_on_single_class():
    rows = _rows()
    card = train(rows, "bad", ["dsti"])
    one_class = [r for r in rows if r["bad"]][:50]
    assert gini(card, one_class, "bad") is None


# --- reject inference -----------------------------------------------------
def test_reject_inference_reports_sensitivity():
    rows = _rows(1200)
    approved = [r for r in rows if r["dsti"] < 0.7]
    rejected = [dict(r) for r in rows if r["dsti"] >= 0.7]
    card, ri = with_reject_inference(approved, rejected, "bad",
                                     ["dsti", "income"])
    assert ri.n_rejected > 0
    assert ri.sensitivity is None or ri.sensitivity >= 0.0


def test_no_rejected_is_honest():
    approved = _rows(600)
    card, ri = with_reject_inference(approved, [], "bad", ["dsti"])
    assert ri.n_rejected == 0 and "отказанных нет" in ri.note


# --- конформный интервал --------------------------------------------------
def test_conformal_interval_brackets_point():
    rows = _rows(1200)
    cut = int(len(rows) * 0.7)
    card = train(rows[:cut], "bad", ["dsti", "income"])
    p, lo, hi = conformal_interval(card, rows[cut:], "bad",
                                   {"dsti": 0.5, "income": 5_000_000})
    assert lo <= p <= hi
    assert 0.0 <= lo and hi <= 1.0


def test_conformal_without_calibration_is_degenerate():
    card = train(_rows(), "bad", ["dsti"])
    p, lo, hi = conformal_interval(card, [], "bad", {"dsti": 0.5})
    assert p == lo == hi


def test_wider_alpha_gives_narrower_interval():
    rows = _rows(1200)
    cut = int(len(rows) * 0.7)
    card = train(rows[:cut], "bad", ["dsti", "income"])
    row = {"dsti": 0.5, "income": 5_000_000}
    _p, lo90, hi90 = conformal_interval(card, rows[cut:], "bad", row, alpha=0.1)
    _p, lo50, hi50 = conformal_interval(card, rows[cut:], "bad", row, alpha=0.5)
    assert (hi50 - lo50) <= (hi90 - lo90)


def test_vector_and_scalar_paths_agree(monkeypatch):
    """Паритет путей: numpy-версия и чистый Python дают одну карту."""
    import iki.mfi.scorecard as sc
    rows = _rows(600)
    fast = sc.train(rows, "bad", ["dsti", "income"], check_permutation=False)

    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) \
        else __builtins__.__import__

    def no_numpy(name, *a, **kw):
        if name == "numpy":
            raise ImportError("numpy отключён для проверки паритета")
        return real_import(name, *a, **kw)

    monkeypatch.setattr("builtins.__import__", no_numpy)
    slow = sc.train(rows, "bad", ["dsti", "income"], check_permutation=False)
    for f in fast.features:
        assert fast.weights[f] == pytest.approx(slow.weights[f], abs=1e-6)
    assert fast.intercept == pytest.approx(slow.intercept, abs=1e-6)
