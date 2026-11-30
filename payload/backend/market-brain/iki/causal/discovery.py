"""Causal discovery (Часть B, Фаза 5) — обучение структуры связей из исходов.

НЕ строит DAG с нуля и НЕ объявляет причину. Отвечает на идентифицируемый
вопрос: после того как теоретическая модель провела рут через СВОЙ канал,
осталась ли направленная остаточная АССОЦИАЦИЯ рута с фактической ошибкой, и
это (a) новый путь [значим линейный X_r при контроле канала], (b) мисспецификация
формы канала [значим X_r²], или (c) артефакт.

Честность (иначе выводы из наблюдательных данных ложны):
* контроль на модельные каналы = контроль на МЕДИАТОРЫ (оговорка FWL): блокирует
  легитимный путь root→канал→y, оставляя лишь остаток; это НЕ причинный эффект;
* сила — не «beta», а ``robustness_value`` (Cinelli–Hazlett): насколько сильным
  должен быть скрытый конфаундер, чтобы обнулить эффект; малый RV → хрупко;
* множественность — перестановочные p (детерминированный seed) + BH-FDR с
  ожидаемым числом ложных рёбер;
* эндогенные рыночные руты СТРУКТУРНО не публикуются как причинные.

Offline (как тренер): читает леджер, публикует иммутабельную версию кандидатов;
движок не трогает. Прагматика: регрессия — OLS+FWL (не group-LASSO); это честно
отражено в допущениях отчёта.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .. import config
from ..decision.store import DecisionStore
from . import graph

_MIN_ROWS_BASE = 30
_B_PERM = 2000
_CHANNELS = ["price", "income", "risk", "afford", "demo", "comply", "feat"]


# ==========================================================================
# Артефакт discovery
# ==========================================================================
@dataclass
class CausalEdge:
    root_key: str
    kind: str                    # missing | misspecified | residual_assoc_endogenous | none
    residual_assoc: float        # линейный beta после контроля каналов (стандартиз.)
    t_stat: float
    p_value: float               # перестановочный
    q_value: float               # BH-FDR
    robustness_value: float      # RV: сила скрытого Z, обнуляющего эффект
    nonlinear_t: float           # t для X_r^2 (мисспецификация формы)
    n_support: int
    endogenous: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CausalReport:
    geo: str
    product_ref: str
    n_pairs: int
    status: str                  # ok | insufficient_data
    expected_false_edges: float = 0.0
    candidate_edges: List[CausalEdge] = field(default_factory=list)
    skipped_roots: List[str] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    model_version: str = "neutral"
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "geo": self.geo, "product_ref": self.product_ref,
            "n_pairs": self.n_pairs, "status": self.status,
            "expected_false_edges": round(self.expected_false_edges, 3),
            "candidate_edges": [e.to_dict() for e in self.candidate_edges],
            "skipped_roots": list(self.skipped_roots),
            "assumptions": list(self.assumptions),
            "model_version": self.model_version, "created_at": self.created_at,
        }


# ==========================================================================
# Построение матрицы из леджера
# ==========================================================================
def build_matrix(store: DecisionStore, geo: str, product_ref: str
                 ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[str], int]:
    """load_pairs → (X руты, r остаток, M каналы, root_cols, n).

    Порядок строк детерминирован (load_pairs сортирует по created_at,
    prediction_id). Остаток r = факт − модельный прогноз.
    """
    pairs = store.load_pairs(geo, product_ref=product_ref)
    root_cols = list(graph.ROOT_KEYS)
    X_rows, r_rows, M_rows = [], [], []
    for fc, oc in pairs:
        rv = getattr(fc, "root_vector", {}) or {}
        mc = getattr(fc, "model_channels", {}) or {}
        if not rv:
            continue
        pred = (fc.equilibrium_yes_rate if fc.equilibrium_yes_rate is not None
                else fc.base_yes_rate)
        X_rows.append([float(rv.get(k, 0.0)) for k in root_cols])
        r_rows.append(float(oc.actual_yes_rate) - float(pred))
        M_rows.append([float(mc.get(k, 0.0)) for k in _CHANNELS])
    n = len(r_rows)
    if n == 0:
        return (np.zeros((0, len(root_cols))), np.zeros(0),
                np.zeros((0, len(_CHANNELS))), root_cols, 0)
    return (np.asarray(X_rows), np.asarray(r_rows), np.asarray(M_rows),
            root_cols, n)


def _residualize(y: np.ndarray, controls: np.ndarray) -> np.ndarray:
    """FWL: остаток y после регрессии на controls (+интерсепт)."""
    n = len(y)
    C = np.column_stack([np.ones(n), controls]) if controls.size else np.ones((n, 1))
    beta, *_ = np.linalg.lstsq(C, y, rcond=None)
    return y - C @ beta


def _perm_seed(X: np.ndarray, r: np.ndarray) -> int:
    q = np.round(np.concatenate([X.ravel(), r]), 6)
    return int(hashlib.md5(q.tobytes()).hexdigest()[:8], 16)


def _robustness_value(t: float, df: int) -> float:
    """Cinelli–Hazlett RV: доля объяснённой дисперсии, нужная скрытому Z."""
    if df <= 0:
        return 0.0
    f = abs(t) / math.sqrt(df)
    return 0.5 * (math.sqrt(f ** 4 + 4 * f ** 2) - f ** 2)


def _t_from(beta: float, var: float) -> float:
    """t по коэффициенту и его дисперсии; идеальная подгонка (var≈0, beta≠0) —
    сильный сигнал (большое конечное t), а не ложный ноль."""
    se = math.sqrt(var) if var > 0 else 0.0
    if se > 1e-12:
        return beta / se
    return 0.0 if abs(beta) < 1e-12 else math.copysign(1e6, beta)


def _joint_t(x1: np.ndarray, x2: np.ndarray, y: np.ndarray
             ) -> Tuple[float, float, float, float]:
    """Партиальные t линейного и квадратичного вкладов из СОВМЕСТНОЙ OLS
    y ~ [x1, x2] — t_lin при контроле x2, t_nl при контроле x1."""
    D = np.column_stack([x1, x2])
    n = len(y)
    try:
        XtXinv = np.linalg.inv(D.T @ D)
    except np.linalg.LinAlgError:
        return 0.0, 0.0, 0.0, 0.0
    beta = XtXinv @ (D.T @ y)
    resid = y - D @ beta
    dof = n - 2
    if dof <= 0:
        return float(beta[0]), 0.0, float(beta[1]), 0.0
    s2 = float(resid @ resid / dof)
    var = np.diag(XtXinv) * s2
    return (float(beta[0]), _t_from(float(beta[0]), float(var[0])),
            float(beta[1]), _t_from(float(beta[1]), float(var[1])))


def _perm_pvalue(x: np.ndarray, y: np.ndarray, beta_obs: float, seed: int) -> float:
    rng = np.random.RandomState(seed & 0x7FFFFFFF)   # seed в допустимом диапазоне
    vx = float(np.dot(x, x))
    if vx < 1e-12:
        return 1.0
    cnt = 0
    ab = abs(beta_obs)
    for _ in range(_B_PERM):
        yp = rng.permutation(y)
        b = float(np.dot(x, yp) / vx)
        if abs(b) >= ab:
            cnt += 1
    return (cnt + 1) / (_B_PERM + 1)


def _bh_fdr(pvals: List[float], alpha: float = 0.1) -> Tuple[List[float], float]:
    n = len(pvals)
    if n == 0:
        return [], 0.0
    order = sorted(range(n), key=lambda i: pvals[i])
    q = [0.0] * n
    prev = 1.0
    for rank in range(n - 1, -1, -1):
        i = order[rank]
        val = min(prev, pvals[i] * n / (rank + 1))
        q[i] = val
        prev = val
    expected_false = sum(1 for p in pvals if p <= alpha) * alpha
    return q, expected_false


def discover(geo: str, product_ref: str, now: float = 0.0,
             store: Optional[DecisionStore] = None,
             candidate_store: "Optional[CandidateStore]" = None,
             alpha: float = 0.1) -> CausalReport:
    """Найти кандидатов недостающих причинных рёбер и опубликовать версию."""
    store = store or DecisionStore()
    X, r, M, cols, n = build_matrix(store, geo, product_ref)

    report = CausalReport(geo=geo, product_ref=product_ref, n_pairs=n,
                          status="ok", created_at=now, assumptions=[
        "контроль на модельные каналы = контроль на МЕДИАТОРЫ (FWL): остаточная "
        "ассоциация — НЕ причинный эффект, а сигнал незакрытого пути/формы",
        "скрытые конфаундеры не исключены — сила выражена robustness_value",
        "p-значения перестановочные, скрининговые; множественность — BH-FDR",
        "эндогенные рыночные руты структурно не публикуются как причинные",
        "регрессия — OLS+FWL (упрощение относительно group-LASSO)",
    ])
    if n < _MIN_ROWS_BASE:
        report.status = "insufficient_data"
        return report

    r_perp = _residualize(r, M)              # контроль модельных каналов (FWL)
    seed = _perm_seed(X, r)
    raw: List[dict] = []
    for j, root in enumerate(cols):
        xj = X[:, j]
        if float(np.std(xj)) < 1e-9:
            report.skipped_roots.append(root)
            continue
        xz = (xj - xj.mean()) / (np.std(xj) + 1e-12)
        x_perp = _residualize(xz, M)
        x2_perp = _residualize((xz ** 2 - np.mean(xz ** 2)), M)
        # СОВМЕСТНАЯ регрессия: партиальные t разделяют линейный и квадратичный
        beta, t_lin, _, t_nl = _joint_t(x_perp, x2_perp, r_perp)
        p = _perm_pvalue(x_perp, r_perp, beta, seed + j)
        raw.append({"root": root, "beta": beta, "t": t_lin, "t_nl": t_nl,
                    "p": p, "rv": _robustness_value(t_lin, n - 2),
                    "endo": graph.is_endogenous(root)})

    # BH-FDR: q-значения и ФАКТИЧЕСКИЙ гейт публикации (не только по |t|)
    q, expected_false = _bh_fdr([e["p"] for e in raw], alpha)
    edges: List[CausalEdge] = []
    for e, qi in zip(raw, q):
        t, t_nl, endo = e["t"], e["t_nl"], e["endo"]
        if qi > alpha:                       # не прошёл контроль множественности
            kind, note = "none", "остаточная связь незначима после BH-FDR"
        elif endo:
            kind = "residual_assoc_endogenous"
            note = "рыночный корень — результат равновесия; направление не идентифицируемо"
        elif abs(t_nl) > abs(t) and abs(t_nl) > 2.0:
            kind = "misspecified"
            note = "значим квадратичный вклад сверх линейного — форма канала неточна"
        elif abs(t) > 2.0:
            kind = "missing"
            note = "остаточная линейная связь при контроле канала — кандидат нового пути"
        else:
            kind, note = "none", "остаточной связи не обнаружено"
        edges.append(CausalEdge(
            root_key=e["root"], kind=kind, residual_assoc=round(e["beta"], 5),
            t_stat=round(t, 3), p_value=round(e["p"], 5), q_value=round(qi, 5),
            robustness_value=round(e["rv"], 4), nonlinear_t=round(t_nl, 3),
            n_support=n, endogenous=endo, note=note))

    report.candidate_edges = sorted(
        [e for e in edges if e.kind != "none"],
        key=lambda e: (e.kind == "residual_assoc_endogenous", e.q_value))
    report.expected_false_edges = expected_false

    if candidate_store is not None:
        report.model_version = candidate_store.publish(report)
    return report


# ==========================================================================
# Хранилище кандидатов (двойник LearnedStore) — иммутабельно, движок не трогает
# ==========================================================================
class CandidateStore:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.decisions_dir()

    def _journal(self, geo: str, product_ref: str) -> Path:
        return self.root / f"{geo.upper()}.{product_ref}.discovery.ndjson"

    def _active(self, geo: str, product_ref: str) -> Path:
        return self.root / f"{geo.upper()}.{product_ref}.discovery.ACTIVE"

    def publish(self, report: CausalReport) -> str:
        payload = json.dumps([e.to_dict() for e in report.candidate_edges],
                             sort_keys=True)
        version = "cd" + str(report.n_pairs) + "-" + \
            hashlib.md5(payload.encode()).hexdigest()[:8]
        report.model_version = version
        self.root.mkdir(parents=True, exist_ok=True)
        with self._journal(report.geo, report.product_ref).open(
                "a", encoding="utf-8") as f:
            f.write(json.dumps(report.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
        ptr = self._active(report.geo, report.product_ref)
        tmp = ptr.with_suffix(".ACTIVE.tmp")
        tmp.write_text(version, encoding="utf-8")
        os.replace(tmp, ptr)
        return version

    def load_active(self, geo: str, product_ref: str) -> Optional[Dict[str, Any]]:
        ptr = self._active(geo, product_ref)
        if not ptr.exists():
            return None
        v = ptr.read_text(encoding="utf-8").strip()
        jp = self._journal(geo, product_ref)
        if not jp.exists():
            return None
        for line in jp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    d = json.loads(line)
                    if d.get("model_version") == v:
                        return d
                except json.JSONDecodeError:
                    continue
        return None
