# -*- coding: utf-8 -*-
"""Математическое ядро «вперёд» (iki/math_core/forward_dynamics.py): каждая функция
сверяется с системой, у которой ответ известен заранее."""

from __future__ import annotations

import math

import numpy as np
import pytest

from iki.math_core import forward_dynamics as fd


# ─── интеграторы ────────────────────────────────────────────────────────────

def test_rk45_matches_analytic_oscillator():
    f = lambda t, x: np.array([x[1], -x[0]])
    t, x = fd.rk45(f, [1.0, 0.0], 0.0, 10.0, rtol=1e-9, atol=1e-12)
    assert abs(t[-1] - 10.0) < 1e-12
    assert np.allclose(x[-1], [math.cos(10), -math.sin(10)], atol=1e-7)
    assert np.allclose(fd.rk4(f, [1.0, 0.0], 0.01, 1000)[-1], x[-1], atol=1e-6)


def test_symplectic_keeps_energy_where_rk4_drifts():
    # маятник: H = p²/2 − cos q
    H = lambda q, p: p ** 2 / 2 - np.cos(q)
    Q, P = fd.leapfrog(lambda q: np.sin(q), [2.0], [0.0], 0.1, 20000)
    e = H(Q[:, 0], P[:, 0])
    assert np.ptp(e) < 5e-3, "чехарда: энергия колеблется, но не уплывает"
    Z = fd.implicit_midpoint(lambda z: np.array([z[1], -z[0]]), [1.0, 0.0], 0.1, 20000)
    assert abs((Z[-1] ** 2).sum() - 1.0) < 1e-8, "средняя точка хранит квадратичный инвариант"
    R = fd.rk4(lambda t, z: np.array([z[1], -z[0]]), [1.0, 0.0], 0.5, 4000)
    assert abs((R[-1] ** 2).sum() - 1.0) > 1e-2, "RK4 на грубом шаге энергию теряет"


def test_constrained_lagrangian_holds_the_constraint():
    # точка на стержне длины 1 в поле тяжести: связь x² + y² = 1
    g = lambda q: np.array([q @ q - 1.0])
    G = lambda q: 2 * q[None, :]
    force = lambda q: np.array([0.0, -9.81])
    q, v = np.array([1.0, 0.0]), np.array([0.0, 0.0])
    e0 = 9.81 * q[1]
    for _ in range(2000):
        q, v = fd.constrained_step(q, v, 0.002, force, g, G, np.ones(2))
    assert abs(q @ q - 1.0) < 1e-9 and abs(q @ v) < 1e-9
    assert abs(0.5 * v @ v + 9.81 * q[1] - e0) < 1e-3


# ─── опознание поля ─────────────────────────────────────────────────────────

def _lotka(T=2000, dt=0.01):
    f = lambda t, x: np.array([1.0 * x[0] - 0.5 * x[0] * x[1], -0.8 * x[1] + 0.3 * x[0] * x[1]])
    return fd.rk4(f, [2.0, 1.0], dt, T), dt


def test_identify_recovers_lotka_volterra():
    X, dt = _lotka()
    vf = fd.identify_dynamics(X, dt, degree=2, names=["жертвы", "хищники"])
    terms = {t: k for k, t in enumerate(vf.terms)}
    assert abs(vf.coef[terms[(0,)], 0] - 1.0) < 0.02 and abs(vf.coef[terms[(0, 1)], 0] + 0.5) < 0.02
    assert abs(vf.coef[terms[(1,)], 1] + 0.8) < 0.02 and abs(vf.coef[terms[(0, 1)], 1] - 0.3) < 0.02
    assert int((vf.coef != 0).sum()) == 4, vf.equations()
    assert np.max(np.abs(vf.rollout(X[0], 500) - X[:501])) < 0.05
    assert "жертвы·хищники" in vf.equations()[0]


def test_identify_discrete_map_and_lyapunov_of_logistic():
    x = [0.3]
    for _ in range(600):
        x.append(4 * x[-1] * (1 - x[-1]))
    vf = fd.identify_dynamics(np.array(x), 1.0, degree=2, discrete=True)
    assert np.allclose(vf.coef[:, 0], [0, 4, -4], atol=1e-6)
    lam = fd.lyapunov_max(vf.step, [0.3], steps=4000, burn=100)
    assert abs(lam - math.log(2)) < 0.05
    assert abs(fd.predictability_horizon(lam, 1e-6, 1e-1) - math.log(1e5) / lam) < 1e-9
    assert fd.predictability_horizon(-0.1, 1e-6, 0.1) == math.inf


def test_stability_equilibrium_and_port_hamiltonian():
    A = np.array([[-0.3, 1.0, 0.0], [-1.0, -0.2, 0.5], [0.0, -0.5, -0.4]])
    f = lambda x: A @ (x - np.array([1.0, 2.0, 3.0]))
    xe, ok = fd.equilibrium(f, [0.0, 0.0, 0.0])
    assert ok and np.allclose(xe, [1, 2, 3], atol=1e-8)
    st = fd.stability(f, xe)
    assert st["stable"] and st["oscillatory"] and st["margin"] > 0
    ph = fd.port_hamiltonian(A)
    assert ph["exists"] and ph["residual"] < 1e-9
    assert np.allclose(ph["J"], -ph["J"].T) and np.min(np.linalg.eigvalsh(ph["R"])) > 0
    traj = fd.rk4(lambda t, x: A @ x, [1.0, -1.0, 0.5], 0.01, 2000)
    H = fd.energy(ph["Q"], traj)
    assert np.all(np.diff(H) < 1e-12), "энергия вдоль траектории только убывает"
    assert not fd.port_hamiltonian(np.array([[0.1, 0.0], [0.0, -1.0]]))["exists"]


def test_early_warning_fires_before_fold():
    # ẋ = r + x − x³/3 с медленным дрейфом r к складке (r = 2/3): возврат к равновесию
    # замедляется в шесть раз, а сам перелом в ряд ещё не попал
    def series(drift, seed, n=8000, dt=0.1):
        rng = np.random.default_rng(seed)
        x, out = -1.9, []
        for i in range(n):
            r = -0.5 + (1.12 * i / n if drift else 0.0)
            x += dt * (r + x - x ** 3 / 3) + 0.05 * math.sqrt(dt) * rng.standard_normal()
            out.append(x)
        return np.array(out)
    for seed in (1, 2, 3):
        s = series(True, seed)[:7600]
        assert s.max() < -1.0, "до перелома ряд не дошёл"
        w = fd.early_warning(s, window=1000, step=200)
        c = fd.early_warning(series(False, seed)[:7600], window=1000, step=200)
        assert w["warning"] and w["tau_ac1"] > 0.5 and w["tau_variance"] > 0.5
        assert not c["warning"]


# ─── топология ──────────────────────────────────────────────────────────────

def test_persistent_homology_sees_the_loop():
    rng = np.random.default_rng(0)
    a = rng.uniform(0, 2 * np.pi, 60)
    circle = np.column_stack([np.cos(a), np.sin(a)]) + 0.03 * rng.standard_normal((60, 2))
    blob = 0.5 * rng.standard_normal((60, 2))
    pc, pb = fd.persistent_homology(circle), fd.persistent_homology(blob)
    sc, sb = fd.persistence_summary(pc["H1"]), fd.persistence_summary(pb["H1"])
    assert sc["max"] > 1.0 and sc["max"] / pc["diameter"] > 0.5
    assert sb["max"] / pb["diameter"] < 0.25
    assert len(pc["H0"]) == 59
    assert fd.diagram_distance(pc["H1"], pb["H1"]) > 0.8
    assert fd.diagram_distance(pc["H1"], pc["H1"]) == 0
    two = np.vstack([circle, circle + [5.0, 0.0]])
    big = sorted((d - b for b, d in fd.persistent_homology(two, max_points=120, max_edge=2.5)["H1"]))[-2:]
    assert min(big) > 1.0, "две окружности — две долгие петли"


def test_manifold_dimension_and_topological_shift():
    rng = np.random.default_rng(0)
    a = rng.uniform(0, 2 * np.pi, 300)
    curve = np.column_stack([np.cos(a), np.sin(a), 0.3 * np.cos(2 * a)])
    assert abs(fd.intrinsic_dimension(curve) - 1.0) < 0.25
    assert abs(fd.intrinsic_dimension(rng.standard_normal((400, 3))) - 3.0) < 0.6
    w, psi = fd.diffusion_map(curve, 2)
    assert psi.shape == (300, 2) and w[0] > w[1] > 0
    # ряд: шум → чистый цикл; форма аттрактора меняется на стыке
    t = np.arange(600)
    x = np.concatenate([rng.standard_normal(600), np.sin(2 * np.pi * t / 40) + 0.02 * rng.standard_normal(600)])
    sh = fd.topological_shift(x, window=200, step=100, tau=10)
    rel = np.array(sh["h1_max_rel"])
    idx = np.array(sh["index"])
    assert rel[idx >= 900].min() > rel[idx < 600].max(), "у цикла петля толще, чем у шума"
    assert any(sh["shift"])


# ─── управление ─────────────────────────────────────────────────────────────

def test_linear_mpc_stabilises_unstable_plant():
    A = np.array([[1.1, 0.2], [0.0, 1.05]])
    B = np.array([[0.0], [1.0]])
    Q, R = np.eye(2), 0.1 * np.eye(1)
    r = fd.mpc_linear(A, B, Q, R, [3.0, -2.0], 60, horizon=25)
    assert np.linalg.norm(r["X"][-1]) < 1e-3
    assert np.max(np.abs(np.linalg.eigvals(A - B @ r["K"]))) < 1.0
    free = np.linalg.matrix_power(A, 60) @ np.array([3.0, -2.0])
    assert np.linalg.norm(free) > 100


def test_ilqr_and_nonlinear_mpc_on_pendulum():
    dt = 0.05

    def step(x, u):                       # маятник с трением, управление — момент
        th, om = x
        return np.array([th + dt * om, om + dt * (-math.sin(th) - 0.1 * om + u[0])])

    Q, R, Qf = np.diag([1.0, 0.1]), 0.01 * np.eye(1), np.diag([50.0, 5.0])
    x0, target = np.array([0.0, 0.0]), np.array([1.0, 0.0])
    U0 = np.zeros((60, 1))
    sol = fd.ilqr(step, x0, U0, Q, R, Qf, x_ref=target, u_min=-2.0, u_max=2.0)
    base = fd.ilqr(step, x0, U0, Q, R, Qf, x_ref=target, iters=0)["cost"]
    assert sol["cost"] < 0.5 * base and abs(sol["X"][-1, 0] - 1.0) < 0.05
    assert np.all(np.abs(sol["U"]) <= 2.0 + 1e-12)
    m = fd.mpc_nonlinear(step, x0, 1, Q, R, Qf, steps=80, horizon=20, x_ref=target, u_min=-2.0, u_max=2.0,
                         noise_sd=0.002, seed=3)
    assert abs(m["X"][-1, 0] - 1.0) < 0.05


def test_closed_loop_scenarios_hoeffding_bound():
    A, B = np.array([[0.9]]), np.array([[1.0]])
    K = fd.lqr_gains(A, B, np.eye(1), np.eye(1), horizon=30)[0][0]
    r = fd.closed_loop_scenarios(lambda x, t: -K @ x, lambda x, u: A @ x + B @ u, [1.0], 30, n_scenarios=400,
                                 noise_sd=0.05, violates=lambda x, u: abs(x[0]) > 1.5,
                                 stage_cost=lambda x, u: float(x @ x + u @ u), seed=2)
    assert r["violation_rate"] == 0.0
    assert abs(r["violation_upper_bound"] - math.sqrt(math.log(20) / 800)) < 1e-12
    assert np.all(r["q05"] <= r["q50"]) and np.all(r["q50"] <= r["q95"])


# ─── теория информации ──────────────────────────────────────────────────────

def test_transfer_entropy_finds_direction():
    rng = np.random.default_rng(0)
    n = 3000
    x = np.zeros(n)
    y = np.zeros(n)
    for t in range(1, n):
        x[t] = 0.6 * x[t - 1] + rng.standard_normal()
        y[t] = 0.3 * y[t - 1] + 0.8 * x[t - 1] + 0.5 * rng.standard_normal()
    xy = fd.transfer_entropy(x, y, surrogates=100)
    yx = fd.transfer_entropy(y, x, surrogates=100)
    assert xy["p_value"] < 0.02 and xy["effective"] > 0.1
    assert yx["effective"] < 0.02 and xy["effective"] > 10 * max(yx["effective"], 1e-3)
    fl = fd.information_flow(np.column_stack([x, y]), ["x", "y"], surrogates=60)
    assert fl["links"][0]["from"] == "x" and fl["net_out"]["x"] > 0 > fl["net_out"]["y"]


def test_entropy_measures():
    rng = np.random.default_rng(0)
    noise = rng.standard_normal(1500)
    sine = np.sin(np.arange(1500) * 0.2)
    assert fd.sample_entropy(noise) > 1.5 > 0.5 > fd.sample_entropy(sine)
    mse = fd.multiscale_entropy(noise, range(1, 7))
    assert mse[1] > mse[6], "у белого шума энтропия падает с масштабом"
    # максимум энтропии на {1..6} при среднем 4,5 — распределение Больцмана (кость Джейнса)
    k = np.arange(1, 7.0)
    r = fd.maxent_distribution(k[:, None], [4.5])
    assert r["converged"] and abs(r["p"] @ k - 4.5) < 1e-8
    assert np.all(np.diff(r["p"]) > 0) and np.allclose(r["p"][1:] / r["p"][:-1], math.exp(r["lambda"][0]))
    u = fd.maxent_distribution(k[:, None], [3.5])
    assert np.allclose(u["p"], 1 / 6, atol=1e-8) and abs(u["entropy"] - math.log(6)) < 1e-8


# ─── прогноз и общий разбор ─────────────────────────────────────────────────

def test_forecast_bands_cover_truth_and_flag_divergence():
    X, dt = _lotka(1500)
    rng = np.random.default_rng(0)
    Xn = X + 0.01 * rng.standard_normal(X.shape)
    vf = fd.identify_dynamics(Xn[:1000], dt, degree=2, smooth=5)
    fc = fd.forecast(vf, Xn[999], 300, n_ensemble=200, seed=1)
    lo, hi = fc["quantiles"][0.05], fc["quantiles"][0.95]
    inside = ((X[999:1300] >= lo) & (X[999:1300] <= hi)).mean()
    assert fc["reliable"] and inside > 0.8, inside
    cf = fd.conformal_halfwidth(Xn, dt, 100, degree=2, smooth=5, origins=8)
    assert cf["halfwidth"].shape == (100, 2) and cf["k"] >= 5
    bad = fd.VectorField(coef=np.array([[0.0], [0.0], [1.0]]), terms=[(), (0,), (0, 0)], n_state=1, dt=0.1,
                         x_abs_max=np.array([1.0]))
    assert not fd.forecast(bad, [5.0], 200, n_ensemble=20)["reliable"], "ẋ = x² убегает за конечное время"


def test_analyze_state_end_to_end():
    A = np.array([[-0.05, 1.0], [-1.0, -0.05]])
    rng = np.random.default_rng(0)
    x, rows = np.array([2.0, 0.0]), []
    for _ in range(800):
        x = x + 0.05 * (A @ x) + 0.01 * rng.standard_normal(2)
        rows.append(x * [3.0, 0.5] + [100.0, -7.0])
    r = fd.analyze_state(np.array(rows), 0.05, ["давление", "поток"])
    assert r["status"] == fd.STATUS and len(r["model"]["equations"]) == 2
    assert r["stability"]["stable"] and r["stability"]["oscillatory"]
    assert abs(r["stability"]["equilibrium"][0] - 100.0) < 2.0
    assert r["energy"]["exists"] and r["energy"]["now"] < r["energy"]["window_max"]
    assert r["predictability"]["lyapunov_max"] < 0.05
    assert {"q05", "q50", "q95", "t"} <= set(r["forecast"])
    assert len(r["forecast"]["q50"]) == len(r["forecast"]["t"])
    short = fd.analyze_state(np.arange(6.0))
    assert "error" in short
