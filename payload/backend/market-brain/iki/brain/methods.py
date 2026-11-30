"""Библиотека методов (L0) — исполняемые, детерминированные, по дисциплинам.

Метод — это КОД (верифицируется тестами, не исходами), в отличие от механизма
(данные/приор, верифицируется предохранителями и исходами). Провенанс книги —
документирующий: он фиксирует происхождение метода, но в вычислении не участвует.

Многие методы переиспользуют уже существующие честные меры Iki (robustness value
Чинелли–Хазлетта, BH-FDR из ``causal.discovery``; conformal/reliability из
``accuracy``) — «Мозг» их связывает, а не заменяет.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Tuple

from .schema import MethodSpec, Provenance


# ==========================================================================
# Дисциплина 3/6 — сила скрытого конфаундера (Cinelli–Hazlett) и множественность
# ==========================================================================
def robustness_value(t_stat: float, df: int) -> float:
    """RV: доля дисперсии, которую должен объяснить скрытый Z, чтобы обнулить
    эффект. Малый RV → вывод хрупок. Переиспользует реализацию discovery."""
    from ..causal.discovery import _robustness_value
    return _robustness_value(float(t_stat), int(df))


def bh_fdr(pvals: List[float], alpha: float = 0.1) -> Tuple[List[float], float]:
    """Benjamini–Hochberg q-значения + ожидаемое число ложных открытий."""
    from ..causal.discovery import _bh_fdr
    return _bh_fdr([float(p) for p in pvals], alpha)


# ==========================================================================
# Дисциплина 4/16 — байесов base rate (Beta–Binomial), защита от base-rate neglect
# ==========================================================================
def base_rate_prior(successes: int, trials: int,
                    prior_a: float = 1.0, prior_b: float = 1.0
                    ) -> Dict[str, float]:
    """Постериорная доля события с учётом базовой ставки (сопряжённый Beta).

    Без наблюдений возвращает априор (референс-класс), а не 0/1 — прямая защита
    от игнорирования базовой ставки (Канеман; История как референс-класс)."""
    a = prior_a + max(0, int(successes))
    b = prior_b + max(0, int(trials) - int(successes))
    mean = a / (a + b)
    var = (a * b) / ((a + b) ** 2 * (a + b + 1))
    return {"posterior_mean": mean, "posterior_sd": math.sqrt(var),
            "a": a, "b": b, "n": int(trials)}


# ==========================================================================
# Дисциплина 2 — фальсифицируемость (Поппер): есть ли риск-тест, опровергающий вывод
# ==========================================================================
def falsification_test(claim: Dict[str, Any]) -> Dict[str, Any]:
    """Демаркация Поппера: вывод научен, только если задан наблюдаемый исход,
    который его ОПРОВЕРГ БЫ. Нет такого — вывод неопровержим (fail)."""
    falsifier = claim.get("falsifier") or claim.get("risky_prediction")
    observable = bool(claim.get("observable_metric") or claim.get("metric"))
    passed = bool(falsifier) and observable
    return {"passed": passed,
            "reason": ("задан опровергающий исход и наблюдаемая метрика"
                       if passed else
                       "нет риск-теста/наблюдаемой метрики — вывод неопровержим"),
            "falsifier": falsifier}


# ==========================================================================
# Дисциплина 5 — детектор Goodhart: прокси-метрика расходится с истинной целью
# ==========================================================================
def goodhart_detector(proxy: List[float], target: List[float],
                      window: int = 3) -> Dict[str, Any]:
    """Сравнивает корреляцию прокси и цели на ранней и поздней части ряда.
    Падение корреляции → метрика начала оптимизироваться сама по себе."""
    n = min(len(proxy), len(target))
    if n < 2 * window:
        return {"passed": True, "reason": "недостаточно данных", "decay": 0.0}
    early = _pearson(proxy[:window], target[:window])
    late = _pearson(proxy[-window:], target[-window:])
    decay = early - late
    passed = decay < 0.5           # значимое расхождение прокси↔цель
    return {"passed": passed, "early_corr": early, "late_corr": late,
            "decay": decay,
            "reason": ("прокси всё ещё отражает цель" if passed
                       else "прокси оторвался от цели (эффект Goodhart)")}


def _pearson(x: List[float], y: List[float]) -> float:
    n = min(len(x), len(y))
    if n < 2:
        return 0.0
    mx = sum(x[:n]) / n
    my = sum(y[:n]) / n
    sxy = sum((x[i] - mx) * (y[i] - my) for i in range(n))
    sxx = sum((x[i] - mx) ** 2 for i in range(n))
    syy = sum((y[i] - my) ** 2 for i in range(n))
    if sxx <= 1e-12 or syy <= 1e-12:
        return 0.0
    return sxy / math.sqrt(sxx * syy)


# ==========================================================================
# Дисциплина 7 — точки рычага (Медоуз): где вмешательство даёт наибольший сдвиг
# ==========================================================================
def leverage_points(sensitivities: Dict[str, float], top_k: int = 3
                    ) -> List[Tuple[str, float]]:
    """Ранжирует рычаги по абсолютному влиянию на сток (|∂effect/∂lever|).
    Возвращает top_k точек наибольшего рычага — где система податлива."""
    ranked = sorted(sensitivities.items(), key=lambda kv: -abs(kv[1]))
    return ranked[:max(1, top_k)]


# ==========================================================================
# Дисциплина 1 — валидность вывода (логика): детектор частых формальных ошибок
# ==========================================================================
def validity_check(argument: Dict[str, Any]) -> Dict[str, Any]:
    """Грубая проверка формы аргумента на классические ошибки.

    Модель аргумента: {"form": "modus_ponens"|"affirming_consequent"|
    "denying_antecedent"|"modus_tollens", ...}. Ловит два инвалидных паттерна
    (утверждение консеквента / отрицание антецедента)."""
    form = argument.get("form", "")
    invalid = {"affirming_consequent", "denying_antecedent"}
    valid_forms = {"modus_ponens", "modus_tollens"}
    if form in invalid:
        return {"passed": False, "form": form,
                "reason": f"формальная ошибка: {form}"}
    if form in valid_forms:
        return {"passed": True, "form": form, "reason": "валидная форма вывода"}
    return {"passed": True, "form": form or "unknown",
            "reason": "форма не распознана — структурная ошибка не выявлена"}


# ==========================================================================
# Дисциплина 3 — предупреждение о коллайдере (Pearl): не кондиционируем ли на нём
# ==========================================================================
def collider_warning(adjustment_set: List[str],
                     edges: List[Tuple[str, str]]) -> Dict[str, Any]:
    """Коллайдер = узел с ≥2 входящими рёбрами. Кондиционирование на коллайдере
    (или его потомке) открывает ложный путь — предупреждаем."""
    indeg: Dict[str, int] = {}
    for _src, dst in edges:
        indeg[dst] = indeg.get(dst, 0) + 1
    colliders = {n for n, d in indeg.items() if d >= 2}
    hit = [n for n in adjustment_set if n in colliders]
    return {"passed": not hit, "colliders_in_set": hit,
            "reason": ("в скорректированном множестве нет коллайдеров" if not hit
                       else f"кондиционирование на коллайдере(ах): {hit}")}


# ==========================================================================
# Реестр методов
# ==========================================================================
class MethodRegistry:
    """Реестр исполняемых методов, тегированных дисциплиной/ролью/провенансом."""

    def __init__(self) -> None:
        self._specs: Dict[str, MethodSpec] = {}
        self._fns: Dict[str, Callable[..., Any]] = {}

    def register(self, spec: MethodSpec, fn: Callable[..., Any]) -> None:
        self._specs[spec.name] = spec
        self._fns[spec.name] = fn

    def get(self, name: str) -> Tuple[MethodSpec, Callable[..., Any]]:
        return self._specs[name], self._fns[name]

    def call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        return self._fns[name](*args, **kwargs)

    def by_discipline(self, discipline: int) -> List[MethodSpec]:
        return [s for s in self._specs.values() if s.discipline == discipline]

    def specs(self) -> List[MethodSpec]:
        return sorted(self._specs.values(), key=lambda s: (s.discipline, s.name))

    def __contains__(self, name: str) -> bool:
        return name in self._specs


def _prov(book: str) -> Provenance:
    return Provenance(origin="code_theory", source_ref=book, extractor="human")


def build_default_registry() -> MethodRegistry:
    """Seed-набор методов «Мозга» (код; книга — провенанс происхождения)."""
    r = MethodRegistry()
    r.register(MethodSpec("robustness_value", 3, "brain.methods.robustness_value",
                          "safeguard", _prov("Cinelli & Hazlett 2020")),
               robustness_value)
    r.register(MethodSpec("bh_fdr", 6, "brain.methods.bh_fdr",
                          "safeguard", _prov("Benjamini & Hochberg 1995")),
               bh_fdr)
    r.register(MethodSpec("base_rate_prior", 4, "brain.methods.base_rate_prior",
                          "method", _prov("Gelman et al., Bayesian Data Analysis")),
               base_rate_prior)
    r.register(MethodSpec("falsification_test", 2, "brain.methods.falsification_test",
                          "safeguard", _prov("Popper 1959, Logic of Scientific Discovery")),
               falsification_test)
    r.register(MethodSpec("goodhart_detector", 5, "brain.methods.goodhart_detector",
                          "safeguard", _prov("Meadows 2008; Complex Adaptive Systems")),
               goodhart_detector)
    r.register(MethodSpec("leverage_points", 7, "brain.methods.leverage_points",
                          "method", _prov("Meadows 2008, Thinking in Systems")),
               leverage_points)
    r.register(MethodSpec("validity_check", 1, "brain.methods.validity_check",
                          "safeguard", _prov("Aristotle, Organon; Enderton")),
               validity_check)
    r.register(MethodSpec("collider_warning", 3, "brain.methods.collider_warning",
                          "safeguard", _prov("Pearl 2009, Causality")),
               collider_warning)
    return r


__all__ = [
    "MethodRegistry", "build_default_registry",
    "robustness_value", "bh_fdr", "base_rate_prior", "falsification_test",
    "goodhart_detector", "leverage_points", "validity_check", "collider_warning",
]
