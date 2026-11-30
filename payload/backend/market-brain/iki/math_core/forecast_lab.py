# -*- coding: utf-8 -*-
"""Прогноз, который можно проверить: усвоение данных, правильные оценки, слепая проверка.

ЗАЧЕМ (ТЗ владельца 12.11.2026). Он просит «прогноз, сбывающийся на 99%». Честный ответ:
такого числа не существует ни у кого, и обещать его — врать. Но существует другое, и оно
дороже: **измеренная** сбываемость и **калибровка** — когда система говорит «70%» ровно в тех
случаях, где из ста таких раз сбывается около семидесяти. Этот модуль добавляет к динамике
вперёд (:mod:`~iki.math_core.forward_dynamics`) три недостающих слоя.

1. **Усвоение данных (байесовские фильтры).** Прогноз не замирает в момент запуска: по мере
   поступления новых замеров оценка состояния обновляется по теореме Байеса.

   * :class:`KalmanFilter` — линейно-гауссова модель: оптимальная оценка в замкнутом виде,
     плюс сглаживание Раух — Тунг — Штрибеля (взгляд назад по всему окну) и логарифм
     правдоподобия модели (для сравнения моделей).
   * :func:`unscented_filter` — нелинейная модель через безароматное преобразование
     (сигма-точки ван дер Мерве): среднее и ковариация проводятся через ЛЮБОЕ отображение
     шага без линеаризации руками.
   * :func:`particle_filter` — произвольные шум и нелинейность: взвешенный ансамбль частиц,
     систематическая передискретизация по эффективному размеру выборки (ESS).

2. **Правильные оценки (строго, не на глаз).** «Правильная» оценка (proper scoring rule) —
   та, которую нельзя улучшить, подвирая о своей уверенности; она поощряет честную
   вероятность. :func:`crps_ensemble` (непрерывный аналог абсолютной ошибки для
   распределения), :func:`brier` с разложением Мёрфи на надёжность/разрешение/
   неопределённость, :func:`pit_values` и :func:`ks_uniform` (проверка калибровки),
   :func:`interval_coverage`/:func:`sharpness`, :func:`skill_score` против опорного прогноза.

3. **Слепая проверка (:func:`rolling_backtest`, :func:`blind_validation`).** Скользящее
   начало: прячем всё после момента t, строим прогноз ТОЛЬКО по прошлому до t, затем
   сравниваем с тем, что реально случилось. Сравнение с наивными опорными прогнозами
   (последнее значение; случайное блуждание) — потому что прогноз, не бьющий «оставить как
   есть», бесполезен, как бы ни была красива его математика.

ГРАНИЦЫ, НАЗВАННЫЕ ПРЯМО.

* «99%» недостижимо; достижима измеренная доля попаданий с доверительным интервалом и
  честная калибровка. Высокий CRPS-навык и покрытие, близкое к номиналу, — вот что
  заменяет обещание.
* Все оценки считаются на доступной истории и верны при обмениваемости ошибок; смена режима
  (которую модуль умеет замечать — :func:`~iki.math_core.forward_dynamics.early_warning`)
  эту предпосылку ломает, и тогда полосам верить нельзя — это сообщается, не замалчивается.
* Фильтр усваивает данные, но не превращает плохую модель в хорошую: если модель неверна,
  честная калибровка покажет это широкими полосами, а не ложной уверенностью.

Только numpy (правило зависимостей Атласа). scipy — лишь судья в тестах.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .forward_dynamics import forecast as _ensemble_forecast
from .forward_dynamics import identify_dynamics

Array = np.ndarray
_LOG2PI = math.log(2 * math.pi)


# ═══════════════════════════════════════════════════════════════════════════
# 1. Усвоение данных: байесовские фильтры
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class FilterResult:
    """След фильтра по окну. ``mean``/``cov`` — отфильтрованная оценка (онлайн, только прошлое);
    ``pred_mean``/``pred_cov`` — одношаговый прогноз ДО замера (на нём считается качество);
    ``loglik`` — логарифм правдоподобия окна при этой модели."""
    mean: Array
    cov: Array
    pred_mean: Array
    pred_cov: Array
    loglik: float
    ess: Optional[Array] = None

    def band(self, z: float = 1.959963984540054) -> Tuple[Array, Array]:
        """Полосы ±z·σ по отфильтрованной оценке (z=1.96 → ≈95%)."""
        sd = np.sqrt(np.clip(np.einsum("tii->ti", self.cov), 0, None))
        return self.mean - z * sd, self.mean + z * sd


def _as2d(M: Any, n: int) -> Array:
    M = np.asarray(M, float)
    return M if M.ndim == 2 else np.eye(n) * M


class KalmanFilter:
    """Линейно-гауссова модель пространства состояний.

    x_t = F x_{t-1} + B u_t + w,  w ~ N(0, Q)   (переход)
    z_t = H x_t + v,              v ~ N(0, R)   (замер)

    Оптимальная (минимум среднеквадратичной ошибки) оценка среди всех оценок, если модель
    линейна и шумы гауссовы; при негауссовых — лучшая среди линейных."""

    def __init__(self, F: Array, H: Array, Q: Any, R: Any, B: Optional[Array] = None):
        self.F = np.asarray(F, float)
        self.H = np.atleast_2d(np.asarray(H, float))
        self.n = self.F.shape[0]
        self.m = self.H.shape[0]
        self.Q = _as2d(Q, self.n)
        self.R = _as2d(R, self.m)
        self.B = None if B is None else np.asarray(B, float)

    def filter(self, Z: Array, x0: Sequence[float], P0: Any, U: Optional[Array] = None) -> FilterResult:
        Z = np.atleast_2d(np.asarray(Z, float))
        if Z.shape[1] != self.m:
            Z = Z.T
        T = len(Z)
        x = np.asarray(x0, float).copy()
        P = _as2d(P0, self.n)
        xf, Pf = np.empty((T, self.n)), np.empty((T, self.n, self.n))
        xp, Pp = np.empty((T, self.n)), np.empty((T, self.n, self.n))
        ll = 0.0
        I = np.eye(self.n)
        for t in range(T):
            x = self.F @ x + (self.B @ U[t] if self.B is not None and U is not None else 0.0)
            P = self.F @ P @ self.F.T + self.Q
            P = (P + P.T) / 2
            xp[t], Pp[t] = x, P
            z = Z[t]
            mask = np.isfinite(z)
            if mask.any():                                # пропуски в замере допускаются
                H = self.H[mask]
                y = z[mask] - H @ x
                S = H @ P @ H.T + self.R[np.ix_(mask, mask)]
                S = (S + S.T) / 2
                Sinv = np.linalg.inv(S)
                K = P @ H.T @ Sinv
                x = x + K @ y
                P = (I - K @ H) @ P
                P = (P + P.T) / 2
                sign, logdet = np.linalg.slogdet(S)
                ll += -0.5 * (y @ Sinv @ y + logdet + mask.sum() * _LOG2PI)
            xf[t], Pf[t] = x, P
        return FilterResult(xf, Pf, xp, Pp, float(ll))

    def smooth(self, fr: FilterResult) -> FilterResult:
        """Сглаживание Раух — Тунг — Штрибеля: оценка в каждый момент по ВСЕМУ окну (и будущему
        внутри окна тоже). Уменьшает дисперсию — но это ретроспектива, не прогноз."""
        T = len(fr.mean)
        xs, Ps = fr.mean.copy(), fr.cov.copy()
        for t in range(T - 2, -1, -1):
            Pp = fr.pred_cov[t + 1]
            C = fr.cov[t] @ self.F.T @ np.linalg.inv(Pp)
            xs[t] = fr.mean[t] + C @ (xs[t + 1] - fr.pred_mean[t + 1])
            Ps[t] = fr.cov[t] + C @ (Ps[t + 1] - Pp) @ C.T
            Ps[t] = (Ps[t] + Ps[t].T) / 2
        return FilterResult(xs, Ps, fr.pred_mean, fr.pred_cov, fr.loglik)


def _sigma_points(x: Array, P: Array, alpha: float, beta: float, kappa: float):
    n = x.size
    lam = alpha ** 2 * (n + kappa) - n
    c = n + lam
    try:
        S = np.linalg.cholesky(c * ((P + P.T) / 2 + 1e-12 * np.eye(n)))
    except np.linalg.LinAlgError:
        w, V = np.linalg.eigh((P + P.T) / 2)
        S = V @ np.diag(np.sqrt(np.clip(c * w, 0, None)))
    pts = np.vstack([x, x + S.T, x - S.T])
    Wm = np.full(2 * n + 1, 1.0 / (2 * c))
    Wc = Wm.copy()
    Wm[0] = lam / c
    Wc[0] = lam / c + (1 - alpha ** 2 + beta)
    return pts, Wm, Wc


def unscented_filter(f: Callable[[Array], Array], h: Callable[[Array], Array], Z: Array,
                     x0: Sequence[float], P0: Any, Q: Any, R: Any, *, alpha: float = 1e-3,
                     beta: float = 2.0, kappa: float = 0.0) -> FilterResult:
    """Безароматный фильтр Калмана для нелинейных f (переход) и h (замер).

    Среднее и ковариация переносятся через нелинейность набором взвешенных сигма-точек —
    это точнее линеаризации (EKF) и не требует якобианов. ``f(x)->x`` и ``h(x)->z`` — любые."""
    Z = np.atleast_2d(np.asarray(Z, float))
    x = np.asarray(x0, float).copy()
    n = x.size
    P = _as2d(P0, n)
    Qm = _as2d(Q, n)
    z0 = np.atleast_1d(np.asarray(h(x), float))
    m = z0.size
    if Z.shape[1] != m:
        Z = Z.T
    Rm = _as2d(R, m)
    T = len(Z)
    xf, Pf = np.empty((T, n)), np.empty((T, n, n))
    xp, Pp = np.empty((T, n)), np.empty((T, n, n))
    ll = 0.0
    for t in range(T):
        pts, Wm, Wc = _sigma_points(x, P, alpha, beta, kappa)
        fp = np.array([np.asarray(f(p), float) for p in pts])
        xm = Wm @ fp
        d = fp - xm
        Pm = np.einsum("s,si,sj->ij", Wc, d, d) + Qm
        Pm = (Pm + Pm.T) / 2
        xp[t], Pp[t] = xm, Pm
        pts2, Wm2, Wc2 = _sigma_points(xm, Pm, alpha, beta, kappa)
        hp = np.array([np.atleast_1d(np.asarray(h(p), float)) for p in pts2])
        zm = Wm2 @ hp
        dz = hp - zm
        S = np.einsum("s,si,sj->ij", Wc2, dz, dz) + Rm
        S = (S + S.T) / 2
        Cxz = np.einsum("s,si,sj->ij", Wc2, pts2 - xm, dz)
        Sinv = np.linalg.inv(S)
        K = Cxz @ Sinv
        y = Z[t] - zm
        x = xm + K @ y
        P = Pm - K @ S @ K.T
        P = (P + P.T) / 2
        sign, logdet = np.linalg.slogdet(S)
        ll += -0.5 * (y @ Sinv @ y + logdet + m * _LOG2PI)
        xf[t], Pf[t] = x, P
    return FilterResult(xf, Pf, xp, Pp, float(ll))


def particle_filter(f: Callable[[Array, np.random.Generator], Array],
                    loglik: Callable[[Array, Array], Array], Z: Array, particles0: Array, *,
                    resample_thresh: float = 0.5, seed: int = 0) -> FilterResult:
    """Бутстрэп-фильтр частиц для произвольных нелинейности и шума.

    ``f(X, rng) -> X`` двигает все частицы [N, n] на шаг со своим шумом; ``loglik(X, z) -> [N]``
    — логправдоподобие замера z для каждой частицы. Передискретизация систематическая при
    падении эффективного размера выборки ESS = 1/Σwᵢ² ниже ``resample_thresh·N``.
    Возвращает взвешенное среднее/ковариацию, предиктивы ДО замера, loglik окна и ESS."""
    rng = np.random.default_rng(seed)
    X = np.asarray(particles0, float).copy()
    N, n = X.shape
    Z = np.asarray(Z, float)
    if Z.ndim == 1:
        Z = Z[:, None]
    T = len(Z)
    w = np.full(N, 1.0 / N)
    xf, Pf = np.empty((T, n)), np.empty((T, n, n))
    xp, Pp = np.empty((T, n)), np.empty((T, n, n))
    ess = np.empty(T)
    ll = 0.0
    for t in range(T):
        X = np.asarray(f(X, rng), float)
        xp[t] = w @ X
        dp = X - xp[t]
        Pp[t] = np.einsum("s,si,sj->ij", w, dp, dp)
        lw = np.log(np.clip(w, 1e-300, None)) + np.asarray(loglik(X, Z[t]), float)
        mx = lw.max()
        wu = np.exp(lw - mx)
        s = wu.sum()
        ll += mx + math.log(s) - math.log(N) if np.isfinite(mx) else -1e9
        w = wu / s if s > 0 else np.full(N, 1.0 / N)
        xf[t] = w @ X
        df = X - xf[t]
        Pf[t] = np.einsum("s,si,sj->ij", w, df, df)
        ess[t] = 1.0 / float((w ** 2).sum())
        if ess[t] < resample_thresh * N:                  # систематическая передискретизация
            pos = (rng.random() + np.arange(N)) / N
            idx = np.searchsorted(np.cumsum(w), pos)
            idx = np.clip(idx, 0, N - 1)
            X = X[idx]
            w = np.full(N, 1.0 / N)
    return FilterResult(xf, Pf, xp, Pp, float(ll), ess=ess)


# ═══════════════════════════════════════════════════════════════════════════
# 2. Правильные оценки прогноза
# ═══════════════════════════════════════════════════════════════════════════

def crps_ensemble(samples: Array, y: float) -> float:
    """CRPS по ансамблю (несмещённая оценка по энергии):
    CRPS = E|X − y| − ½ E|X − X'|. Для детерминированного прогноза сводится к |x − y|,
    то есть это непрерывный аналог абсолютной ошибки, обобщённый на всё распределение.
    Меньше — лучше. ПРАВИЛЬНАЯ оценка: минимизируется честным предсказанием распределения."""
    s = np.sort(np.asarray(samples, float).ravel())
    m = len(s)
    if m == 0:
        return math.nan
    term1 = float(np.abs(s - y).mean())
    # E|X − X'| через отсортированный ряд: Σ (2i − m + 1) s_i · 2/m²
    i = np.arange(1, m + 1)
    term2 = float((( (2 * i - m - 1) * s).sum()) * 2.0 / (m * m))
    return term1 - 0.5 * term2


def brier(prob: Sequence[float], outcome: Sequence[float], *, bins: int = 10) -> Dict[str, float]:
    """Оценка Брайера для вероятностей бинарного события: BS = mean((p − y)²), y ∈ {0,1}.

    Разложение Мёрфи: BS = надёжность − разрешение + неопределённость.
    * надёжность (reliability) ↓лучше: совпадают ли заявленные вероятности с реальной частотой;
    * разрешение (resolution) ↑лучше: отличает ли прогноз случаи друг от друга;
    * неопределённость (uncertainty): свойство самих данных, p̄(1−p̄) — потолок тривиального."""
    p = np.asarray(prob, float)
    y = np.asarray(outcome, float)
    n = len(p)
    bs = float(np.mean((p - y) ** 2))
    base = float(y.mean())
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    rel = res = 0.0
    for b in range(bins):
        sel = idx == b
        nb = int(sel.sum())
        if nb == 0:
            continue
        pb, yb = float(p[sel].mean()), float(y[sel].mean())
        rel += nb * (pb - yb) ** 2
        res += nb * (yb - base) ** 2
    unc = base * (1 - base)
    return {"brier": bs, "reliability": rel / n, "resolution": res / n, "uncertainty": unc,
            "skill_vs_base": (1 - bs / unc) if unc > 0 else math.nan, "base_rate": base, "n": n}


def pit_values(ensembles: Sequence[Array], y: Sequence[float], *, seed: int = 0) -> Array:
    """Значения вероятностно-интегрального преобразования: PITᵢ = F̂ᵢ(yᵢ) по ансамблю.
    Если прогнозные распределения верны, PIT равномерно на [0,1]. Рандомизация внутри
    ступеньки ансамбля (для непрерывности) — честная проверка калибровки формы, а не уровня."""
    rng = np.random.default_rng(seed)
    out = np.empty(len(y))
    for i, (e, yi) in enumerate(zip(ensembles, y)):
        e = np.asarray(e, float).ravel()
        m = len(e)
        below = float((e < yi).sum())
        eq = float((e == yi).sum())
        out[i] = (below + rng.random() * (eq + 1)) / (m + 1)
    return out


def ks_uniform(u: Sequence[float]) -> Dict[str, float]:
    """Статистика Колмогорова — Смирнова против равномерного распределения + асимптотический
    p-уровень. Малый D и большой p — калибровка не отвергается. Это проверка, а не гарантия."""
    u = np.sort(np.clip(np.asarray(u, float), 0, 1))
    n = len(u)
    if n == 0:
        return {"D": math.nan, "p_value": math.nan, "n": 0}
    i = np.arange(1, n + 1)
    D = float(max(np.max(i / n - u), np.max(u - (i - 1) / n)))
    lam = (math.sqrt(n) + 0.12 + 0.11 / math.sqrt(n)) * D
    p = 2 * sum((-1) ** (k - 1) * math.exp(-2 * k * k * lam * lam) for k in range(1, 101))
    return {"D": D, "p_value": float(min(1.0, max(0.0, p))), "n": n}


def interval_coverage(lo: Array, hi: Array, y: Array) -> float:
    """Доля фактов, попавших в полосу [lo, hi]. Сравнивается с номиналом (напр. 0.90)."""
    lo, hi, y = np.asarray(lo, float), np.asarray(hi, float), np.asarray(y, float)
    return float(np.mean((y >= lo) & (y <= hi)))


def sharpness(lo: Array, hi: Array) -> float:
    """Средняя ширина полосы. При равном покрытии уже — лучше (острее)."""
    return float(np.mean(np.asarray(hi, float) - np.asarray(lo, float)))


def skill_score(score_model: float, score_ref: float) -> float:
    """Навык против опорного прогноза: 1 − score_model/score_ref. >0 — модель лучше опорной,
    0 — не лучше «оставить как есть», <0 — хуже неё (тогда вся математика не окупилась)."""
    if score_ref == 0:
        return 0.0 if score_model == 0 else -math.inf
    return 1.0 - score_model / score_ref


def calibration_curve(prob: Sequence[float], outcome: Sequence[float], bins: int = 10) -> Dict[str, list]:
    """Кривая надёжности: средняя заявленная вероятность против фактической частоты по корзинам.
    Идеал — диагональ. Отклонение вверх = перестраховка, вниз = избыточная уверенность."""
    p = np.asarray(prob, float)
    y = np.asarray(outcome, float)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    conf, freq, cnt = [], [], []
    for b in range(bins):
        sel = idx == b
        if sel.any():
            conf.append(float(p[sel].mean()))
            freq.append(float(y[sel].mean()))
            cnt.append(int(sel.sum()))
    return {"confidence": conf, "frequency": freq, "count": cnt}


# ═══════════════════════════════════════════════════════════════════════════
# 3. Слепая проверка со скользящим началом
# ═══════════════════════════════════════════════════════════════════════════

def _sindy_ensemble(X_train: Array, dt: float, horizon: int, *, degree: int, discrete: bool,
                    n_ensemble: int, seed: int) -> Optional[Array]:
    """Опознать поле по прошлому и вернуть ансамбль траекторий [horizon, E, n] из последней
    точки окна. None, если окно короткое или поле не опозналось."""
    try:
        vf = identify_dynamics(X_train, dt, degree=degree, discrete=discrete)
    except (ValueError, np.linalg.LinAlgError):
        return None
    fc = _ensemble_forecast(vf, X_train[-1], horizon, n_ensemble=n_ensemble, seed=seed,
                            return_ensemble=True)
    if not fc.get("reliable", False):
        return None
    return fc["ensemble"][1:]                              # без стартовой точки → [horizon, E, n]


@dataclass
class BacktestReport:
    horizons: List[int]
    n_origins: int
    crps: Dict[int, float] = field(default_factory=dict)
    crps_persistence: Dict[int, float] = field(default_factory=dict)
    crps_randomwalk: Dict[int, float] = field(default_factory=dict)
    crps_climatology: Dict[int, float] = field(default_factory=dict)
    crps_skill_vs_persistence: Dict[int, float] = field(default_factory=dict)
    crps_skill_vs_randomwalk: Dict[int, float] = field(default_factory=dict)
    crps_skill_vs_climatology: Dict[int, float] = field(default_factory=dict)
    coverage: Dict[int, float] = field(default_factory=dict)
    nominal_coverage: float = 0.90
    sharpness: Dict[int, float] = field(default_factory=dict)
    direction_brier: Dict[str, float] = field(default_factory=dict)
    pit_ks: Dict[str, float] = field(default_factory=dict)
    calibration: Dict[str, list] = field(default_factory=dict)
    verdict: str = ""
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        d["crps"] = {int(k): round(v, 5) for k, v in self.crps.items()}
        return d


def rolling_backtest(X: Array, dt: float = 1.0, *, horizons: Sequence[int] = (1, 3, 5),
                     degree: int = 2, discrete: Optional[bool] = None, n_ensemble: int = 200,
                     min_train: Optional[int] = None, n_origins: int = 20, nominal: float = 0.90,
                     var_index: int = 0, seed: int = 0) -> BacktestReport:
    """Слепая проверка: по многим точкам начала строим прогноз ТОЛЬКО по прошлому и сверяем
    с фактом. Качество — CRPS (на одну переменную ``var_index``), покрытие полос против
    номинала, калибровка направления (Brier), PIT. Навык — против «оставить как есть»
    (persistence) и случайного блуждания. Для многомерного X CRPS считается по ``var_index``."""
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    T, n = X.shape
    H = max(horizons)
    min_train = min_train or max(30, T // 3)
    last = T - H - 1
    if last <= min_train:
        rep = BacktestReport(list(horizons), 0, nominal_coverage=nominal)
        rep.verdict = "окно слишком короткое для слепой проверки"
        rep.notes.append(f"нужно минимум {min_train + H + 2} точек, есть {T}")
        return rep
    origins = np.unique(np.linspace(min_train, last, n_origins).astype(int))
    if discrete is None:                                  # замер на хвосте: какая форма точнее
        discrete = _guess_discrete(X, dt, degree, min_train, H)
    alo, ahi = (1 - nominal) / 2, 1 - (1 - nominal) / 2

    acc: Dict[int, Dict[str, list]] = {h: {"crps": [], "cov": [], "wid": [], "per": [], "rw": [],
                                           "clim": [], "pit_e": [], "pit_y": [], "p_up": [], "y_up": []}
                                       for h in horizons}
    rng = np.random.default_rng(seed)
    used = 0
    for o in origins:
        ens = _sindy_ensemble(X[:o + 1], dt, H, degree=degree, discrete=discrete,
                              n_ensemble=n_ensemble, seed=seed)
        if ens is None:
            continue
        used += 1
        x_last = X[o, var_index]
        train = X[:o + 1, var_index]
        step_sd = float(np.std(np.diff(train))) or 1e-9                 # разброс одного шага
        clim = train.mean() + (float(train.std()) or 1e-9) * rng.standard_normal(200)  # стационарное
        for h in horizons:
            samp = ens[h - 1, :, var_index]
            y = X[o + h, var_index]
            acc[h]["crps"].append(crps_ensemble(samp, y))
            lo, hi = np.quantile(samp, alo), np.quantile(samp, ahi)
            acc[h]["cov"].append(1.0 if lo <= y <= hi else 0.0)
            acc[h]["wid"].append(hi - lo)
            acc[h]["per"].append(abs(x_last - y))                       # persistence: прогноз = последнее
            acc[h]["rw"].append(crps_ensemble(x_last + step_sd * math.sqrt(h) *
                                              rng.standard_normal(200), y))   # случайное блуждание
            acc[h]["clim"].append(crps_ensemble(clim, y))              # климатология: игнорирует момент
            acc[h]["pit_e"].append(samp)
            acc[h]["pit_y"].append(y)
            acc[h]["p_up"].append(float((samp > x_last).mean()))        # P(рост) по ансамблю
            acc[h]["y_up"].append(1.0 if y > x_last else 0.0)

    rep = BacktestReport(list(horizons), used, nominal_coverage=nominal)
    if used < 3:
        rep.verdict = "поле не опозналось на достаточном числе начал — проверка не информативна"
        rep.notes.append(f"опознано на {used} из {len(origins)} начал")
        return rep
    for h in horizons:
        a = acc[h]
        rep.crps[h] = float(np.mean(a["crps"]))
        rep.crps_persistence[h] = float(np.mean(a["per"]))
        rep.crps_randomwalk[h] = float(np.mean(a["rw"]))
        rep.crps_climatology[h] = float(np.mean(a["clim"]))
        rep.crps_skill_vs_persistence[h] = round(skill_score(rep.crps[h], rep.crps_persistence[h]), 4)
        rep.crps_skill_vs_randomwalk[h] = round(skill_score(rep.crps[h], rep.crps_randomwalk[h]), 4)
        rep.crps_skill_vs_climatology[h] = round(skill_score(rep.crps[h], rep.crps_climatology[h]), 4)
        rep.coverage[h] = float(np.mean(a["cov"]))
        rep.sharpness[h] = float(np.mean(a["wid"]))

    all_e = [e for h in horizons for e in acc[h]["pit_e"]]
    all_y = [y for h in horizons for y in acc[h]["pit_y"]]
    pit = pit_values(all_e, all_y, seed=seed)
    rep.pit_ks = {k: round(v, 4) for k, v in ks_uniform(pit).items()}
    p_up = [p for h in horizons for p in acc[h]["p_up"]]
    y_up = [y for h in horizons for y in acc[h]["y_up"]]
    bd = brier(p_up, y_up)
    rep.direction_brier = {k: round(v, 4) for k, v in bd.items()}
    rep.calibration = calibration_curve(p_up, y_up)

    rep.verdict, rep.notes = _verdict(rep, discrete)
    return rep


def _guess_discrete(X: Array, dt: float, degree: int, min_train: int, H: int) -> bool:
    cut = min(min_train, len(X) - H - 1)
    best: Dict[bool, float] = {}
    for disc in (False, True):
        try:
            vf = identify_dynamics(X[:cut], dt, degree=degree, discrete=disc)
            h = min(H, len(X) - cut - 1)
            best[disc] = float(np.mean(np.abs(vf.rollout(X[cut - 1], h)[1:] - X[cut:cut + h])))
        except (ValueError, np.linalg.LinAlgError):
            best[disc] = math.inf
    return bool(best.get(True, math.inf) < best.get(False, math.inf))


def _verdict(rep: BacktestReport, discrete: bool) -> Tuple[str, List[str]]:
    notes: List[str] = [f"форма модели: {'дискретная x[t+1]=F(x)' if discrete else 'непрерывная dx/dt=f(x)'}",
                        f"опознано на {rep.n_origins} точках начала"]
    h1 = rep.horizons[0]
    sk_per = rep.crps_skill_vs_persistence.get(h1, -math.inf)
    sk_clim = rep.crps_skill_vs_climatology.get(h1, -math.inf)
    cov = rep.coverage.get(h1, 0.0)
    ks_p = rep.pit_ks.get("p_value", 0.0)
    cov_gap = abs(cov - rep.nominal_coverage)
    # Планка — побить ОБА опорных: инерцию (последнее значение) И климатологию (стационарный
    # разброс). Климатология — главный барьер: обойти её значит реально знать про момент больше,
    # чем «обычно бывает». На чистом шуме модель сравняется с ней — и это честный отрицательный.
    good_skill = sk_per > 0.05 and sk_clim > 0.05
    good_cov = cov_gap <= 0.1
    good_cal = ks_p >= 0.05
    notes.append(f"навык по CRPS на h={h1}: против инерции {sk_per:+.0%}, против климатологии {sk_clim:+.0%} "
                 f"({'бьёт обе опоры' if good_skill else 'не бьёт обе опоры'})")
    notes.append(f"покрытие {int(rep.nominal_coverage * 100)}%-полос: факт {cov:.0%} "
                 f"({'в норме' if good_cov else 'мимо номинала — полосам верить нельзя'})")
    notes.append(f"калибровка формы (KS p={ks_p:.2f}): "
                 f"{'не отвергается' if good_cal else 'отвергается — распределения кривые'}")
    if good_skill and good_cov and good_cal:
        v = "ПРОЙДЕНА: модель бьёт и инерцию, и климатологию, полосы покрывают как заявлено, калибровка держится."
    elif good_skill and good_cov:
        v = "ЧАСТИЧНО: прогноз полезнее опорных и полосы честные, но форма распределения калибрована неидеально."
    elif good_skill:
        v = "ЧАСТИЧНО: точечный прогноз полезнее опорных, но полосам доверять рано (покрытие мимо)."
    else:
        v = "НЕ ПРОЙДЕНА: на этих данных модель не превосходит инерцию/климатологию — здесь прогноз не обоснован."
    notes.append("слепая проверка измеряет прошлое поведение модели; это не гарантия будущего "
                 "и тем более не «99%».")
    return v, notes


def blind_validation(X: Array, dt: float = 1.0, names: Optional[Sequence[str]] = None,
                     **kw: Any) -> Dict[str, Any]:
    """Удобная обёртка: прогнать слепую проверку по каждой переменной окна и собрать карточку.
    Это тот самый шаг, который отделяет «красиво считает» от «ему можно верить»."""
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    n = X.shape[1]
    nm = list(names) if names else [f"x{i}" for i in range(n)]
    out: Dict[str, Any] = {"n_obs": len(X), "variables": nm, "per_variable": {}}
    for j in range(n):
        rep = rolling_backtest(X, dt, var_index=j, **kw)
        out["per_variable"][nm[j]] = rep.as_dict()
    return out


__all__ = [
    "FilterResult", "KalmanFilter", "unscented_filter", "particle_filter",
    "crps_ensemble", "brier", "pit_values", "ks_uniform", "interval_coverage", "sharpness",
    "skill_score", "calibration_curve", "rolling_backtest", "BacktestReport", "blind_validation",
]
