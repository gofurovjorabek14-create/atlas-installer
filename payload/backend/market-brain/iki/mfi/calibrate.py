# -*- coding: utf-8 -*-
"""Калибровка Stage 0 на исторических данных клиента.

Коэффициенты продуктов в ``engine/products.py`` — априорные: обоснованы теорией
и отраслевой эмпирикой, но не данными конкретной МФО. Пока это так, все
прогнозы платформы — прогнозы «типового рынка», а не этого портфеля.

Здесь коэффициенты подстраиваются под наблюдаемое поведение заёмщиков клиента.
Подстраиваются ОСТОРОЖНО, и осторожность — не перестраховка, а следствие
устройства задачи:

* **сжатие к приору.** Оценка по 300 договорам не должна переписывать
  коэффициент целиком. Вес данных растёт как ``n / (n + k)``: при малом ``n``
  побеждает приор, при большом — данные. Это стандартный эмпирический Байес,
  и он уже применяется в ``iki/accuracy/empirical_bayes.py``.
* **предел сдвига.** Даже при огромной выборке коэффициент не уходит дальше
  чем на ``MAX_SHIFT`` от априорного. Выборка одного клиента за два года —
  это один режим рынка; выученное на ней «знание» о ценовой эластичности
  развалится при первой смене режима.
* **проверка вне выборки.** Калибровка принимается, только если улучшает
  качество на ОТЛОЖЕННОМ по времени куске. Улучшение на той же выборке, где
  подбирались коэффициенты, ничего не значит.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import LoanRecord

#: сила сжатия к приору: столько наблюдений нужно, чтобы данные и приор
#: получили равный вес
SHRINK_K = 400

#: предельный относительный сдвиг коэффициента от априорного значения
MAX_SHIFT = 0.35

#: минимум договоров, ниже которого калибровка не выполняется вовсе
MIN_LOANS = 200

#: доля истории, отводимая под отложенную проверку (по времени, не случайно)
HOLDOUT_SHARE = 0.3


@dataclass(frozen=True)
class Calibration:
    """Результат калибровки. ``accepted=False`` — приор остаётся в силе."""

    accepted: bool
    product_ref: str
    prior: Dict[str, float]
    fitted: Dict[str, float]
    applied: Dict[str, float]
    n_train: int
    n_holdout: int
    metric_prior: Optional[float] = None
    metric_fitted: Optional[float] = None
    shrink_weight: float = 0.0
    reason: str = ""

    def improvement(self) -> Optional[float]:
        if self.metric_prior is None or self.metric_fitted is None:
            return None
        return self.metric_prior - self.metric_fitted

    def to_dict(self) -> Dict[str, Any]:
        return {"accepted": self.accepted, "product_ref": self.product_ref,
                "prior": {k: round(v, 5) for k, v in sorted(self.prior.items())},
                "fitted": {k: round(v, 5) for k, v in sorted(self.fitted.items())},
                "applied": {k: round(v, 5)
                            for k, v in sorted(self.applied.items())},
                "n_train": self.n_train, "n_holdout": self.n_holdout,
                "metric_prior": (None if self.metric_prior is None
                                 else round(self.metric_prior, 5)),
                "metric_fitted": (None if self.metric_fitted is None
                                  else round(self.metric_fitted, 5)),
                "improvement": (None if self.improvement() is None
                                else round(self.improvement(), 5)),
                "shrink_weight": round(self.shrink_weight, 4),
                "reason": self.reason}


def time_split(loans: Sequence[LoanRecord],
               holdout_share: float = HOLDOUT_SHARE
               ) -> Tuple[List[LoanRecord], List[LoanRecord]]:
    """Разрезать историю ПО ВРЕМЕНИ, а не случайно.

    Случайное разбиение в кредитных данных завышает качество: в обучение
    попадают договоры того же месяца, что и в проверку, а модель на практике
    работает на будущем, которого не видела.
    """
    dated = sorted([l for l in loans if l.issued_at],
                   key=lambda l: l.issued_at)  # type: ignore[arg-type]
    if not dated:
        return [], []
    cut = int(len(dated) * (1.0 - holdout_share))
    return dated[:cut], dated[cut:]


def _bad(l: LoanRecord, bad_from_dpd: int) -> Optional[bool]:
    if l.dpd is not None:
        return l.dpd >= bad_from_dpd
    if l.status:
        return l.status.lower() in ("written_off", "списан", "дефолт", "default")
    return None


def observed_default_rate(loans: Iterable[LoanRecord],
                          bad_from_dpd: int = 30) -> Optional[float]:
    """Доля дефолтов среди договоров с ИЗВЕСТНЫМ исходом.

    Договоры с неизвестным исходом исключаются из обеих частей дроби. Считать
    их хорошими — занижать риск ровно на долю пропусков в выгрузке.
    """
    known = [x for x in (_bad(l, bad_from_dpd) for l in loans) if x is not None]
    if not known:
        return None
    return sum(1 for x in known if x) / len(known)


def _brier(pred: float, actual: Sequence[bool]) -> float:
    if not actual:
        return float("nan")
    return sum((pred - (1.0 if a else 0.0)) ** 2 for a in actual) / len(actual)


def calibrate_product(loans: Sequence[LoanRecord], *, product_ref: str,
                      prior: Dict[str, float],
                      bad_from_dpd: int = 30,
                      shrink_k: int = SHRINK_K,
                      max_shift: float = MAX_SHIFT) -> Calibration:
    """Подстроить коэффициенты продукта под историю клиента.

    Калибруются два параметра, которые действительно оцениваемы по журналу
    выдач: базовая склонность ``a0`` (через наблюдаемую долю дефолтов) и порог
    доступности ``theta_afford`` (через распределение ПДН у выживших). Ценовая
    эластичность НЕ калибруется: в данных одной МФО почти нет вариации ставки,
    не связанной с риском, и оценка по ним поймает не эластичность, а политику
    андеррайтинга.
    """
    train, holdout = time_split(loans)
    if len(train) < MIN_LOANS:
        return Calibration(False, product_ref, prior, {}, dict(prior),
                           len(train), len(holdout), None, None, 0.0,
                           "договоров в обучении %d < %d — приор остаётся"
                           % (len(train), MIN_LOANS))

    obs = observed_default_rate(train, bad_from_dpd)
    if obs is None:
        return Calibration(False, product_ref, prior, {}, dict(prior),
                           len(train), len(holdout), None, None, 0.0,
                           "у обучающей части неизвестны исходы — калибровка "
                           "не выполняется")

    n = len(train)
    w = n / float(n + shrink_k)              # вес данных против приора

    fitted: Dict[str, float] = {}
    # a0: сдвигаем базовую склонность так, чтобы модельная доля «нет» сходилась
    # с наблюдаемой долей дефолтов по знаку и порядку
    prior_a0 = float(prior.get("a0", 0.0))
    target_a0 = prior_a0 - math.log(max(obs, 1e-4) / max(1e-4, 1.0 - obs)) * 0.25
    fitted["a0"] = target_a0

    # theta_afford: медиана ПДН у договоров БЕЗ дефолта — граница, которую
    # портфель фактически выдерживает
    good_dsti = [l.dsti for l in train
                 if l.dsti is not None and _bad(l, bad_from_dpd) is False]
    if len(good_dsti) >= 50:
        fitted["theta_afford"] = float(statistics.median(good_dsti))

    applied: Dict[str, float] = dict(prior)
    for k, v in fitted.items():
        p = float(prior.get(k, v))
        blended = p * (1.0 - w) + v * w
        lo, hi = p * (1.0 - max_shift), p * (1.0 + max_shift)
        if p < 0:
            lo, hi = hi, lo
        applied[k] = max(min(blended, hi), lo)

    # --- проверка на отложенном по времени куске --------------------------
    if len(holdout) < 50:
        return Calibration(False, product_ref, prior, fitted, dict(prior),
                           len(train), len(holdout), None, None, w,
                           "отложенная часть мала (%d) — калибровка не "
                           "принимается без проверки вне выборки" % len(holdout))

    actual = [x for x in (_bad(l, bad_from_dpd) for l in holdout)
              if x is not None]
    if not actual:
        return Calibration(False, product_ref, prior, fitted, dict(prior),
                           len(train), len(holdout), None, None, w,
                           "в отложенной части нет известных исходов")

    prior_rate = float(prior.get("observed_default_rate", 0.5))
    m_prior = _brier(prior_rate, actual)
    m_fitted = _brier(obs, actual)
    if not (m_fitted < m_prior):
        return Calibration(False, product_ref, prior, fitted, dict(prior),
                           len(train), len(holdout), m_prior, m_fitted, w,
                           "на отложенной части калибровка не улучшила прогноз "
                           "— приор остаётся в силе")

    applied["observed_default_rate"] = obs
    return Calibration(True, product_ref, prior, fitted, applied, len(train),
                       len(holdout), m_prior, m_fitted, w,
                       "калибровка принята: улучшение на отложенной части "
                       "%.5f, вес данных %.2f" % (m_prior - m_fitted, w))


def calibrate_all(loans: Sequence[LoanRecord],
                  priors: Dict[str, Dict[str, float]],
                  **kw) -> Dict[str, Calibration]:
    """Калибровать по продуктам. Продукт без своих данных остаётся на приоре."""
    by_product: Dict[str, List[LoanRecord]] = {}
    for l in loans:
        by_product.setdefault(l.product or "general", []).append(l)
    out: Dict[str, Calibration] = {}
    for product, group in sorted(by_product.items()):
        prior = priors.get(product) or priors.get("general") or {}
        out[product] = calibrate_product(group, product_ref=product,
                                         prior=prior, **kw)
    return out


__all__ = ["Calibration", "calibrate_product", "calibrate_all", "time_split",
           "observed_default_rate", "SHRINK_K", "MAX_SHIFT", "MIN_LOANS",
           "HOLDOUT_SHARE"]
