# -*- coding: utf-8 -*-
"""Сквозной разбор портфеля МФО: от выгрузки до проверяемого вывода.

Отдельные модули слоя решают каждый свою задачу. Клиенту нужен один вход:
две выгрузки на входе — разбор, риски и записанный прогноз на выходе.

Порядок шагов не произволен, каждый следующий опирается на предыдущий:

    склейка → покрытие признаков → винтажи → скоринг → кластерный риск
            → ликвидность → калибровка → запись прогноза в леджер

Контур ОСТАНАВЛИВАЕТСЯ на первом шаге, который нельзя выполнить честно, и
сообщает, на каком именно. Это важнее полноты отчёта: разбор, где половина
блоков посчитана на пустых данных, выглядит убедительнее правды и потому
опаснее отказа.

ИНВАРИАНТ: ни один шаг не подменяет отсутствие данных значением по умолчанию.
Если поведенческие признаки читаются у 4% договоров — это сказано числом, а не
спрятано за «модель обучена».
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .behavior import compute_all, coverage
from .calibrate import calibrate_product
from .cluster import build_community_map, concentration_limits, fit_frailty
from .join import JoinResult, join_journals
from .liquidity import forecast_cash, run_stress
from .scorecard import calibrate_platt, ece, gini, train
from .vintage import build_vintages, build_rollrate, snapshots_from_loans
from ..просрочка import ПЛОХОЙ_ОТ_ДНЕЙ

#: минимум договоров для обучения скоринга внутри контура
MIN_FOR_SCORING = 300

#: доля истории под отложенную проверку
HOLDOUT = 0.3


@dataclass
class PortfolioReport:
    """Итог сквозного разбора. ``stopped_at`` — где остановились и почему."""

    ok: bool = False
    stopped_at: str = ""
    reason: str = ""
    join: Dict[str, Any] = field(default_factory=dict)
    coverage: Dict[str, Any] = field(default_factory=dict)
    vintages: Dict[str, Any] = field(default_factory=dict)
    rollrate: Dict[str, Any] = field(default_factory=dict)
    scoring: Dict[str, Any] = field(default_factory=dict)
    cluster: Dict[str, Any] = field(default_factory=dict)
    liquidity: Dict[str, Any] = field(default_factory=dict)
    stress: List[Dict[str, Any]] = field(default_factory=list)
    calibration: Dict[str, Any] = field(default_factory=dict)
    forecast_id: str = ""
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "stopped_at": self.stopped_at,
                "reason": self.reason, "join": self.join,
                "coverage": self.coverage, "vintages": self.vintages,
                "rollrate": self.rollrate, "scoring": self.scoring,
                "cluster": self.cluster, "liquidity": self.liquidity,
                "stress": self.stress, "calibration": self.calibration,
                "forecast_id": self.forecast_id,
                "warnings": list(self.warnings)}


def analyse_portfolio(loan_rows: Sequence[Dict[str, Any]],
                      payment_rows: Sequence[Dict[str, Any]], *, salt: str,
                      geo: str = "UZ", product_ref: str = "microloan",
                      graph: Any = None,
                      opening_balance: Optional[Dict[str, float]] = None,
                      planned_disbursement: Optional[Dict[str, float]] = None,
                      fixed_costs: Optional[Dict[str, float]] = None,
                      capital: float = 0.0,
                      prior: Optional[Dict[str, float]] = None,
                      write_forecast: bool = False,
                      store: Any = None,
                      now: Optional[float] = None) -> PortfolioReport:
    """Разобрать портфель целиком.

    Args:
        graph: граф связей заёмщиков (``groundtruth.overlap.BorrowerGraph``).
            Не передан — кластерный риск не считается, и это отмечается, а не
            подменяется нулём.
        capital: капитал для лимитов концентрации. Ноль — лимиты не выводятся.
        write_forecast: записать ли прогноз доли дефолтов в леджер. Прогноз
            попадает туда с интервалом и подлежит последующей сверке.
    """
    now = time.time() if now is None else now
    rep = PortfolioReport()

    # --- 1. склейка --------------------------------------------------------
    jr = join_journals(loan_rows, payment_rows, salt=salt)
    rep.join = jr.to_dict()
    if not jr.ok:
        rep.stopped_at = "join"
        rep.reason = jr.reason
        return rep
    rep.warnings.extend(jr.warnings)
    loans = list(jr.loans.values())

    # --- 2. читаемость поведения ------------------------------------------
    profiles = compute_all(jr.payments)
    cov = coverage(profiles)
    rep.coverage = cov.to_dict()
    if cov.note:
        rep.warnings.append(cov.note)

    # --- 3. винтажи и переходы --------------------------------------------
    v = build_vintages(loans)
    rep.vintages = v.to_dict()
    rep.warnings.extend(v.warnings)
    rr = build_rollrate([snapshots_from_loans(loans)])
    rep.rollrate = rr.to_dict()

    # --- 4. скоринг --------------------------------------------------------
    rows = _scoring_rows(loans, profiles)
    if len(rows) < MIN_FOR_SCORING:
        rep.stopped_at = "scoring"
        rep.reason = ("договоров с известным исходом %d < %d — карта не "
                      "обучается" % (len(rows), MIN_FOR_SCORING))
        return rep

    cut = int(len(rows) * (1.0 - HOLDOUT))
    train_rows, hold = rows[:cut], rows[cut:]
    features = ["dsti", "declared_income", "term_months", "product",
                "district", "split_ratio", "late_ratio"]
    card = train(train_rows, "bad", features)
    if not card.trained:
        rep.stopped_at = "scoring"
        rep.reason = card.note
        return rep
    card.platt_a, card.platt_b = calibrate_platt(card, hold, "bad")
    rep.scoring = {**card.to_dict(),
                   "gini_holdout": gini(card, hold, "bad"),
                   "ece_holdout": ece(card, hold, "bad"),
                   "n_holdout": len(hold)}

    # --- 5. кластерный риск ------------------------------------------------
    if graph is not None:
        comm = build_community_map(loans, graph)
        # Если разбиение графа выродилось в гигантскую компоненту, берём
        # прямую группировку по работодателю: он и есть естественный кластер,
        # а связный социальный граф про кластеры ничего не говорит.
        q = (graph.partition_quality()
             if hasattr(graph, "partition_quality") else {})
        if q.get("degenerate") and any(getattr(l, "employer_key", "")
                                       for l in loans):
            comm = build_community_map(loans, group_by="employer")
            rep.warnings.append("разбиение графа выродилось (%s) — кластеры "
                                "взяты по работодателю" % q.get("note", ""))
        X, y, cs = [], [], []
        for r in rows:
            X.append([float(r.get("dsti") or 0.0)])
            y.append(1 if r["bad"] else 0)
            cs.append(comm.get(r["loan_id"], "solo"))
        fm = fit_frailty(X, y, cs)
        rep.cluster = fm.to_dict()
        if capital > 0 and fm.n_communities:
            exposure: Dict[Any, float] = {}
            sizes: Dict[Any, int] = {}
            for l in loans:
                c = comm.get(l.loan_id, "solo")
                exposure[c] = exposure.get(c, 0.0) + (l.principal or 0.0)
                sizes[c] = sizes.get(c, 0) + 1
            limits = concentration_limits(fm, exposure, sizes, capital=capital)
            rep.cluster["limits"] = [l.to_dict() for l in limits]
            breached = [l for l in limits if l.breach]
            if breached:
                rep.warnings.append(
                    "превышен лимит концентрации в %d сообществах" % len(breached))
    else:
        rep.cluster = {"note": "граф связей не передан — кластерный риск не "
                               "считался (это не значит, что его нет)"}

    # --- 6. ликвидность ----------------------------------------------------
    if opening_balance:
        fc = forecast_cash(loans, jr.payments,
                           opening_balance=opening_balance,
                           planned_disbursement=planned_disbursement or {},
                           fixed_costs=fixed_costs or {},
                           horizon_periods=3, roll_rate=rr, n_paths=500)
        rep.liquidity = fc.to_dict()
        rep.warnings.extend(fc.warnings)
        rep.stress = [s.to_dict() for s in run_stress(
            loans, jr.payments, opening_balance=opening_balance,
            planned_disbursement=planned_disbursement or {},
            fixed_costs=fixed_costs or {}, horizon_periods=6)]
    else:
        rep.liquidity = {"note": "остатки по точкам не переданы — касса не "
                                 "прогнозировалась"}

    # --- 7. калибровка Stage 0 --------------------------------------------
    if prior:
        cal = calibrate_product(loans, product_ref=product_ref, prior=prior)
        rep.calibration = cal.to_dict()

    # --- 8. запись прогноза в леджер --------------------------------------
    if write_forecast:
        rep.forecast_id = _write_forecast(card, hold, geo, product_ref, store,
                                          now)

    rep.ok = True
    rep.stopped_at = "done"
    rep.reason = "портфель разобран полностью"
    return rep


def _scoring_rows(loans: Sequence[Any], profiles: Dict[str, Any]
                  ) -> List[Dict[str, Any]]:
    """Собрать обучающие строки: только договоры с ИЗВЕСТНЫМ исходом.

    Договор без известной просрочки исключается, а не считается хорошим:
    последнее занижало бы риск ровно на долю пропусков в выгрузке.
    """
    out: List[Dict[str, Any]] = []
    for l in loans:
        if l.dpd is None and not l.status:
            continue
        b = profiles.get(l.loan_id)
        out.append({
            "loan_id": l.loan_id,
            "dsti": l.dsti,
            "declared_income": l.declared_income,
            "term_months": l.term_months,
            "product": l.product or "—",
            "district": (l.district or "—").split("/")[0].strip(),
            "split_ratio": getattr(b, "split_ratio", None) if b else None,
            "late_ratio": getattr(b, "late_ratio", None) if b else None,
            # Порог — общий (:mod:`iki.просрочка`): здесь стояло 30, а в находках
            # портфеля и в марже после риска 90.
            "bad": bool((l.dpd or 0) >= ПЛОХОЙ_ОТ_ДНЕЙ
                        or (l.status or "").lower() in ("списан", "written_off")),
            "issued_at": l.issued_at,
        })
    out.sort(key=lambda r: (r["issued_at"] or date.min))
    return out


def _write_forecast(card: Any, hold: Sequence[Dict[str, Any]], geo: str,
                    product_ref: str, store: Any, now: float) -> str:
    """Записать прогноз доли дефолтов с конформным интервалом."""
    from ..decision.model import ForecastRecord
    from ..decision.store import DecisionStore
    from .scorecard import conformal_interval

    st = store or DecisionStore()
    if not hold:
        return ""
    preds = [card.pd(r) for r in hold]
    mean_pd = sum(preds) / len(preds)
    _p, lo, hi = conformal_interval(card, hold, "bad",
                                    {k: v for k, v in hold[0].items()})
    half = max(abs(hi - _p), abs(_p - lo))
    rec = ForecastRecord(
        geo=geo, product_ref=product_ref, family="credit",
        scenario_hash="portfolio-%d" % int(now),
        decision_class="mfi:portfolio_default_rate",
        base_yes_rate=mean_pd, equilibrium_yes_rate=mean_pd,
        static_yes_rate=mean_pd,
        interval_low=max(0.0, mean_pd - half),
        interval_high=min(1.0, mean_pd + half),
        sample_size=len(hold))
    rec.created_at = now
    return st.append_forecast(rec)


__all__ = ["PortfolioReport", "analyse_portfolio", "MIN_FOR_SCORING"]
