# -*- coding: utf-8 -*-
"""Проверка слоя прогноза: фильтры, правильные оценки, слепая проверка. numpy; scipy — судья."""

import math

import numpy as np
import pytest

from iki.math_core.forecast_lab import (
    KalmanFilter, blind_validation, brier, calibration_curve, crps_ensemble,
    interval_coverage, ks_uniform, particle_filter, pit_values, rolling_backtest,
    skill_score, unscented_filter,
)


# ── Калман: согласованность и отслеживание ──────────────────────────────────────

def _cv_model(dt=1.0, q=1e-3, r=0.05):
    F = np.array([[1, dt], [0, 1.0]])          # положение-скорость
    H = np.array([[1.0, 0.0]])
    Q = q * np.array([[dt**3/3, dt**2/2], [dt**2/2, dt]])
    return KalmanFilter(F, H, Q, r)


def test_kalman_tracks_and_loglik_consistent():
    rng = np.random.default_rng(0)
    kf = _cv_model()
    T = 200
    x = np.array([0.0, 0.5])
    truth, meas = [], []
    for _ in range(T):
        x = kf.F @ x + rng.multivariate_normal([0, 0], kf.Q)
        truth.append(x[0])
        meas.append(x[0] + math.sqrt(kf.R[0, 0]) * rng.standard_normal())
    fr = kf.filter(np.array(meas), [0.0, 0.0], np.eye(2))
    rmse = math.sqrt(np.mean((fr.mean[:, 0] - np.array(truth)) ** 2))
    assert rmse < 0.18 < math.sqrt(kf.R[0, 0]) + 0.1               # фильтр точнее сырого замера

    # loglik должен равняться сумме логплотностей одношаговых предиктивов (внутренняя сверка)
    ll = 0.0
    for t in range(T):
        S = kf.H @ fr.pred_cov[t] @ kf.H.T + kf.R
        innov = meas[t] - (kf.H @ fr.pred_mean[t])
        ll += -0.5 * (innov @ np.linalg.inv(S) @ innov + math.log(np.linalg.det(S)) + math.log(2 * math.pi))
    assert abs(ll - fr.loglik) < 1e-8

    sm = kf.smooth(fr)                                              # сглаживание не увеличивает дисперсию
    assert sm.cov[:, 0, 0].mean() <= fr.cov[:, 0, 0].mean() + 1e-9


def test_ukf_matches_kalman_on_linear():
    kf = _cv_model()
    rng = np.random.default_rng(1)
    meas = np.cumsum(rng.standard_normal(60)) * 0.1
    fr = kf.filter(meas, [0.0, 0.0], np.eye(2))
    uf = unscented_filter(lambda z: kf.F @ z, lambda z: kf.H @ z, meas, [0.0, 0.0], np.eye(2),
                          kf.Q, kf.R)
    assert np.max(np.abs(fr.mean - uf.mean)) < 1e-5                 # на линейной модели UKF = KF


def test_particle_filter_approaches_kalman():
    kf = _cv_model(r=0.1)
    rng = np.random.default_rng(2)
    meas = np.sin(np.linspace(0, 6, 50)) + 0.1 * rng.standard_normal(50)
    fr = kf.filter(meas, [0.0, 0.0], np.eye(2))
    L = np.linalg.cholesky(kf.Q + 1e-9 * np.eye(2))
    N = 4000
    p0 = rng.standard_normal((N, 2))

    def move(X, g):
        return X @ kf.F.T + g.standard_normal((len(X), 2)) @ L.T

    def loglik(X, z):
        return -0.5 * (z - X[:, 0]) ** 2 / kf.R[0, 0]

    pf = particle_filter(move, loglik, meas, p0, seed=3)
    assert np.mean(np.abs(pf.mean[:, 0] - fr.mean[:, 0])) < 0.1     # PF ≈ KF в среднем
    assert pf.ess.min() > 0


# ── правильные оценки ───────────────────────────────────────────────────────────

def test_crps_matches_analytic_normal():
    sp = pytest.importorskip("scipy.stats")
    rng = np.random.default_rng(4)
    mu, sigma, y = 1.0, 2.0, 2.5
    samp = mu + sigma * rng.standard_normal(60000)
    w = (y - mu) / sigma
    analytic = sigma * (w * (2 * sp.norm.cdf(w) - 1) + 2 * sp.norm.pdf(w) - 1 / math.sqrt(math.pi))
    assert abs(crps_ensemble(samp, y) - analytic) < 0.02
    assert abs(crps_ensemble(np.array([3.0]), 2.5) - 0.5) < 1e-9    # детерминированный → |x−y|


def test_brier_murphy_decomposition():
    rng = np.random.default_rng(5)
    levels = np.linspace(0.05, 0.95, 10)                   # дискретные p → каждое в своей корзине,
    p = rng.choice(levels, 4000)                           # внутрикорзинная дисперсия 0 → тождество точно
    y = (rng.random(4000) < p).astype(float)
    b = brier(p, y, bins=10)
    assert abs(b["brier"] - (b["reliability"] - b["resolution"] + b["uncertainty"])) < 1e-9
    assert b["reliability"] < 0.01                          # калибровано → надёжность мала


def test_pit_uniform_when_calibrated_and_coverage():
    rng = np.random.default_rng(6)
    ens = [rng.standard_normal(500) for _ in range(800)]
    y = [rng.standard_normal() for _ in range(800)]         # y из того же распределения
    u = pit_values(ens, y, seed=1)
    assert ks_uniform(u)["p_value"] > 0.05                  # калибровка не отвергается
    lo = np.array([np.quantile(e, 0.05) for e in ens])
    hi = np.array([np.quantile(e, 0.95) for e in ens])
    assert abs(interval_coverage(lo, hi, np.array(y)) - 0.90) < 0.05

    narrow = [e * 0.3 for e in ens]                         # заниженная неопределённость
    lo2 = np.array([np.quantile(e, 0.05) for e in narrow])
    hi2 = np.array([np.quantile(e, 0.95) for e in narrow])
    assert interval_coverage(lo2, hi2, np.array(y)) < 0.80  # покрытие проваливается — честно видно


def test_skill_and_calibration_curve():
    assert skill_score(0.5, 1.0) == 0.5
    assert skill_score(2.0, 1.0) == -1.0
    c = calibration_curve([0.1, 0.1, 0.9, 0.9], [0, 0, 1, 1], bins=5)
    assert c["frequency"][0] == 0.0 and c["frequency"][-1] == 1.0


# ── слепая проверка ──────────────────────────────────────────────────────────────

def _oscillator(T=400, seed=0):
    """Затухающее вращение с лёгким шумом — здесь динамика реально помогает прогнозу."""
    rng = np.random.default_rng(seed)
    th = 0.3
    A = 0.995 * np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    x = np.array([2.0, 0.0])
    X = [x]
    for _ in range(T):
        x = A @ x + 0.01 * rng.standard_normal(2)
        X.append(x)
    return np.array(X)


def test_backtest_beats_persistence_on_dynamics():
    X = _oscillator()
    rep = rolling_backtest(X, 1.0, horizons=(1, 3, 6), n_origins=15, n_ensemble=120,
                           discrete=True, var_index=0, seed=0)
    assert rep.n_origins >= 3
    assert set(rep.coverage) == {1, 3, 6}
    assert max(rep.crps_skill_vs_climatology.values()) > 0.05       # где-то динамика бьёт климатологию
    assert "ПРОЙДЕНА" in rep.verdict or "ЧАСТИЧНО" in rep.verdict
    for h in (1, 3, 6):
        assert 0.0 <= rep.coverage[h] <= 1.0


def test_backtest_honest_on_white_noise():
    rng = np.random.default_rng(7)
    X = rng.standard_normal((300, 1))                      # нет динамики: ловить нечего
    rep = rolling_backtest(X, 1.0, horizons=(1, 2), n_origins=12, n_ensemble=100,
                           discrete=True, var_index=0, seed=0)
    assert rep.n_origins >= 3
    # Инерцию модель на шуме как раз обязана побить (последнее значение — плохой прогноз шума),
    # но климатологию — не должна: сверх «обычного разброса» тут знать нечего.
    assert rep.crps_skill_vs_climatology[1] < 0.1
    # поэтому вердикт не вправе объявить полный успех на чистом шуме
    assert not rep.verdict.startswith("ПРОЙДЕНА")


def test_blind_validation_shape():
    X = _oscillator(T=250)
    out = blind_validation(X, 1.0, names=["a", "b"], horizons=(1, 3), n_origins=10, n_ensemble=80,
                           discrete=True)
    assert set(out["per_variable"]) == {"a", "b"}
    assert "verdict" in out["per_variable"]["a"]
