# -*- coding: utf-8 -*-
"""Из разбора портфеля — в проверяемые директивы правлению.

Разбор (:mod:`iki.mfi.pipeline`) даёт картину. Мандат
(:mod:`iki.mandate`) умеет проверять решения против политик и выпускать
директивы. Между ними до сих пор ничего не было: отчёт ложился в папку, а
директивы приходилось формулировать руками — то есть по памяти и по настроению.

Здесь связка замыкается. Каждая находка разбора, дошедшая до порога, становится
директивой с обязательными полями: окно, владелец, ожидание интервалом, цена
бездействия и ссылка на записанный прогноз.

ЧТО СЮДА НЕ ПОПАДАЕТ:

* находка без цены бездействия — она не создаёт решения, а создаёт папку;
* находка, не прошедшая порог — «просрочка выросла на 0.2 п.п.» не директива,
  а шум, и поток таких сообщений выключает внимание к настоящим;
* находка по данным, которых не было — блок, который не считался, не может
  породить требование действия.

Цена бездействия считается из портфеля, а не назначается. Оценка грубая и
объявлена интервалом: точная цифра здесь была бы ложной точностью, а порядок
величины — именно то, что нужно для приоритета.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .pipeline import PortfolioReport

#: пороги, ниже которых находка не превращается в директиву
THRESHOLDS = {
    "coverage_low": 0.5,          # признаки читаются менее чем у половины
    "gini_low": 0.25,             # карта почти не различает
    "ece_high": 0.05,             # вероятности систематически врут
    "icc_high": 0.10,             # кластерная доля риска ощутима
    "vintage_worsening": 0.03,    # свежие когорты хуже старых на 3 п.п.
}

#: окна исполнения по типу находки, в днях
WINDOWS = {"liquidity": 7, "concentration": 14, "scoring": 30,
           "data": 21, "vintage": 30}

#: роли-владельцы по типу находки
OWNERS = {"liquidity": "cro", "concentration": "cro",
          "scoring": "head_of_risk", "data": "head_of_credit",
          "vintage": "head_of_risk"}


@dataclass(frozen=True)
class Finding:
    """Находка разбора, дошедшая до порога директивы."""

    kind: str
    headline: str
    because: Tuple[str, ...]
    metric: str
    expected: Tuple[float, float]
    cost_lo: float
    cost_hi: float
    severity: str                 # watch | act | stop

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "headline": self.headline,
                "because": list(self.because), "metric": self.metric,
                "expected": [round(self.expected[0], 5),
                             round(self.expected[1], 5)],
                "cost_of_inaction": [round(self.cost_lo, 2),
                                     round(self.cost_hi, 2)],
                "severity": self.severity}


def _portfolio_volume(rep: PortfolioReport) -> float:
    """Объём портфеля для оценки цены бездействия."""
    pts = (rep.vintages or {}).get("points") or []
    return max((p.get("exposure", 0.0) for p in pts), default=0.0)


def find(rep: PortfolioReport, *,
         thresholds: Optional[Dict[str, float]] = None) -> List[Finding]:
    """Выделить из разбора то, что требует решения.

    Возвращает пустой список, когда решать нечего, — и это нормальный исход.
    Разбор, который каждый раз что-нибудь требует, перестают читать.
    """
    if not rep.ok:
        return []
    th = {**THRESHOLDS, **(thresholds or {})}
    vol = _portfolio_volume(rep)
    out: List[Finding] = []

    # --- ликвидность: самое срочное ---------------------------------------
    lq = rep.liquidity or {}
    fg = lq.get("first_gap")
    if fg:
        gap = abs(float(fg.get("balance_p05", 0.0)))
        out.append(Finding(
            kind="liquidity",
            headline="Закрыть разрыв кассы в точке «%s»" % fg["branch"],
            because=("нижний сценарий уходит под защитный буфер на периоде %d"
                     % fg["period"],
                     "деньги между точками не перемещаются мгновенно"),
            metric="branch_balance_p05",
            expected=(0.0, gap),
            cost_lo=gap * 0.5, cost_hi=gap * 1.5,
            severity="stop"))

    # --- стресс: сценарий, который не переживём ---------------------------
    fatal = [s for s in (rep.stress or []) if not s.get("survives")]
    if fatal:
        worst = min(fatal, key=lambda s: s.get("worst_balance", 0.0))
        loss = abs(float(worst.get("worst_balance", 0.0)))
        out.append(Finding(
            kind="liquidity",
            headline="Подготовить план на сценарий «%s»" % worst["scenario"],
            because=("в этом сценарии касса уходит в минус на периоде %s"
                     % worst.get("first_gap_period"),
                     "сценарий взят из диапазона, в котором рынок уже бывал"),
            metric="stress_worst_balance",
            expected=(-loss, 0.0),
            cost_lo=loss * 0.3, cost_hi=loss,
            severity="act"))

    # --- концентрация ------------------------------------------------------
    cl = rep.cluster or {}
    breached = [l for l in (cl.get("limits") or []) if l.get("breach")]
    if breached:
        excess = sum(float(l["current_exposure"]) - float(l["limit"])
                     for l in breached)
        out.append(Finding(
            kind="concentration",
            headline="Снизить концентрацию в %d сообществах заёмщиков"
                     % len(breached),
            because=("превышение лимита совокупно на %.0f" % excess,
                     "поштучный скоринг этот риск не видит принципиально"),
            metric="community_exposure_excess",
            expected=(0.0, excess),
            cost_lo=excess * 0.2, cost_hi=excess * 0.6,
            severity="act"))
    icc = cl.get("icc")
    if icc is not None and icc >= th["icc_high"] and cl.get("converged", True):
        out.append(Finding(
            kind="concentration",
            headline="Ввести лимит на сообщество заёмщиков",
            because=("доля риска, объяснённая окружением: %.0f%%" % (100 * icc),
                     "эта часть риска не снижается отбором отдельных заёмщиков"),
            metric="cluster_icc",
            expected=(0.0, float(icc)),
            cost_lo=vol * icc * 0.1, cost_hi=vol * icc * 0.3,
            severity="watch"))

    # --- качество скоринга -------------------------------------------------
    sc = rep.scoring or {}
    g, e = sc.get("gini_holdout"), sc.get("ece_holdout")
    if g is not None and g < th["gini_low"]:
        out.append(Finding(
            kind="scoring",
            headline="Пересобрать скоринговую карту: различающая способность низка",
            because=("Gini на отложенной по времени части: %.3f" % g,
                     "карта почти не отличает плохих от хороших"),
            metric="gini_holdout",
            expected=(float(g), th["gini_low"] + 0.1),
            cost_lo=vol * 0.01, cost_hi=vol * 0.04,
            severity="act"))
    if e is not None and e > th["ece_high"]:
        out.append(Finding(
            kind="scoring",
            headline="Перекалибровать вероятности: балл ранжирует, но врёт",
            because=("ошибка калибровки %.3f выше допустимой %.3f"
                     % (e, th["ece_high"]),
                     "резервы и лимиты считаются от вероятности, а не от ранга"),
            metric="ece_holdout",
            expected=(th["ece_high"], float(e)),
            cost_lo=vol * 0.005, cost_hi=vol * 0.02,
            severity="watch"))

    # --- качество данных ---------------------------------------------------
    cov = rep.coverage or {}
    share = cov.get("readable_share")
    if share is not None and share < th["coverage_low"]:
        out.append(Finding(
            kind="data",
            headline="Дозапросить выгрузку: поведенческие признаки не читаются",
            because=("признаки читаются у %.0f%% договоров" % (100 * share),
                     "это ограничение выгрузки, а не свойство портфеля"),
            metric="behaviour_coverage",
            expected=(float(share), th["coverage_low"] + 0.2),
            cost_lo=vol * 0.005, cost_hi=vol * 0.02,
            severity="watch"))

    # --- ухудшение винтажей ------------------------------------------------
    worsening = _vintage_trend(rep)
    if worsening is not None and worsening >= th["vintage_worsening"]:
        out.append(Finding(
            kind="vintage",
            headline="Разобрать ухудшение свежих когорт выдачи",
            because=("свежие когорты хуже старых на %.1f п.п. в одном возрасте"
                     % (100 * worsening),
                     "сравнение идёт в одинаковом возрасте, не в одну дату"),
            metric="vintage_gap",
            expected=(0.0, float(worsening)),
            cost_lo=vol * worsening * 0.5, cost_hi=vol * worsening * 1.5,
            severity="act"))
    return out


def _vintage_trend(rep: PortfolioReport) -> Optional[float]:
    """Насколько свежие когорты хуже старых в ОДИНАКОВОМ возрасте."""
    pts = (rep.vintages or {}).get("points") or []
    by_age: Dict[int, List[Tuple[str, float]]] = {}
    for p in pts:
        by_age.setdefault(int(p["age_months"]), []).append(
            (str(p["cohort"]), float(p["bad_rate"])))
    gaps: List[float] = []
    for age, rows in by_age.items():
        if len(rows) < 2:
            continue
        rows.sort()
        gaps.append(rows[-1][1] - rows[0][1])
    return max(gaps) if gaps else None


@dataclass
class DecisionSet:
    """Директивы, выпущенные по разбору."""

    directives: List[Dict[str, Any]] = field(default_factory=list)
    blocked: List[Dict[str, Any]] = field(default_factory=list)
    findings: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"n_directives": len(self.directives),
                "directives": self.directives, "blocked": self.blocked,
                "findings": self.findings, "note": self.note}


def issue(rep: PortfolioReport, *, policies: Sequence[Any] = (),
          mandate_secret: str = "", forecast_id: str = "",
          now: Optional[float] = None,
          thresholds: Optional[Dict[str, float]] = None) -> DecisionSet:
    """Выпустить директивы по разбору портфеля.

    ``forecast_id`` обязателен: директива без записанного прогноза — мнение,
    и конструктор :class:`iki.mandate.directive.Directive` её не создаст. Если
    разбор выполнялся без записи прогноза, директивы не выпускаются вовсе, и
    это сказано прямо.
    """
    from ..mandate.directive import InvalidDirective, from_action
    from ..mandate.policy import MandateCheck, Verdict, check

    now = time.time() if now is None else now
    ds = DecisionSet()
    fid = forecast_id or rep.forecast_id
    findings = find(rep, thresholds=thresholds)
    ds.findings = [f.to_dict() for f in findings]

    if not findings:
        ds.note = ("разбор не выявил ничего, что требует решения — это "
                   "нормальный исход, а не пустой отчёт")
        return ds
    if not fid:
        ds.note = ("прогноз не записан в леджер: директивы не выпускаются, "
                   "иначе их нечем будет проверить через месяц")
        return ds

    metrics = _metrics(rep)
    for i, f in enumerate(findings):
        chk: MandateCheck = (check(metrics, policies, secret=mandate_secret,
                                   now=now)
                             if policies and mandate_secret
                             else MandateCheck(Verdict.ADVISORY, [], [], []))
        if chk.verdict == Verdict.HARD_BLOCK:
            ds.blocked.append({**f.to_dict(),
                               "reason": "мандат запрещает: "
                                         + "; ".join(chk.reasons)})
            continue

        class _Action:
            title = f.headline

        try:
            d = from_action(_Action(), directive_id="MFI-%s-%d" % (f.kind, i),
                            forecast_id=fid, check=chk, metric=f.metric,
                            expected=f.expected,
                            cost_of_inaction=(f.cost_lo, f.cost_hi),
                            owner_role=OWNERS.get(f.kind, "head_of_risk"),
                            window_days=WINDOWS.get(f.kind, 30),
                            because=f.because, now=now)
        except InvalidDirective as e:
            ds.blocked.append({**f.to_dict(), "reason": str(e)})
            continue
        ds.directives.append({**d.to_dict(), "severity": f.severity})

    ds.directives.sort(key=lambda d: {"stop": 0, "act": 1,
                                      "watch": 2}.get(d["severity"], 3))
    ds.note = ("выпущено директив: %d, отклонено: %d"
               % (len(ds.directives), len(ds.blocked)))
    return ds


def _metrics(rep: PortfolioReport) -> Dict[str, float]:
    """Метрики разбора в форме, понятной мандату и триггерам."""
    out: Dict[str, float] = {}
    sc = rep.scoring or {}
    if sc.get("gini_holdout") is not None:
        out["gini_holdout"] = float(sc["gini_holdout"])
    if sc.get("ece_holdout") is not None:
        out["ece_holdout"] = float(sc["ece_holdout"])
    cov = rep.coverage or {}
    if cov.get("readable_share") is not None:
        out["behaviour_coverage"] = float(cov["readable_share"])
    cl = rep.cluster or {}
    if cl.get("icc") is not None:
        out["cluster_icc"] = float(cl["icc"])
    limits = cl.get("limits") or []
    if limits:
        top = max(float(l["current_exposure"]) for l in limits)
        total = sum(float(l["current_exposure"]) for l in limits) or 1.0
        out["top_community_share"] = top / total
    lq = rep.liquidity or {}
    if lq.get("first_gap"):
        out["liquidity_coverage"] = 0.0        # разрыв есть — покрытия нет
    return out


__all__ = ["Finding", "find", "DecisionSet", "issue", "THRESHOLDS", "WINDOWS",
           "OWNERS"]
