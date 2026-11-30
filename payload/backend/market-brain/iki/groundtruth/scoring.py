# -*- coding: utf-8 -*-
"""Скоринг МФО: скрытая долговая нагрузка, переводы мигрантов, ПДН.

Три вещи, которых нет в бюро и которые определяют риск на этом рынке:

1. **Скрытые параллельные займы.** Бюро видит не всё, а заёмщик о втором займе
   не сообщает. Но поведение платежей меняется: платёж дробится, приходит
   ровно в план вместо переплаты, привязывается к дню поступления денег.
   Это латентная переменная, оцениваемая EM: E-шаг — апостериор скрытого
   платежа по поведению, M-шаг — регрессия с этим апостериором.

2. **Сезонность переводов.** У сегмента, живущего переводами, эластичность
   просрочки к их потоку в разы выше. Значит лимиты по нему должны двигаться
   вместе с потоком, а не по годовому пересмотру политики.

3. **Достоверность заявленного дохода.** Заявленный доход — не измерение.
   Коэффициент достоверности калибруется по сегментам, где доход подтверждаем.

ИНВАРИАНТ: заёмщик с короткой историей получает ПРИОР СЕГМЕНТА С ШИРОКОЙ
дисперсией, а не ноль. Ноль означал бы «долгов нет» — ровно наоборот тому, как
устроен риск у нового клиента.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: минимум месяцев платёжной истории, ниже которого поведение не читается
MIN_HISTORY_MONTHS = 4

#: во сколько раз шире дисперсия приора у заёмщика без истории
UNKNOWN_VARIANCE_MULT = 4.0

#: сетка интегрирования апостериора скрытого платежа (в долях дохода)
_GRID = tuple(i / 40.0 for i in range(41))          # 0.000 … 1.000


@dataclass(frozen=True)
class BehaviorFeatures:
    """Поведенческие признаки платежей. ``None`` — признак не читается.

    Ноль и None здесь принципиально разные вещи: ноль дроблений — это
    наблюдение, отсутствие истории — нет. Заполнение None нулями создаёт
    ложный сигнал «идеальный плательщик» у каждого нового клиента.
    """

    months_observed: int = 0
    split_ratio: Optional[float] = None        # доля платежей, закрытых частями
    min_pay_switch: Optional[bool] = None      # переход в режим «ровно план»
    lag_from_inflow: Optional[float] = None    # дней от поступления до платежа
    pay_hour_entropy: Optional[float] = None
    channel_drift: Optional[float] = None

    def readable(self) -> bool:
        return (self.months_observed >= MIN_HISTORY_MONTHS
                and any(v is not None for v in
                        (self.split_ratio, self.min_pay_switch,
                         self.lag_from_inflow)))


@dataclass(frozen=True)
class LatentDebt:
    """Оценка скрытого платежа по параллельным займам, в долях дохода."""

    mean: float
    var: float
    from_prior_only: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"mean": round(self.mean, 4), "var": round(self.var, 5),
                "from_prior_only": self.from_prior_only, "note": self.note}


def _likelihood(b: BehaviorFeatures, d: float) -> float:
    """P(поведение | скрытый платёж d).

    Форма подобрана по смыслу, а не по данным (Stage 0, как коэффициенты
    продуктов в engine/products.py): чем выше скрытая нагрузка, тем вероятнее
    дробление, режим минимального платежа и короткий лаг от поступления денег.
    Калибруется позже на подвыборке рефинансирования, где реальная нагрузка
    известна из принесённых заёмщиком справок.
    """
    ll = 0.0
    if b.split_ratio is not None:
        expected = min(0.9, 0.05 + 1.6 * d)
        ll += -((b.split_ratio - expected) ** 2) / 0.05
    if b.min_pay_switch is not None:
        p = min(0.95, 0.10 + 1.8 * d)
        ll += math.log(p if b.min_pay_switch else (1.0 - p))
    if b.lag_from_inflow is not None:
        expected_lag = max(0.5, 9.0 - 14.0 * d)     # выше нагрузка → платит сразу
        ll += -((b.lag_from_inflow - expected_lag) ** 2) / 18.0
    return math.exp(max(-60.0, ll))


def estimate_latent_debt(b: BehaviorFeatures, prior_mean: float,
                         prior_sd: float) -> LatentDebt:
    """E-шаг: апостериор скрытого платежа по поведению и приору сегмента.

    Приор ``prior_mean`` — средняя закредитованность района/сегмента из
    агрегированной статистики. Заёмщик без читаемой истории получает приор
    с расширенной дисперсией и признаком ``from_prior_only``: дальше по цепочке
    это обязано быть видно, а не раствориться в числе.
    """
    if not b.readable():
        return LatentDebt(prior_mean, (prior_sd ** 2) * UNKNOWN_VARIANCE_MULT,
                          True,
                          "истории %d мес. < %d: оценка целиком из приора сегмента"
                          % (b.months_observed, MIN_HISTORY_MONTHS))
    num = den = 0.0
    sq = 0.0
    for d in _GRID:
        pr = math.exp(-((d - prior_mean) ** 2) / (2.0 * max(prior_sd, 1e-6) ** 2))
        w = _likelihood(b, d) * pr
        num += d * w
        sq += d * d * w
        den += w
    if den <= 0.0:
        return LatentDebt(prior_mean, (prior_sd ** 2) * UNKNOWN_VARIANCE_MULT,
                          True, "поведение не объясняется ни одной нагрузкой")
    mean = num / den
    var = max(sq / den - mean * mean, 1e-6)
    return LatentDebt(mean, var, False, "оценка по поведению платежей")


@dataclass
class LatentDebtModel:
    """M-шаг + сходимость EM. Несходимость выносится наружу, а не проглатывается."""

    coef: List[float]
    intercept: float
    converged: bool
    iters: int
    e_debt: List[float] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"coef": [round(c, 5) for c in self.coef],
                "intercept": round(self.intercept, 5),
                "converged": self.converged, "iters": self.iters}


def em_latent_debt(X: Sequence[Sequence[float]],
                   behaviors: Sequence[BehaviorFeatures],
                   y: Sequence[int], priors: Sequence[Tuple[float, float]],
                   *, n_iter: int = 30, tol: float = 1e-4,
                   lr: float = 0.3, l2: float = 0.05) -> LatentDebtModel:
    """EM: скрытый платёж как дополнительный регрессор дефолта.

    Модель, не сошедшаяся за ``n_iter``, возвращается с ``converged=False`` и
    в кредитный комитет не идёт. Молча вернуть последнюю итерацию значило бы
    выдать за оценку то, что ею не является.
    """
    k = (len(X[0]) if X else 0) + 1          # +1 — колонка E[D]
    w = [0.0] * k
    b = 0.0
    e_d: List[float] = []
    prev = None
    it = 0
    for it in range(1, n_iter + 1):
        e_d = [estimate_latent_debt(behaviors[i], priors[i][0], priors[i][1]).mean
               for i in range(len(behaviors))]
        rows = [list(X[i]) + [e_d[i]] for i in range(len(X))]
        for _ in range(120):
            gw = [0.0] * k
            gb = 0.0
            for xi, yi in zip(rows, y):
                zt = b + sum(w[j] * xi[j] for j in range(k))
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, zt))))
                err = p - yi
                for j in range(k):
                    gw[j] += err * xi[j]
                gb += err
            n = max(1, len(y))
            for j in range(k):
                w[j] -= lr * (gw[j] / n + l2 * w[j])
            b -= lr * gb / n
        cur = w + [b]
        if prev is not None and max(abs(cur[j] - prev[j]) for j in range(k + 1)) < tol:
            return LatentDebtModel(w[:-1] + [w[-1]], b, True, it, e_d)
        prev = cur
    return LatentDebtModel(w, b, False, it, e_d)


# ==========================================================================
# Переводы мигрантов
# ==========================================================================
@dataclass(frozen=True)
class RemittanceModel:
    """Связь потока переводов и просрочки. ``gamma`` — по лагам 1..3 месяца."""

    gamma: List[float]
    base: float
    migrant_multiplier: float
    n_obs: int

    def expected_income(self, segment_mean: float, has_migrant: bool,
                        flow_ratio: float) -> float:
        """Ожидаемый доход с учётом потока переводов относительно нормы."""
        mult = self.migrant_multiplier if has_migrant else 1.0
        return segment_mean * mult * max(0.0, flow_ratio)

    def stress_delta(self, flow_drop: float, has_migrant: bool) -> float:
        """Ожидаемый прирост просрочки при падении потока на ``flow_drop``.

        Для сегмента без переводов множитель равен единице, и эффект остаётся
        общерыночным — так и должно быть: связь есть у всех, но разной силы.
        """
        mult = self.migrant_multiplier if has_migrant else 1.0
        return sum(self.gamma) * flow_drop * mult


def fit_remittance(flows: Sequence[float], overdue: Sequence[float],
                   *, lags: int = 3) -> Optional[RemittanceModel]:
    """Оценить лаговую связь потока переводов и просрочки (МНК по разностям).

    Работает по ПРИРОСТАМ, а не уровням: и поток, и просрочка нестационарны,
    регрессия уровней даст высокий R² и ложную связь.
    """
    n = min(len(flows), len(overdue))
    if n < lags + 6:
        return None
    df = [flows[i] - flows[i - 1] for i in range(1, n)]
    do = [overdue[i] - overdue[i - 1] for i in range(1, n)]
    gamma: List[float] = []
    for L in range(1, lags + 1):
        xs = df[:len(df) - L]
        ys = do[L:]
        m = min(len(xs), len(ys))
        xs, ys = xs[:m], ys[:m]
        sxx = sum(x * x for x in xs)
        gamma.append(sum(x * y for x, y in zip(xs, ys)) / sxx if sxx > 1e-12 else 0.0)
    return RemittanceModel(gamma=gamma, base=sum(overdue) / n,
                           migrant_multiplier=3.0, n_obs=n)


# ==========================================================================
# ПДН
# ==========================================================================
@dataclass(frozen=True)
class DstiResult:
    value: float
    income_adjusted: float
    latent_payment: float
    from_prior_only: bool
    exceeds: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"dsti": round(self.value, 4),
                "income_adjusted": round(self.income_adjusted, 2),
                "latent_payment": round(self.latent_payment, 2),
                "from_prior_only": self.from_prior_only,
                "exceeds": self.exceeds, "note": self.note}


def dsti(*, our_payment: float, declared_income: float,
         income_credibility: float, latent: LatentDebt,
         remittance_income: float = 0.0, cap: float = 0.5) -> DstiResult:
    """ПДН с латентной компонентой и поправкой на достоверность дохода.

    Величина подставляется в существующий канал ядра
    ``Scenario.theta_afford_override`` — механика ужесточения порога доступности
    в движке уже есть, здесь считается её вход.
    """
    income = max(1.0, declared_income * max(0.0, min(1.0, income_credibility))
                 + max(0.0, remittance_income))
    latent_payment = latent.mean * income
    value = (our_payment + latent_payment) / income
    return DstiResult(value=value, income_adjusted=income,
                      latent_payment=latent_payment,
                      from_prior_only=latent.from_prior_only,
                      exceeds=value > cap,
                      note=latent.note)


__all__ = ["BehaviorFeatures", "LatentDebt", "estimate_latent_debt",
           "LatentDebtModel", "em_latent_debt", "RemittanceModel",
           "fit_remittance", "DstiResult", "dsti", "MIN_HISTORY_MONTHS"]
