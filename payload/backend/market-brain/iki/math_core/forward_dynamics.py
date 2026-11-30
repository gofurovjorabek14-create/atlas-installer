# -*- coding: utf-8 -*-
"""Динамика вперёд: траектория из ТЕКУЩЕГО состояния по уравнениям, а не по похожим случаям.

ЗАЧЕМ (ТЗ владельца 11.11.2026). До этого модуля прогнозы Атласа держались на частотах и
рядах прошлого: «как часто такое бывало», «куда шёл ряд». Там, где будущее на прошлое не
похоже, такой прогноз ошибается, и именно там он нужен (см. `iki/назначенное_будущее.py`).
Здесь будущее считается иначе: по текущему окну наблюдений оценивается ВЕКТОРНОЕ ПОЛЕ
системы dx/dt = f(x, u), а дальше работает математика самого поля — интегрирование,
устойчивость, энергия, управление. Сопоставления с прошлыми эпизодами нет нигде.

ЧТО ЗДЕСЬ ЕСТЬ (всё — numpy, без scipy и torch: правило зависимостей Атласа).

* **Системы и интеграторы**: RK4, адаптивный Дорман — Принс 5(4), симплектический
  «чехарда» (Штёрмер — Верле), неявная средняя точка, шаг со связями (RATTLE) для
  лагранжевых систем с тождествами-связями g(q) = 0.
* **Опознание поля по окну**: разреженная регрессия на библиотеке одночленов
  (SINDy, последовательные пороговые наименьшие квадраты) для непрерывного времени
  и для отображения x_{t+1} = F(x_t); ковариация коэффициентов.
* **Устойчивость и переломы**: якобиан, собственные числа, равновесия (Ньютон),
  старший показатель Ляпунова и ГОРИЗОНТ ПРЕДСКАЗУЕМОСТИ, ранние признаки перелома
  (дисперсия и автокорреляция со статистикой Кендалла).
* **Порт-гамильтонова форма**: для линеаризации A = (J − R)·Q с J = −Jᵀ, R ⪰ 0 и
  энергией H(x) = ½ xᵀQx — баланс «накоплено / рассеяно / подано».
* **Топология состояния**: вложение Такенса, устойчивые гомологии H0 и H1
  (комплекс Вьеториса — Рипса, редукция граничной матрицы над Z₂), сдвиг топологии
  между окнами, диффузионные карты, внутренняя размерность (TwoNN).
* **Оптимальное управление**: конечногоризонтный LQR (Риккати), нелинейный iLQR,
  управление с прогнозирующей моделью (MPC, скользящий горизонт), оценка замкнутого
  контура по сценариям шума с границей Хёфдинга на вероятность нарушения.
* **Теория информации**: перенос энтропии X → Y с суррогатами, многомасштабная
  энтропия (выборочная энтропия по масштабам Косты), распределение максимума энтропии
  при заданных моментах.
* **Прогноз с полосами**: ансамбль по неопределённости коэффициентов и шуму,
  конформные полуширины по скользящему началу внутри окна.

ГРАНИЦЫ, НАЗВАННЫЕ ПРЯМО (правило Атласа: не обещать непроверенного).

1. «Совсем без истории» невозможно: коэффициенты уравнений откуда-то берутся. Здесь они
   оцениваются по текущему окну наблюдений или задаются структурно (тождества, законы
   сохранения) — но НЕ подбором похожих прошлых событий.
2. Гамильтониан экономической или политической системы — выбор модели, а не закон
   природы. Энергия здесь — квадратичная форма, которая доказуемо убывает у устойчивой
   линеаризации; у неустойчивой её нет, и это само по себе вывод.
3. Полосы прогноза верны ВНУТРИ модели. Конформная полуширина гарантирует покрытие
   только при обмениваемости ошибок; смена режима эту предпосылку ломает.
4. Слепой проверки на данных Атласа у модуля пока нет. До неё вывод помечается
   :data:`STATUS` и не выдаётся за прогноз с доказанной точностью.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

Array = np.ndarray
STATUS = ("модельный расчёт: уравнения оценены по текущему окну, "
          "слепой проверки на данных Атласа нет")
_BIG = 1e9


# ═══════════════════════════════════════════════════════════════════════════
# 1. Интеграторы
# ═══════════════════════════════════════════════════════════════════════════

def rk4(f: Callable[[float, Array], Array], x0: Sequence[float], dt: float, steps: int,
        t0: float = 0.0) -> Array:
    """Классический Рунге — Кутта 4-го порядка. Возвращает траекторию [steps+1, n]."""
    x = np.asarray(x0, float).copy()
    out = np.empty((steps + 1, x.size))
    out[0], t = x, t0
    for i in range(steps):
        k1 = f(t, x)
        k2 = f(t + dt / 2, x + dt / 2 * k1)
        k3 = f(t + dt / 2, x + dt / 2 * k2)
        k4 = f(t + dt, x + dt * k3)
        x = x + dt / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        t += dt
        out[i + 1] = x
    return out


_DP_A = ((), (1 / 5,), (3 / 40, 9 / 40), (44 / 45, -56 / 15, 32 / 9),
         (19372 / 6561, -25360 / 2187, 64448 / 6561, -212 / 729),
         (9017 / 3168, -355 / 33, 46732 / 5247, 49 / 176, -5103 / 18656),
         (35 / 384, 0.0, 500 / 1113, 125 / 192, -2187 / 6784, 11 / 84))
_DP_C = (0.0, 1 / 5, 3 / 10, 4 / 5, 8 / 9, 1.0, 1.0)
_DP_B5 = (35 / 384, 0.0, 500 / 1113, 125 / 192, -2187 / 6784, 11 / 84, 0.0)
_DP_B4 = (5179 / 57600, 0.0, 7571 / 16695, 393 / 640, -92097 / 339200, 187 / 2100, 1 / 40)


def rk45(f: Callable[[float, Array], Array], x0: Sequence[float], t0: float, t1: float, *,
         rtol: float = 1e-6, atol: float = 1e-9, h0: Optional[float] = None,
         max_steps: int = 200_000) -> Tuple[Array, Array]:
    """Дорман — Принс 5(4) с выбором шага по оценке ошибки. Возвращает (t, x)."""
    x = np.asarray(x0, float).copy()
    t, h = t0, (h0 or (t1 - t0) / 100.0)
    ts, xs = [t], [x.copy()]
    while t < t1 - 1e-14 and len(ts) < max_steps:
        h = min(h, t1 - t)
        k: List[Array] = []
        for i in range(7):
            xi = x + h * sum(a * kj for a, kj in zip(_DP_A[i], k)) if i else x
            k.append(np.asarray(f(t + _DP_C[i] * h, xi), float))
        x5 = x + h * sum(b * kj for b, kj in zip(_DP_B5, k))
        x4 = x + h * sum(b * kj for b, kj in zip(_DP_B4, k))
        sc = atol + rtol * np.maximum(np.abs(x), np.abs(x5))
        err = float(np.sqrt(np.mean(((x5 - x4) / sc) ** 2)))
        if err <= 1.0:
            t, x = t + h, x5
            ts.append(t)
            xs.append(x.copy())
        h *= 5.0 if err == 0 else min(5.0, max(0.2, 0.9 * err ** -0.2))
    return np.array(ts), np.array(xs)


def leapfrog(grad_V: Callable[[Array], Array], q0: Sequence[float], p0: Sequence[float],
             dt: float, steps: int, m_inv: Any = 1.0) -> Tuple[Array, Array]:
    """Симплектическая «чехарда» для H = ½ pᵀM⁻¹p + V(q): сохраняет фазовый объём,
    энергия не уплывает на длинном горизонте (в отличие от RK4)."""
    q, p = np.asarray(q0, float).copy(), np.asarray(p0, float).copy()
    mi = np.asarray(m_inv, float)
    vel = (lambda pp: mi @ pp) if mi.ndim == 2 else (lambda pp: mi * pp)
    Q, P = np.empty((steps + 1, q.size)), np.empty((steps + 1, p.size))
    Q[0], P[0] = q, p
    g = grad_V(q)
    for i in range(steps):
        ph = p - dt / 2 * g
        q = q + dt * vel(ph)
        g = grad_V(q)
        p = ph - dt / 2 * g
        Q[i + 1], P[i + 1] = q, p
    return Q, P


def implicit_midpoint(f: Callable[[Array], Array], x0: Sequence[float], dt: float, steps: int, *,
                      iters: int = 60, tol: float = 1e-12) -> Array:
    """Неявная средняя точка x₁ = x + dt·f((x + x₁)/2): симплектична для гамильтоновых
    систем общего вида и точно сохраняет квадратичные инварианты."""
    x = np.asarray(x0, float).copy()
    out = np.empty((steps + 1, x.size))
    out[0] = x
    for i in range(steps):
        x1 = x + dt * f(x)
        for _ in range(iters):
            nx = x + dt * f((x + x1) / 2)
            if np.max(np.abs(nx - x1)) < tol:
                x1 = nx
                break
            x1 = nx
        x = x1
        out[i + 1] = x
    return out


def constrained_step(q: Array, v: Array, dt: float, force: Callable[[Array], Array],
                     g: Callable[[Array], Array], G: Callable[[Array], Array], m_inv: Array, *,
                     iters: int = 30, tol: float = 1e-11) -> Tuple[Array, Array]:
    """Шаг лагранжевой системы со связями g(q) = 0 (схема RATTLE).

    Связи — это тождества, которые система обязана держать на каждом шаге: баланс
    запаса и потоков, сумма долей = 1, длина звена. Положение проецируется на
    многообразие связей, скорость — на его касательное пространство.
    ``G(q)`` — матрица Якоби связей [m, n]; ``m_inv`` — диагональ M⁻¹."""
    m_inv = np.asarray(m_inv, float)
    Gq = np.atleast_2d(G(q))
    vh = v + dt / 2 * m_inv * force(q)
    qn = q + dt * vh
    for _ in range(iters):
        c = np.atleast_1d(g(qn))
        if np.max(np.abs(c)) < tol:
            break
        Gn = np.atleast_2d(G(qn))
        lam = np.linalg.solve(Gn @ (m_inv[:, None] * Gq.T), c)
        qn = qn - m_inv * (Gq.T @ lam)
    vh = (qn - q) / dt
    vn = vh + dt / 2 * m_inv * force(qn)
    Gn = np.atleast_2d(G(qn))
    mu = np.linalg.solve(Gn @ (m_inv[:, None] * Gn.T), Gn @ vn)
    return qn, vn - m_inv * (Gn.T @ mu)


# ═══════════════════════════════════════════════════════════════════════════
# 2. Опознание векторного поля по текущему окну
# ═══════════════════════════════════════════════════════════════════════════

def library_terms(n: int, degree: int) -> List[Tuple[int, ...]]:
    """Одночлены до степени ``degree`` от n переменных: (), (0,), (1,), (0,0), (0,1)…"""
    terms: List[Tuple[int, ...]] = [()]
    for d in range(1, degree + 1):
        terms += list(itertools.combinations_with_replacement(range(n), d))
    return terms


def library(Z: Array, terms: Sequence[Tuple[int, ...]]) -> Array:
    """Матрица библиотеки Θ(Z) [строк, одночленов]."""
    Z = np.atleast_2d(np.asarray(Z, float))
    out = np.ones((Z.shape[0], len(terms)))
    for k, t in enumerate(terms):
        for i in t:
            out[:, k] *= Z[:, i]
    return out


@dataclass
class VectorField:
    """Опознанное поле: dx/dt = Θ(x, u)·coef (или x_{t+1} = Θ(x_t, u_t)·coef)."""
    coef: Array
    terms: List[Tuple[int, ...]]
    n_state: int
    n_input: int = 0
    dt: float = 1.0
    discrete: bool = False
    names: List[str] = field(default_factory=list)
    resid_sd: Optional[Array] = None
    cov: Optional[List[Optional[Array]]] = None
    r2: Optional[Array] = None
    x_abs_max: Optional[Array] = None

    def _z(self, x: Array, u: Optional[Array]) -> Array:
        z = np.atleast_2d(np.asarray(x, float))
        if self.n_input:
            uu = np.zeros(self.n_input) if u is None else np.asarray(u, float)
            z = np.column_stack([z, np.broadcast_to(uu, (z.shape[0], self.n_input))])
        return z

    def f(self, x: Array, u: Optional[Array] = None) -> Array:
        out = library(self._z(x, u), self.terms) @ self.coef
        return out[0] if np.ndim(x) == 1 else out

    def step(self, x: Array, u: Optional[Array] = None) -> Array:
        """Один шаг длиной dt (для непрерывного поля — RK4)."""
        with np.errstate(over="ignore", invalid="ignore"):
            if self.discrete:
                y = self.f(x, u)
            else:
                h = self.dt
                k1 = self.f(x, u)
                k2 = self.f(x + h / 2 * k1, u)
                k3 = self.f(x + h / 2 * k2, u)
                k4 = self.f(x + h * k3, u)
                y = x + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        return np.clip(np.nan_to_num(y, nan=_BIG, posinf=_BIG, neginf=-_BIG), -_BIG, _BIG)

    def rollout(self, x0: Sequence[float], steps: int, U: Optional[Array] = None) -> Array:
        x = np.asarray(x0, float).copy()
        out = np.empty((steps + 1, x.size))
        out[0] = x
        for t in range(steps):
            x = self.step(x, None if U is None else U[t])
            out[t + 1] = x
        return out

    def equations(self, digits: int = 4) -> List[str]:
        nm = self.names or [f"x{i}" for i in range(self.n_state + self.n_input)]
        left = (lambda j: f"{nm[j]}[t+1]") if self.discrete else (lambda j: f"d{nm[j]}/dt")
        out = []
        for j in range(self.n_state):
            parts = []
            for k, t in enumerate(self.terms):
                c = self.coef[k, j]
                if c != 0:
                    parts.append(f"{c:+.{digits}g}" + ("" if not t else "·" + "·".join(nm[i] for i in t)))
            out.append(f"{left(j)} = " + (" ".join(parts) if parts else "0"))
        return out

    def sample_coefs(self, rng: np.random.Generator, size: int) -> Array:
        """Выборка коэффициентов [size, одночленов, n] из их оценённого распределения."""
        C = np.broadcast_to(self.coef, (size,) + self.coef.shape).copy()
        if self.cov is None:
            return C
        for j, cov in enumerate(self.cov):
            act = np.flatnonzero(self.coef[:, j])
            if cov is None or not len(act) or cov.shape[0] != len(act):
                continue
            w, V = np.linalg.eigh((cov + cov.T) / 2)
            L = V * np.sqrt(np.clip(w, 0, None))
            C[:, act, j] += rng.standard_normal((size, len(act))) @ L.T
        return C


def _smooth(X: Array, w: int) -> Array:
    k = np.ones(w) / w
    pad = w // 2
    Xp = np.pad(X, ((pad, w - 1 - pad), (0, 0)), mode="edge")
    return np.column_stack([np.convolve(Xp[:, j], k, mode="valid") for j in range(X.shape[1])])


def identify_dynamics(X: Array, dt: float = 1.0, *, U: Optional[Array] = None, degree: int = 2,
                      threshold: float = 0.05, discrete: bool = False,
                      names: Optional[Sequence[str]] = None, smooth: int = 0,
                      ridge: float = 1e-10, max_iter: int = 12) -> VectorField:
    """Разреженное опознание поля по окну наблюдений X [T, n] (SINDy, STLSQ).

    Непрерывный случай: производная — центральные разности, регрессия dX/dt на Θ(X, U).
    Дискретный: регрессия X[t+1] на Θ(X[t], U[t]). Столбцы Θ нормируются; одночлен
    отбрасывается, если его вклад меньше ``threshold`` от наибольшего в уравнении."""
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    T, n = X.shape
    m = 0
    Z = X
    if U is not None:
        U = np.asarray(U, float)
        U = U[:, None] if U.ndim == 1 else U
        m, Z = U.shape[1], np.column_stack([X, U[:T]])
    if discrete:
        Y, Zt = X[1:], Z[:-1]
    else:
        Xs = _smooth(X, smooth) if smooth and smooth > 1 else X
        Y, Zt = np.gradient(Xs, dt, axis=0, edge_order=2)[1:-1], Z[1:-1]
    terms = library_terms(n + m, degree)
    K = len(terms)
    if len(Y) < K + 2:
        raise ValueError(f"окно слишком короткое: {len(Y)} точек на {K} одночленов")
    Th = library(Zt, terms)
    scale = np.sqrt((Th ** 2).mean(axis=0))
    scale[scale == 0] = 1.0
    Thn = Th / scale
    lam = ridge * len(Y)

    def ls(A: Array, y: Array) -> Array:
        return np.linalg.solve(A.T @ A + lam * np.eye(A.shape[1]), A.T @ y)

    coef = np.zeros((K, n))
    covs: List[Optional[Array]] = []
    resid_sd, r2 = np.zeros(n), np.zeros(n)
    for j in range(n):
        act = np.ones(K, bool)
        c = np.zeros(K)
        for _ in range(max_iter):
            c = np.zeros(K)
            if not act.any():
                break
            A = Thn[:, act]
            Gi = np.linalg.inv(A.T @ A + lam * np.eye(A.shape[1]))
            ca = Gi @ (A.T @ Y[:, j])
            rs = Y[:, j] - A @ ca
            se = np.sqrt(float(rs @ rs) / max(1, len(Y) - A.shape[1]) * np.clip(np.diag(Gi), 0, None))
            rel = np.abs(ca) / max(float(np.abs(ca).max()), 1e-300)
            # Малый одночлен убирается, только если он ещё и неотличим от шума: слабое
            # трение (5% от главной связи) мало по величине, но именно оно решает,
            # устойчива ли система. Совсем крошечные (в 50 раз ниже порога) — всегда.
            # Неотличимый от шума (|t| < 2,5) убирается при любой величине: иначе в
            # уравнении чистого шума «главным» становился бы случайный одночлен.
            tstat = np.abs(ca) / np.maximum(se, 1e-300)
            drop = (rel < threshold / 50) | (tstat < 2.5) | ((rel < threshold) & (tstat < 3))
            c[act] = ca
            if not drop.any():
                break
            act[np.flatnonzero(act)[drop]] = False
        A = Thn[:, act]
        res = Y[:, j] - (A @ c[act] if act.any() else 0.0)
        s2 = float(res @ res) / max(1, len(Y) - int(act.sum()))
        if act.any():
            cn = s2 * np.linalg.inv(A.T @ A + lam * np.eye(A.shape[1]))
            covs.append(cn / np.outer(scale[act], scale[act]))
        else:
            covs.append(None)
        coef[:, j] = c / scale
        resid_sd[j] = math.sqrt(s2)
        r2[j] = 1.0 - float(res.var()) / max(float(Y[:, j].var()), 1e-300)
    nm = list(names) if names else [f"x{i}" for i in range(n)]
    nm += [f"u{i}" for i in range(m)] if len(nm) < n + m else []
    return VectorField(coef=coef, terms=terms, n_state=n, n_input=m, dt=dt, discrete=discrete,
                       names=nm, resid_sd=resid_sd, cov=covs, r2=r2,
                       x_abs_max=np.abs(X).max(axis=0))


# ═══════════════════════════════════════════════════════════════════════════
# 3. Устойчивость, равновесия, предсказуемость, ранние признаки перелома
# ═══════════════════════════════════════════════════════════════════════════

def jacobian(f: Callable[[Array], Array], x: Sequence[float], eps: float = 1e-6) -> Array:
    """Якобиан центральными разностями."""
    x = np.asarray(x, float)
    f0 = np.asarray(f(x), float)
    J = np.empty((f0.size, x.size))
    for i in range(x.size):
        d = np.zeros_like(x)
        d[i] = eps * max(1.0, abs(x[i]))
        J[:, i] = (np.asarray(f(x + d)) - np.asarray(f(x - d))) / (2 * d[i])
    return J


def stability(f: Callable[[Array], Array], x: Sequence[float], *, discrete: bool = False,
              dt: float = 1.0) -> Dict[str, Any]:
    """Линейная устойчивость в точке x. Непрерывное время: запас = −max Re λ;
    дискретное: запас = 1 − ρ(J). Время возврата — за сколько возмущение гаснет в e раз."""
    ev = np.linalg.eigvals(jacobian(f, x))
    if discrete:
        rho = float(np.max(np.abs(ev)))
        margin = 1.0 - rho
        ret = (-dt / math.log(rho)) if 0 < rho < 1 else (0.0 if rho == 0 else math.inf)
    else:
        a = float(np.max(ev.real))
        margin = -a
        ret = (1.0 / margin) if margin > 0 else math.inf
    osc = bool(np.any(np.abs(ev.imag) > 1e-9 * (1 + np.abs(ev.real))))
    return {"eigenvalues": ev, "margin": margin, "stable": margin > 0, "return_time": ret,
            "oscillatory": osc}


def equilibrium(f: Callable[[Array], Array], x0: Sequence[float], *, discrete: bool = False,
                iters: int = 60, tol: float = 1e-10) -> Tuple[Array, bool]:
    """Равновесие методом Ньютона с дроблением шага: f(x) = 0 (или f(x) = x)."""
    g = (lambda z: np.asarray(f(z)) - z) if discrete else (lambda z: np.asarray(f(z)))
    x = np.asarray(x0, float).copy()
    gx = g(x)
    for _ in range(iters):
        nrm = float(np.linalg.norm(gx))
        if nrm < tol:
            return x, True
        J = jacobian(g, x)
        try:
            dx = np.linalg.solve(J, -gx)
        except np.linalg.LinAlgError:
            dx = np.linalg.lstsq(J, -gx, rcond=None)[0]
        a = 1.0
        while a > 1e-6:
            xn = x + a * dx
            gn = g(xn)
            if np.all(np.isfinite(gn)) and np.linalg.norm(gn) < nrm:
                x, gx = xn, gn
                break
            a /= 2
        else:
            return x, False
    return x, float(np.linalg.norm(gx)) < tol * 1e3


def lyapunov_max(step: Callable[[Array], Array], x0: Sequence[float], *, steps: int = 2000,
                 burn: int = 200, dt: float = 1.0, seed: int = 0) -> float:
    """Старший показатель Ляпунова отображения ``step`` (метод Бенеттина), на единицу времени."""
    rng = np.random.default_rng(seed)
    x = np.asarray(x0, float).copy()
    v = rng.standard_normal(x.size)
    v /= np.linalg.norm(v)
    s = 0.0
    for i in range(burn + steps):
        v = jacobian(step, x) @ v
        nv = float(np.linalg.norm(v))
        if not np.isfinite(nv) or nv == 0:
            return math.nan
        v /= nv
        x = np.asarray(step(x), float)
        if i >= burn:
            s += math.log(nv)
    return s / (steps * dt)


def predictability_horizon(lyap: float, delta0: float, tolerance: float) -> float:
    """Время, за которое начальная неточность δ₀ дорастает до допуска: ln(tol/δ₀)/λ.
    При λ ≤ 0 система не разбегается — горизонт не ограничен этим механизмом."""
    if not np.isfinite(lyap) or lyap <= 0 or delta0 <= 0 or tolerance <= delta0:
        return math.inf
    return math.log(tolerance / delta0) / lyap


def kendall_tau(a: Sequence[float], b: Sequence[float]) -> float:
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = len(a)
    if n < 3:
        return 0.0
    s = np.sign(np.subtract.outer(a, a)) * np.sign(np.subtract.outer(b, b))
    return float(np.triu(s, 1).sum() / (n * (n - 1) / 2))


def early_warning(x: Sequence[float], window: Optional[int] = None,
                  step: Optional[int] = None) -> Dict[str, Any]:
    """Ранние признаки перелома («критическое замедление»): перед потерей устойчивости
    возмущения гаснут всё медленнее — растут дисперсия и автокорреляция с лагом 1.
    Обе меры считаются в скользящем окне после вычета линейного тренда; рост — τ Кендалла."""
    x = np.asarray(x, float).ravel()
    T = len(x)
    w = window or max(20, T // 4)
    s = step or max(1, w // 10)
    t = np.arange(w)
    var, ac1, pos = [], [], []
    for a in range(0, T - w + 1, s):
        seg = x[a:a + w]
        seg = seg - np.polyval(np.polyfit(t, seg, 1), t)
        ss = float(seg @ seg)
        var.append(ss / w)
        ac1.append(float(seg[:-1] @ seg[1:] / ss) if ss > 0 else 0.0)
        pos.append(a + w - 1)
    tv, ta = kendall_tau(pos, var), kendall_tau(pos, ac1)
    return {"index": pos, "variance": var, "ac1": ac1, "tau_variance": tv, "tau_ac1": ta,
            "warning": bool(tv > 0.5 and ta > 0.5)}


# ═══════════════════════════════════════════════════════════════════════════
# 4. Порт-гамильтонова форма: энергия, обмен, рассеяние
# ═══════════════════════════════════════════════════════════════════════════

def lyapunov_solve(A: Array, S: Array) -> Array:
    """Решение уравнения Ляпунова AᵀQ + QA = −S (через произведение Кронекера)."""
    n = A.shape[0]
    I = np.eye(n)
    K = np.kron(A.T, I) + np.kron(I, A.T)
    Q = np.linalg.solve(K, -np.asarray(S, float).ravel()).reshape(n, n)
    return (Q + Q.T) / 2


def port_hamiltonian(A: Array) -> Dict[str, Any]:
    """Разложение линейной системы ẋ = Ax в порт-гамильтонову форму ẋ = (J − R)·Q·x.

    Q ≻ 0 задаёт энергию H(x) = ½ xᵀQx, J = −Jᵀ — обмен без потерь между переменными,
    R ⪰ 0 — рассеяние: dH/dt = −(Qx)ᵀR(Qx) ≤ 0. Существует тогда и только тогда, когда
    A устойчива; иначе запасённой энергии, которая только убывает, у системы нет."""
    A = np.asarray(A, float)
    ev = np.linalg.eigvals(A)
    if np.max(ev.real) >= 0:
        return {"exists": False, "reason": "линеаризация неустойчива: max Re λ = "
                                           f"{float(np.max(ev.real)):.4g} ≥ 0 — убывающей энергии нет"}
    Q = lyapunov_solve(A, np.eye(A.shape[0]))
    if np.min(np.linalg.eigvalsh(Q)) <= 0:
        return {"exists": False, "reason": "Q не положительно определена (плохая обусловленность)"}
    M = A @ np.linalg.inv(Q)
    J, R = (M - M.T) / 2, -(M + M.T) / 2
    return {"exists": True, "Q": Q, "J": J, "R": R,
            "dissipation_rate": float(np.min(np.linalg.eigvalsh(R))),
            "exchange_strength": float(np.linalg.norm(J)),
            "residual": float(np.linalg.norm((J - R) @ Q - A))}


def energy(Q: Array, x: Array, x_eq: Optional[Array] = None) -> Array:
    """H(x) = ½ (x − x*)ᵀ Q (x − x*) для точки или траектории."""
    d = np.asarray(x, float) - (0.0 if x_eq is None else np.asarray(x_eq, float))
    return 0.5 * np.einsum("...i,ij,...j->...", d, Q, d)


# ═══════════════════════════════════════════════════════════════════════════
# 5. Топология состояния: устойчивые гомологии и многообразия
# ═══════════════════════════════════════════════════════════════════════════

def auto_tau(x: Sequence[float], max_lag: Optional[int] = None) -> int:
    """Лаг вложения: первый лаг, где автокорреляция падает ниже 1/e."""
    x = np.asarray(x, float) - np.mean(x)
    v = float(x @ x)
    if v == 0:
        return 1
    for lag in range(1, max_lag or max(2, len(x) // 4)):
        if float(x[:-lag] @ x[lag:]) / v < 1 / math.e:
            return lag
    return 1


def takens_embedding(x: Sequence[float], dim: int = 3, tau: Optional[int] = None) -> Array:
    """Вложение Такенса: точки (x_t, x_{t+τ}, …, x_{t+(dim−1)τ})."""
    x = np.asarray(x, float).ravel()
    tau = tau or auto_tau(x)
    n = len(x) - (dim - 1) * tau
    if n <= 0:
        raise ValueError("ряд короче вложения")
    return np.column_stack([x[i * tau:i * tau + n] for i in range(dim)])


def landmarks_maxmin(P: Array, k: int, seed: int = 0) -> Array:
    """k опорных точек жадно по правилу «самая далёкая от уже выбранных»."""
    P = np.asarray(P, float)
    idx = [int(np.random.default_rng(seed).integers(len(P)))]
    d = np.linalg.norm(P - P[idx[0]], axis=1)
    while len(idx) < min(k, len(P)):
        j = int(np.argmax(d))
        idx.append(j)
        d = np.minimum(d, np.linalg.norm(P - P[j], axis=1))
    return np.array(idx)


def persistent_homology(P: Array, *, max_points: int = 64, max_edge: Optional[float] = None,
                        seed: int = 0) -> Dict[str, Any]:
    """Устойчивые гомологии H0 и H1 облака точек (комплекс Вьеториса — Рипса).

    H0 — компоненты связности (рождение 0, гибель — длина склеивающего ребра);
    H1 — петли: рождение — ребро, замкнувшее цикл, гибель — треугольник, его заклеивший.
    Редукция граничной матрицы над Z₂; столбцы — битовые маски. Больше ``max_points``
    точек — берутся опорные (maxmin). ``max_edge`` по умолчанию — радиус охвата: дальше
    комплекс стягиваем и гомологий нет."""
    P = np.asarray(P, float)
    if len(P) > max_points:
        P = P[landmarks_maxmin(P, max_points, seed)]
    n = len(P)
    D = np.linalg.norm(P[:, None, :] - P[None, :, :], axis=2)
    if max_edge is None:
        max_edge = float(D.max(axis=1).min())
    iu, ju = np.triu_indices(n, 1)
    d = D[iu, ju]
    keep = d <= max_edge + 1e-12
    order = np.argsort(d[keep], kind="stable")
    ei, ej, el = iu[keep][order], ju[keep][order], d[keep][order]
    eidx = [[-1] * n for _ in range(n)]
    for k, (a, b) in enumerate(zip(ei.tolist(), ej.tolist())):
        eidx[a][b] = eidx[b][a] = k
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    h0: List[Tuple[float, float]] = []
    for k, (a, b) in enumerate(zip(ei.tolist(), ej.tolist())):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
            h0.append((0.0, float(el[k])))
    tris: List[Tuple[int, int]] = []
    for a in range(n):
        ra = eidx[a]
        for b in range(a + 1, n):
            e1 = ra[b]
            if e1 < 0:
                continue
            rb = eidx[b]
            for c in range(b + 1, n):
                e2, e3 = ra[c], rb[c]
                if e2 >= 0 and e3 >= 0:
                    tris.append((max(e1, e2, e3), (1 << e1) | (1 << e2) | (1 << e3)))
    tris.sort(key=lambda t: t[0])
    pivot: Dict[int, int] = {}
    h1: List[Tuple[float, float]] = []
    for top, col in tris:
        while col:
            low = col.bit_length() - 1
            p = pivot.get(low)
            if p is None:
                pivot[low] = col
                if el[top] > el[low]:
                    h1.append((float(el[low]), float(el[top])))
                break
            col ^= p
    return {"H0": h0, "H1": h1, "n_points": n, "max_edge": max_edge,
            "diameter": float(D.max()), "triangles": len(tris)}


def persistence_summary(diagram: Sequence[Tuple[float, float]]) -> Dict[str, float]:
    life = np.array([d - b for b, d in diagram], float)
    if not len(life) or life.sum() <= 0:
        return {"count": 0, "max": 0.0, "total": 0.0, "entropy": 0.0}
    p = life / life.sum()
    return {"count": int(len(life)), "max": float(life.max()), "total": float(life.sum()),
            "entropy": float(-(p * np.log(p)).sum())}


def diagram_distance(d1: Sequence[Tuple[float, float]], d2: Sequence[Tuple[float, float]]) -> float:
    """Расстояние между диаграммами по упорядоченным временам жизни (L1). Это нижняя
    оценка расстояния Вассерштейна между диаграммами: совпали времена жизни — петли
    могли сдвинуться, но их число и «толщина» те же."""
    a = sorted((d - b for b, d in d1), reverse=True)
    b = sorted((d - bb for bb, d in d2), reverse=True)
    k = max(len(a), len(b))
    a += [0.0] * (k - len(a))
    b += [0.0] * (k - len(b))
    return float(sum(abs(x - y) for x, y in zip(a, b)))


def topological_shift(x: Sequence[float], window: int, step: Optional[int] = None, *,
                      dim: int = 3, tau: Optional[int] = None, max_points: int = 40) -> Dict[str, Any]:
    """Структурный сдвиг ряда: в каждом окне строится вложение Такенса и диаграмма H1,
    соседние окна сравниваются. Всплеск расстояния = сменилась форма аттрактора
    (например, цикл появился или пропал), а не просто уровень ряда."""
    x = np.asarray(x, float).ravel()
    step = step or max(1, window // 2)
    tau = tau or auto_tau(x)
    pos, mx, dist = [], [], []
    prev = None
    for a in range(0, len(x) - window + 1, step):
        seg = x[a:a + window]
        sd = seg.std() or 1.0
        ph = persistent_homology(takens_embedding((seg - seg.mean()) / sd, dim, tau),
                                 max_points=max_points)
        mx.append(persistence_summary(ph["H1"])["max"] / (ph["diameter"] or 1.0))
        dist.append(0.0 if prev is None else diagram_distance(prev, ph["H1"]))
        prev = ph["H1"]
        pos.append(a + window - 1)
    d = np.array(dist[1:]) if len(dist) > 1 else np.zeros(0)
    thr = float(np.median(d) + 3 * 1.4826 * np.median(np.abs(d - np.median(d)))) if len(d) else 0.0
    flags = [bool(i > 0 and dist[i] > thr and dist[i] > 0) for i in range(len(dist))]
    return {"index": pos, "h1_max_rel": mx, "distance": dist, "threshold": thr, "shift": flags}


def diffusion_map(P: Array, n_components: int = 3, eps: Optional[float] = None,
                  alpha: float = 1.0) -> Tuple[Array, Array]:
    """Диффузионные карты: координаты многообразия, на котором лежит облако состояний.
    Возвращает (собственные числа, координаты [N, n_components])."""
    P = np.asarray(P, float)
    D2 = ((P[:, None, :] - P[None, :, :]) ** 2).sum(axis=2)
    eps = eps or float(np.median(D2[D2 > 0])) if np.any(D2 > 0) else 1.0
    K = np.exp(-D2 / eps)
    q = K.sum(axis=1)
    K = K / np.outer(q ** alpha, q ** alpha)
    dd = K.sum(axis=1)
    S = K / np.sqrt(np.outer(dd, dd))
    w, V = np.linalg.eigh((S + S.T) / 2)
    idx = np.argsort(-w)
    w, V = w[idx], V[:, idx]
    psi = V / V[:, [0]]
    return w[1:n_components + 1], psi[:, 1:n_components + 1] * w[1:n_components + 1]


def intrinsic_dimension(P: Array) -> float:
    """Внутренняя размерность по двум ближайшим соседям (TwoNN): d = N / Σ ln(r₂/r₁)."""
    P = np.asarray(P, float)
    D = np.linalg.norm(P[:, None, :] - P[None, :, :], axis=2)
    np.fill_diagonal(D, np.inf)
    r = np.sort(D, axis=1)[:, :2]
    ok = (r[:, 0] > 0) & np.isfinite(r[:, 1])
    s = float(np.log(r[ok, 1] / r[ok, 0]).sum())
    return float(ok.sum() / s) if s > 0 else math.nan


# ═══════════════════════════════════════════════════════════════════════════
# 6. Оптимальное управление: LQR, iLQR, MPC, сценарии
# ═══════════════════════════════════════════════════════════════════════════

def lqr_gains(A: Array, B: Array, Q: Array, R: Array, Qf: Optional[Array] = None,
              horizon: int = 20) -> Tuple[List[Array], Array]:
    """Конечногоризонтный LQR: обратная рекурсия Риккати. u_t = −K_t·x_t."""
    P = Q.copy() if Qf is None else Qf.copy()
    Ks: List[Array] = []
    for _ in range(horizon):
        K = np.linalg.solve(R + B.T @ P @ B, B.T @ P @ A)
        P = Q + A.T @ P @ (A - B @ K)
        P = (P + P.T) / 2
        Ks.append(K)
    return Ks[::-1], P


def mpc_linear(A: Array, B: Array, Q: Array, R: Array, x0: Sequence[float], steps: int, *,
               horizon: int = 20, Qf: Optional[Array] = None, u_min: Any = None, u_max: Any = None,
               noise_sd: Any = 0.0, seed: int = 0) -> Dict[str, Array]:
    """MPC для линейной модели x⁺ = Ax + Bu в отклонениях от цели: на каждом шаге решается
    задача на ``horizon`` шагов вперёд и применяется только первое управление."""
    K0 = lqr_gains(A, B, Q, R, Qf, horizon)[0][0]
    rng = np.random.default_rng(seed)
    x = np.asarray(x0, float).copy()
    X, Us, cost = [x.copy()], [], 0.0
    for _ in range(steps):
        u = -K0 @ x
        if u_min is not None or u_max is not None:
            u = np.clip(u, u_min, u_max)
        cost += float(x @ Q @ x + u @ R @ u)
        x = A @ x + B @ u + np.asarray(noise_sd) * rng.standard_normal(x.size)
        X.append(x.copy())
        Us.append(u)
    return {"X": np.array(X), "U": np.array(Us), "cost": cost, "K": K0}


def ilqr(step: Callable[[Array, Array], Array], x0: Sequence[float], U0: Array, Q: Array, R: Array,
         Qf: Array, *, x_ref: Any = None, u_min: Any = None, u_max: Any = None, iters: int = 60,
         tol: float = 1e-7, reg: float = 1e-6) -> Dict[str, Any]:
    """Итеративный LQR для нелинейной модели x⁺ = step(x, u) с квадратичной ценой
    Σ (x−x_ref)ᵀQ(x−x_ref) + uᵀRu + терминальная Qf. Якобианы модели — разностями,
    ограничения на управление — проекцией в прямом проходе."""
    x0 = np.asarray(x0, float)
    U = np.array(U0, float)
    N, m = U.shape
    n = x0.size
    xr = np.zeros((N + 1, n)) + (0.0 if x_ref is None else np.asarray(x_ref, float))
    clip = (lambda u: np.clip(u, u_min, u_max)) if (u_min is not None or u_max is not None) else (lambda u: u)

    def rollout(Uc: Array) -> Array:
        X = np.empty((N + 1, n))
        X[0] = x0
        for t in range(N):
            X[t + 1] = step(X[t], Uc[t])
        return X

    def total(X: Array, Uc: Array) -> float:
        dx = X - xr
        return float(np.einsum("ti,ij,tj->", dx[:-1], Q, dx[:-1]) + np.einsum("ti,ij,tj->", Uc, R, Uc)
                     + dx[-1] @ Qf @ dx[-1])

    U = clip(U)
    X = rollout(U)
    J = total(X, U)
    it_done = 0
    for it in range(iters):
        it_done = it + 1
        Vx, Vxx = 2 * Qf @ (X[N] - xr[N]), 2 * Qf
        k, K = np.zeros((N, m)), np.zeros((N, m, n))
        for t in range(N - 1, -1, -1):
            fx = jacobian(lambda z: step(z, U[t]), X[t])
            fu = jacobian(lambda w: step(X[t], w), U[t])
            Qx = 2 * Q @ (X[t] - xr[t]) + fx.T @ Vx
            Qu = 2 * R @ U[t] + fu.T @ Vx
            Qxx = 2 * Q + fx.T @ Vxx @ fx
            Quu = 2 * R + fu.T @ Vxx @ fu + reg * np.eye(m)
            Qux = fu.T @ Vxx @ fx
            k[t] = -np.linalg.solve(Quu, Qu)
            K[t] = -np.linalg.solve(Quu, Qux)
            Vx = Qx + K[t].T @ Quu @ k[t] + K[t].T @ Qu + Qux.T @ k[t]
            Vxx = Qxx + K[t].T @ Quu @ K[t] + K[t].T @ Qux + Qux.T @ K[t]
            Vxx = (Vxx + Vxx.T) / 2
        accepted = False
        for a in (1.0, 0.5, 0.25, 0.1, 0.05, 0.01):
            Xn, Un = np.empty_like(X), np.empty_like(U)
            Xn[0] = x0
            for t in range(N):
                Un[t] = clip(U[t] + a * k[t] + K[t] @ (Xn[t] - X[t]))
                Xn[t + 1] = step(Xn[t], Un[t])
            Jn = total(Xn, Un)
            if np.isfinite(Jn) and Jn < J:
                gain = (J - Jn) / max(1.0, abs(J))
                X, U, J, accepted = Xn, Un, Jn, True
                break
        if not accepted:
            reg *= 10
            if reg > 1e6:
                break
            continue
        if gain < tol:
            break
    return {"X": X, "U": U, "cost": J, "iterations": it_done}


def mpc_nonlinear(step: Callable[[Array, Array], Array], x0: Sequence[float], n_inputs: int, Q: Array,
                  R: Array, Qf: Array, *, steps: int, horizon: int = 15, x_ref: Any = None,
                  u_min: Any = None, u_max: Any = None, plant: Optional[Callable] = None,
                  noise_sd: Any = 0.0, seed: int = 0, ilqr_iters: int = 15) -> Dict[str, Array]:
    """Нелинейный MPC: на каждом шаге iLQR на ``horizon`` шагов из текущего состояния
    (с тёплым стартом), применяется первое управление. ``plant`` — «настоящая» система,
    если она отличается от модели ``step``."""
    rng = np.random.default_rng(seed)
    plant = plant or step
    x = np.asarray(x0, float).copy()
    U = np.zeros((horizon, n_inputs))
    X, Us = [x.copy()], []
    for _ in range(steps):
        sol = ilqr(step, x, U, Q, R, Qf, x_ref=x_ref, u_min=u_min, u_max=u_max, iters=ilqr_iters)
        u = sol["U"][0]
        x = np.asarray(plant(x, u), float) + np.asarray(noise_sd) * rng.standard_normal(x.size)
        X.append(x.copy())
        Us.append(u)
        U = np.vstack([sol["U"][1:], sol["U"][-1:]])
    return {"X": np.array(X), "U": np.array(Us)}


def closed_loop_scenarios(policy: Callable[[Array, int], Array], plant: Callable[[Array, Array], Array],
                          x0: Sequence[float], steps: int, *, n_scenarios: int = 200, noise_sd: Any = 0.0,
                          violates: Optional[Callable[[Array, Array], bool]] = None,
                          stage_cost: Optional[Callable[[Array, Array], float]] = None,
                          delta: float = 0.05, seed: int = 0) -> Dict[str, Any]:
    """Замкнутый контур под случайными возмущениями: полосы состояния, распределение цены
    и вероятность нарушения ограничений с ГРАНИЦЕЙ ХЁФДИНГА:
    P(нарушение) ≤ p̂ + √(ln(1/δ) / 2N) с доверием 1 − δ (внутри модели возмущений)."""
    rng = np.random.default_rng(seed)
    x0 = np.asarray(x0, float)
    Xs = np.empty((n_scenarios, steps + 1, x0.size))
    costs, bad = np.zeros(n_scenarios), 0
    for s in range(n_scenarios):
        x, viol = x0.copy(), False
        Xs[s, 0] = x
        for t in range(steps):
            u = np.asarray(policy(x, t), float)
            if stage_cost:
                costs[s] += stage_cost(x, u)
            if violates and violates(x, u):
                viol = True
            x = np.asarray(plant(x, u), float) + np.asarray(noise_sd) * rng.standard_normal(x.size)
            Xs[s, t + 1] = x
        bad += viol
    p_hat = bad / n_scenarios
    return {"q05": np.quantile(Xs, 0.05, axis=0), "q50": np.quantile(Xs, 0.5, axis=0),
            "q95": np.quantile(Xs, 0.95, axis=0), "cost_mean": float(costs.mean()),
            "cost_q95": float(np.quantile(costs, 0.95)), "violation_rate": p_hat,
            "violation_upper_bound": min(1.0, p_hat + math.sqrt(math.log(1 / delta) / (2 * n_scenarios))),
            "confidence": 1 - delta, "n_scenarios": n_scenarios}


# ═══════════════════════════════════════════════════════════════════════════
# 7. Теория информации
# ═══════════════════════════════════════════════════════════════════════════

def _symbolize(x: Array, bins: int) -> Array:
    x = np.asarray(x, float)
    edges = np.quantile(x, np.linspace(0, 1, bins + 1)[1:-1])
    return np.searchsorted(edges, x, side="right").astype(np.int64)


def _te_symbols(xs: Array, ys: Array, bins: int, lag: int) -> float:
    y1, y0, x0 = ys[lag:], ys[:-lag], xs[:-lag]
    p = np.bincount(y1 * bins * bins + y0 * bins + x0, minlength=bins ** 3).reshape(bins, bins, bins)
    p = p / p.sum()
    p_y0x0, p_y1y0, p_y0 = p.sum(axis=0), p.sum(axis=2), p.sum(axis=(0, 2))
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = p * p_y0[None, :, None] / (p_y0x0[None, :, :] * p_y1y0[:, :, None])
        terms = np.where(p > 0, p * np.log2(ratio), 0.0)
    return float(terms.sum())


def transfer_entropy(x: Sequence[float], y: Sequence[float], *, bins: int = 3, lag: int = 1,
                     surrogates: int = 200, seed: int = 0) -> Dict[str, float]:
    """Перенос энтропии X → Y (в битах): насколько прошлое X уменьшает неопределённость
    будущего Y сверх собственного прошлого Y.

    T = Σ p(y⁺, y, x) · log₂[ p(y⁺ | y, x) / p(y⁺ | y) ], ряды разбиты на ``bins`` квантилей.
    Значимость — по суррогатам (циклический сдвиг X рвёт связь, но хранит его динамику);
    «эффективный» перенос = T − среднее по суррогатам (поправка на конечную выборку)."""
    xs, ys = _symbolize(x, bins), _symbolize(y, bins)
    te = _te_symbols(xs, ys, bins, lag)
    rng = np.random.default_rng(seed)
    n = len(xs)
    lo = max(lag + 1, n // 10)
    sur = np.array([_te_symbols(np.roll(xs, int(rng.integers(lo, max(lo + 1, n - lo)))), ys, bins, lag)
                    for _ in range(surrogates)]) if surrogates else np.zeros(0)
    if not len(sur):
        return {"te": te, "effective": te, "p_value": math.nan, "z": math.nan}
    sd = float(sur.std())
    return {"te": te, "effective": te - float(sur.mean()),
            "p_value": float((1 + (sur >= te).sum()) / (1 + len(sur))),
            "z": (te - float(sur.mean())) / sd if sd > 0 else math.inf}


def information_flow(X: Array, names: Optional[Sequence[str]] = None, **kw: Any) -> Dict[str, Any]:
    """Матрица переноса энтропии между всеми парами столбцов и значимые направленные связи."""
    X = np.asarray(X, float)
    n = X.shape[1]
    nm = list(names) if names else [f"x{i}" for i in range(n)]
    M, links = np.zeros((n, n)), []
    for i in range(n):
        for j in range(n):
            if i != j:
                r = transfer_entropy(X[:, i], X[:, j], **kw)
                M[i, j] = max(0.0, r["effective"])
                if r["p_value"] < 0.05:
                    links.append({"from": nm[i], "to": nm[j], "bits": round(r["effective"], 4),
                                  "p_value": round(r["p_value"], 4)})
    links.sort(key=lambda d: -d["bits"])
    return {"matrix": M, "links": links, "net_out": dict(zip(nm, (M.sum(axis=1) - M.sum(axis=0)).round(4)))}


def sample_entropy(x: Sequence[float], m: int = 2, r: Optional[float] = None) -> float:
    """Выборочная энтропия SampEn(m, r) = −ln(A/B): A, B — число пар шаблонов длины m+1 и m
    на расстоянии Чебышёва ≤ r. Меньше — ряд регулярнее и предсказуемее."""
    x = np.asarray(x, float).ravel()
    N = len(x)
    if N < m + 3:
        return math.nan
    r = 0.2 * float(x.std()) if r is None else r
    if r <= 0:
        return 0.0

    def count(mm: int) -> int:
        emb = np.lib.stride_tricks.sliding_window_view(x, mm)[:N - m]
        c = 0
        for i in range(0, len(emb), 512):
            c += int((np.abs(emb[i:i + 512, None, :] - emb[None, :, :]).max(axis=2) <= r).sum())
        return c - len(emb)

    B, A = count(m), count(m + 1)
    return -math.log(A / B) if A > 0 and B > 0 else math.inf


def multiscale_entropy(x: Sequence[float], scales: Sequence[int] = range(1, 9), m: int = 2,
                       r_factor: float = 0.15) -> Dict[int, float]:
    """Многомасштабная энтропия (Коста): ряд усредняется блоками длины s, на каждом
    масштабе — SampEn с порогом от разброса ИСХОДНОГО ряда. Шум теряет энтропию с
    масштабом, сложная динамика её держит."""
    x = np.asarray(x, float).ravel()
    r = r_factor * float(x.std())
    out: Dict[int, float] = {}
    for s in scales:
        k = len(x) // s
        if k < 10 * (m + 1):
            break
        out[int(s)] = sample_entropy(x[:k * s].reshape(k, s).mean(axis=1), m, r)
    return out


def maxent_distribution(F: Array, targets: Sequence[float], *, iters: int = 200,
                        tol: float = 1e-10) -> Dict[str, Any]:
    """Распределение максимума энтропии на конечном носителе при E[F] = targets:
    p_i ∝ exp(λ·F_i). Ньютон по двойственной задаче. Это наименее предвзятое
    распределение, согласное с известными моментами, — и ни с чем сверх них."""
    F = np.atleast_2d(np.asarray(F, float))
    if F.shape[0] == 1:
        F = F.T
    t = np.atleast_1d(np.asarray(targets, float))
    lam = np.zeros(F.shape[1])

    def dist(l: Array) -> Tuple[Array, float]:
        a = F @ l
        mx = a.max()
        e = np.exp(a - mx)
        return e / e.sum(), mx + math.log(e.sum()) - float(l @ t)

    p, obj = dist(lam)
    ok = False
    for _ in range(iters):
        mu = p @ F
        g = mu - t
        if np.max(np.abs(g)) < tol:
            ok = True
            break
        H = (F * p[:, None]).T @ F - np.outer(mu, mu)
        d = np.linalg.lstsq(H + 1e-12 * np.eye(len(lam)), -g, rcond=None)[0]
        a = 1.0
        while a > 1e-8:
            p2, obj2 = dist(lam + a * d)
            if obj2 <= obj:
                lam, p, obj = lam + a * d, p2, obj2
                break
            a /= 2
        else:
            break
    nz = p[p > 0]
    return {"p": p, "lambda": lam, "entropy": float(-(nz * np.log(nz)).sum()), "converged": ok}


# ═══════════════════════════════════════════════════════════════════════════
# 8. Прогноз с полосами
# ═══════════════════════════════════════════════════════════════════════════

def forecast(vf: VectorField, x0: Sequence[float], steps: int, *, n_ensemble: int = 300,
             U: Optional[Array] = None, process_noise: bool = True, seed: int = 0,
             quantiles: Sequence[float] = (0.05, 0.5, 0.95),
             return_ensemble: bool = False) -> Dict[str, Any]:
    """Ансамблевый прогноз из x0: каждый член получает свои коэффициенты (из их оценённой
    ковариации) и свой шум — в полосы попадает и неопределённость модели, а не только шум."""
    rng = np.random.default_rng(seed)
    E, n = n_ensemble, vf.n_state
    C = vf.sample_coefs(rng, E)
    X = np.tile(np.asarray(x0, float), (E, 1))
    out = np.empty((steps + 1, E, n))
    out[0] = X
    sd = np.zeros(n) if (not process_noise or vf.resid_sd is None) else vf.resid_sd
    sd = sd if vf.discrete else sd * vf.dt

    def F(Xb: Array, u: Optional[Array]) -> Array:
        return np.einsum("et,etn->en", library(vf._z(Xb, u), vf.terms), C)

    with np.errstate(over="ignore", invalid="ignore"):
        for t in range(steps):
            u = None if U is None else U[t]
            if vf.discrete:
                X = F(X, u)
            else:
                h = vf.dt
                k1 = F(X, u)
                k2 = F(X + h / 2 * k1, u)
                k3 = F(X + h / 2 * k2, u)
                k4 = F(X + h * k3, u)
                X = X + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
            X = X + sd * rng.standard_normal((E, n))
            X = np.clip(np.nan_to_num(X, nan=_BIG, posinf=_BIG, neginf=-_BIG), -_BIG, _BIG)
            out[t + 1] = X
    lim = 50.0 * (vf.x_abs_max if vf.x_abs_max is not None else np.abs(out[0]).max(axis=0) + 1.0) + 1e-9
    diverged = float((np.abs(out) > lim).any(axis=(0, 2)).mean())
    res = {"quantiles": {float(q): np.quantile(out, q, axis=1) for q in quantiles},
           "diverged_share": diverged, "n_ensemble": E,
           "reliable": diverged <= 0.05}
    if return_ensemble:
        res["ensemble"] = out                             # [steps+1, E, n] — сырые траектории
    return res


def conformal_halfwidth(X: Array, dt: float, horizon: int, *, alpha: float = 0.2, origins: int = 12,
                        min_train: Optional[int] = None, **ident_kw: Any) -> Dict[str, Any]:
    """Конформная полуширина по скользящему началу ВНУТРИ окна: для нескольких точек
    начала поле оценивается только по данным до неё, прогноз сверяется с фактом, и
    полуширина берётся как порядковая статистика ⌈(k+1)(1−α)⌉ модулей ошибок.
    Покрытие ≥ 1−α гарантировано при обмениваемости ошибок; смена режима её ломает."""
    X = np.asarray(X, float)
    T = len(X)
    min_train = min_train or max(T // 2, 30)
    last = T - horizon - 1
    if last <= min_train:
        return {"halfwidth": None, "k": 0, "reason": "окно короче, чем обучение + горизонт"}
    errs = []
    for o in np.unique(np.linspace(min_train, last, origins).astype(int)):
        try:
            vf = identify_dynamics(X[:o + 1], dt, **ident_kw)
            errs.append(np.abs(vf.rollout(X[o], horizon)[1:] - X[o + 1:o + 1 + horizon]))
        except (ValueError, np.linalg.LinAlgError):
            continue
    k = len(errs)
    if k < 3:
        return {"halfwidth": None, "k": k, "reason": "меньше трёх точек начала"}
    Es = np.sort(np.array(errs), axis=0)
    kq = math.ceil((k + 1) * (1 - alpha))
    return {"halfwidth": Es[min(kq, k) - 1], "k": k, "alpha": alpha, "saturated": kq > k}


# ═══════════════════════════════════════════════════════════════════════════
# 9. Один вызов: всё о текущем состоянии системы
# ═══════════════════════════════════════════════════════════════════════════

def analyze_state(X: Array, dt: float = 1.0, names: Optional[Sequence[str]] = None, *,
                  horizon: Optional[int] = None, degree: int = 2, seed: int = 0) -> Dict[str, Any]:
    """Полный разбор по окну наблюдений X [T, n] без подсказок человека.

    Порядок: стандартизация → выбор «непрерывное / дискретное» ЗАМЕРОМ на хвосте окна →
    уравнения → равновесие и устойчивость → показатель Ляпунова и горизонт предсказуемости →
    ранние признаки перелома → энергия (порт-гамильтонова форма) → потоки информации →
    топология → прогноз с полосами. Блок, который посчитать нельзя, возвращает причину."""
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    T, n = X.shape
    nm = list(names) if names else [f"x{i}" for i in range(n)]
    mu, sd = X.mean(axis=0), X.std(axis=0)
    sd[sd == 0] = 1.0
    Z = (X - mu) / sd
    horizon = horizon or max(5, T // 10)
    res: Dict[str, Any] = {"status": STATUS, "n_obs": T, "variables": nm}

    cut = max(int(T * 0.8), T - 4 * horizon)
    scores: Dict[bool, float] = {}
    for disc in (False, True):
        try:
            v = identify_dynamics(Z[:cut], dt, degree=degree, discrete=disc, names=nm)
            h = min(horizon, T - cut - 1)
            scores[disc] = float(np.mean(np.abs(v.rollout(Z[cut - 1], h)[1:] - Z[cut:cut + h])))
        except (ValueError, np.linalg.LinAlgError):
            continue
    if not scores:
        res["error"] = "окно слишком короткое для опознания уравнений"
        return res
    disc = min(scores, key=lambda k: scores[k])
    vf = identify_dynamics(Z, dt, degree=degree, discrete=disc, names=nm)
    res["model"] = {"kind": "отображение x[t+1] = F(x[t])" if disc else "поле dx/dt = f(x)",
                    "equations": vf.equations(), "r2": vf.r2.round(4).tolist(),
                    "holdout_error": {("discrete" if k else "continuous"): round(v, 5) for k, v in scores.items()},
                    "units": "стандартизованные (z) переменные"}

    fun = (lambda z: vf.f(z))
    x_now = Z[-1]
    xe, found = equilibrium(fun, x_now, discrete=disc)
    if not found or np.any(np.abs(xe) > 10):
        xe, found = Z.mean(axis=0), False
    st = stability(fun, xe, discrete=disc, dt=dt)
    res["stability"] = {"equilibrium": (xe * sd + mu).tolist(), "equilibrium_found": bool(found),
                        "margin": st["margin"], "stable": bool(st["stable"]),
                        "return_time": st["return_time"], "oscillatory": st["oscillatory"],
                        "eigenvalues": [complex(e) for e in st["eigenvalues"]]}

    lyap = lyapunov_max(vf.step, x_now, steps=min(1500, 20 * T), burn=50, dt=dt, seed=seed)
    d0 = float(np.mean(vf.resid_sd)) * (1.0 if disc else dt) or 1e-3
    res["predictability"] = {"lyapunov_max": lyap,
                             "horizon_time": predictability_horizon(lyap, d0, 1.0),
                             "note": "время, за которое ошибка шага дорастает до одного стандартного отклонения"}

    res["early_warning"] = {nm[j]: {k: v for k, v in early_warning(Z[:, j]).items()
                                    if k in ("tau_variance", "tau_ac1", "warning")} for j in range(n)}

    A = jacobian(fun, xe)
    A = (A - np.eye(n)) / dt if disc else A
    ph = port_hamiltonian(A)
    if ph["exists"]:
        H = energy(ph["Q"], Z, xe)
        res["energy"] = {"exists": True, "now": float(H[-1]), "window_max": float(H.max()),
                         "dissipation_rate": ph["dissipation_rate"],
                         "exchange_strength": ph["exchange_strength"]}
    else:
        res["energy"] = {"exists": False, "reason": ph["reason"]}

    if n > 1 and T >= 60:
        fl = information_flow(Z, nm, surrogates=100, seed=seed)
        res["information_flow"] = {"links": fl["links"][:10], "net_out": fl["net_out"]}

    try:
        cloud = Z if n >= 2 else takens_embedding(Z[:, 0], 3)
        ph1 = persistent_homology(cloud, max_points=48, seed=seed)
        s1 = persistence_summary(ph1["H1"])
        res["topology"] = {"h1_count": s1["count"], "h1_max_rel": s1["max"] / (ph1["diameter"] or 1.0),
                           "intrinsic_dimension": intrinsic_dimension(cloud[landmarks_maxmin(cloud, 200, seed)]),
                           "loop": bool(s1["max"] / (ph1["diameter"] or 1.0) > 0.25)}
    except (ValueError, np.linalg.LinAlgError) as e:
        res["topology"] = {"error": str(e)}

    fc = forecast(vf, x_now, horizon, seed=seed)
    conf = conformal_halfwidth(Z, dt, horizon, degree=degree, discrete=disc)
    out_fc: Dict[str, Any] = {"t": (np.arange(horizon + 1) * dt).tolist(), "reliable": fc["reliable"],
                              "diverged_share": fc["diverged_share"]}
    for q, arr in fc["quantiles"].items():
        out_fc[f"q{int(round(q * 100)):02d}"] = (arr * sd + mu).tolist()
    if conf.get("halfwidth") is not None:
        out_fc["conformal_halfwidth"] = (conf["halfwidth"] * sd).tolist()
        out_fc["conformal_k"] = conf["k"]
    else:
        out_fc["conformal_reason"] = conf.get("reason")
    res["forecast"] = out_fc
    return res


__all__ = [
    "STATUS", "rk4", "rk45", "leapfrog", "implicit_midpoint", "constrained_step", "library_terms",
    "library", "VectorField", "identify_dynamics", "jacobian", "stability", "equilibrium",
    "lyapunov_max", "predictability_horizon", "kendall_tau", "early_warning", "lyapunov_solve",
    "port_hamiltonian", "energy", "auto_tau", "takens_embedding", "landmarks_maxmin",
    "persistent_homology", "persistence_summary", "diagram_distance", "topological_shift",
    "diffusion_map", "intrinsic_dimension", "lqr_gains", "mpc_linear", "ilqr", "mpc_nonlinear",
    "closed_loop_scenarios", "transfer_entropy", "information_flow", "sample_entropy",
    "multiscale_entropy", "maxent_distribution", "forecast", "conformal_halfwidth", "analyze_state",
]
