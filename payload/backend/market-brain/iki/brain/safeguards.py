"""L3 — эпистемические предохранители: единый состязательный гейт (анти-самообман).

Каждый вывод «Мозга» проходит набор проверок из разных дисциплин. Знанием
(уровень ``reference``) становится только ВЫЖИВШИЙ вывод; провалившийся —
``retired``. Это единственная точка анти-самообмана: она собирает уже
существующие в Iki честные меры (robustness value, BH-FDR, conformal) в
переиспользуемый гейт, а не заменяет их «побольше книг».

Философия отказа: отсутствие теста ≠ прохождение. Проверка без входных данных
помечается ``tested=False`` (не блокирует, но и не засчитывается как успех).
Блокируют (ретайрят) только жёсткие провалы: неопровержимость (Поппер),
формальная ошибка (логика), грубое игнорирование базовой ставки.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from . import methods as M
from . import scm
from .schema import (Mechanism, CANDIDATE, REFERENCE, RETIRED, can_transition)


# severity: "info" (не тестировалось/справочно) | "warn" (записать) | "block" (ретайр)
@dataclass
class SafeguardResult:
    name: str
    discipline: int
    passed: bool
    severity: str = "info"
    tested: bool = True
    reason: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==========================================================================
# Отдельные предохранители: check(claim, context) -> SafeguardResult
# ==========================================================================
def _falsification(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    res = M.falsification_test(claim)
    return SafeguardResult("falsification", 2, res["passed"],
                           "block" if not res["passed"] else "info",
                           tested=True, reason=res["reason"],
                           evidence={"falsifier": res.get("falsifier")})


def _validity(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    arg = claim.get("argument")
    if not arg:
        return SafeguardResult("validity", 1, True, "info", tested=False,
                               reason="аргумент не задан в форме — проверка пропущена")
    res = M.validity_check(arg)
    return SafeguardResult("validity", 1, res["passed"],
                           "block" if not res["passed"] else "info",
                           tested=True, reason=res["reason"])


def _confounder_collider(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    t = claim.get("t_stat")
    df = claim.get("df") or claim.get("n")
    ev: Dict[str, Any] = {}
    ok = True
    reason_parts: List[str] = []
    tested = False
    if t is not None and df:
        rv = M.robustness_value(float(t), int(df))
        ev["robustness_value"] = round(rv, 4)
        tested = True
        if rv < 0.1:
            ok = False
            reason_parts.append(f"хрупко к скрытому конфаундеру (RV={rv:.3f}<0.1)")
        else:
            reason_parts.append(f"устойчиво к скрытому Z (RV={rv:.3f})")
    adj = claim.get("adjustment_set")
    edges = claim.get("edges") or ctx.get("edges")
    if adj is not None and edges:
        col = M.collider_warning(list(adj), [tuple(e) for e in edges])
        ev["collider"] = col
        tested = True
        if not col["passed"]:
            ok = False
            reason_parts.append(col["reason"])
    return SafeguardResult("confounder_collider", 3, ok,
                           "warn" if not ok else "info", tested=tested,
                           reason="; ".join(reason_parts) or "нет входных для теста",
                           evidence=ev)


def _base_rate(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    br = claim.get("base_rate")
    if not br:
        return SafeguardResult("base_rate", 4, True, "info", tested=False,
                               reason="референс-класс не задан — проверка пропущена")
    post = M.base_rate_prior(br.get("successes", 0), br.get("trials", 0),
                             br.get("prior_a", 1.0), br.get("prior_b", 1.0))
    asserted = claim.get("asserted_probability")
    ok = True
    reason = f"постериор base rate={post['posterior_mean']:.3f}"
    sev = "info"
    if asserted is not None and abs(asserted - post["posterior_mean"]) > 0.4:
        ok = False
        sev = "block"
        reason += f"; заявленная вероятность {asserted:.2f} грубо игнорирует базовую ставку"
    return SafeguardResult("base_rate", 4, ok, sev, tested=True, reason=reason,
                           evidence={"posterior": post})


def _overfit(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    n = claim.get("n") or claim.get("n_support")
    sd = claim.get("magnitude_sd")
    ok = True
    reason_parts: List[str] = []
    tested = False
    if n is not None:
        tested = True
        if int(n) < 30:
            ok = False
            reason_parts.append(f"мало наблюдений (n={n}<30) — риск переобучения")
        else:
            reason_parts.append(f"опора n={n}")
    if sd is not None and claim.get("magnitude") is not None:
        mag = abs(float(claim["magnitude"]))
        if mag > 1e-9 and float(sd) > mag:
            tested = True
            reason_parts.append(f"неопределённость приора > величины (sd={sd}>|{mag:.3f}|)")
    return SafeguardResult("overfit", 6, ok, "warn" if not ok else "info",
                           tested=tested,
                           reason="; ".join(reason_parts) or "нет входных для теста")


def _goodhart(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    proxy = claim.get("proxy_series")
    target = claim.get("target_series")
    if not proxy or not target:
        return SafeguardResult("goodhart", 5, True, "info", tested=False,
                               reason="нет пар прокси/цель — проверка пропущена")
    res = M.goodhart_detector(list(proxy), list(target))
    return SafeguardResult("goodhart", 5, res["passed"],
                           "warn" if not res["passed"] else "info", tested=True,
                           reason=res["reason"], evidence=res)


def _identifiability(claim: Dict[str, Any], ctx: Dict[str, Any]) -> SafeguardResult:
    cause = claim.get("cause_key")
    effect = claim.get("effect_key")
    if not cause or not effect:
        return SafeguardResult("identifiability", 3, True, "info", tested=False,
                               reason="причина/следствие не заданы — проверка пропущена")
    res = scm.identify(cause, effect, claim.get("edges") or ctx.get("edges"))
    # не идентифицируемо → не блок, а пометка: хранится как ассоциация, не как do-эффект
    return SafeguardResult("identifiability", 3, res["identifiable"],
                           "warn" if not res["identifiable"] else "info",
                           tested=True, reason=res["reason"],
                           evidence={"criterion": res["criterion"],
                                     "adjustment_set": res.get("adjustment_set", [])})


_SAFEGUARDS = [_falsification, _validity, _confounder_collider, _base_rate,
               _overfit, _goodhart, _identifiability]


# ==========================================================================
# Вердикт гейта
# ==========================================================================
@dataclass
class Verdict:
    passed: bool
    level: str                      # REFERENCE (выжил) | RETIRED (провалил)
    results: List[SafeguardResult] = field(default_factory=list)
    blocking: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"passed": self.passed, "level": self.level,
                "results": [r.to_dict() for r in self.results],
                "blocking": list(self.blocking), "warnings": list(self.warnings)}


def run_gauntlet(claim: Dict[str, Any],
                 context: Optional[Dict[str, Any]] = None) -> Verdict:
    """Прогнать вывод через все предохранители. Блок-провал → RETIRED, иначе REFERENCE."""
    ctx = context or {}
    results = [chk(claim, ctx) for chk in _SAFEGUARDS]
    blocking = [r.name for r in results if not r.passed and r.severity == "block"]
    warnings = [r.name for r in results if not r.passed and r.severity == "warn"]
    passed = not blocking
    return Verdict(passed=passed,
                   level=REFERENCE if passed else RETIRED,
                   results=results, blocking=blocking, warnings=warnings)


# ==========================================================================
# Скрининг механизма: candidate → reference | retired
# ==========================================================================
def mechanism_to_claim(mech: Mechanism,
                       context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Построить проверяемый claim из механизма.

    Ключевое: направленный приор (sign≠0) на наблюдаемом следствии ФАЛЬСИФИЦИРУЕМ —
    исход, противоречащий знаку, его опроверг бы. Приор без направления — нет."""
    observable = bool(mech.effect_key)
    falsifier = None
    if mech.sign != 0 and observable:
        direction = "рост" if mech.sign > 0 else "снижение"
        falsifier = (f"наблюдаемое {mech.effect_key} движется ПРОТИВ приора "
                     f"({direction}) при изменении {mech.cause_key}")
    claim: Dict[str, Any] = {
        "id": mech.id,
        "cause_key": mech.cause_key, "effect_key": mech.effect_key,
        "sign": mech.sign, "magnitude": mech.magnitude,
        "magnitude_sd": mech.magnitude_sd,
        "falsifier": falsifier, "metric": mech.effect_key,
    }
    if context and context.get("edges"):
        claim["edges"] = context["edges"]
    return claim


def screen_mechanism(mech: Mechanism,
                     context: Optional[Dict[str, Any]] = None) -> Mechanism:
    """Прогнать механизм через гейт и вернуть НОВЫЙ механизм с обновлённым уровнем.

    Двигаем только candidate (иммутабельность лестницы). reference/promoted не
    трогаем (промоция reference→promoted — дело L4 на исходах, не предохранителей)."""
    if mech.confidence != CANDIDATE:
        return mech
    verdict = run_gauntlet(mechanism_to_claim(mech, context), context)
    new_level = verdict.level
    if not can_transition(CANDIDATE, new_level):     # страховка инварианта лестницы
        new_level = RETIRED
    out = Mechanism.from_dict(mech.to_dict())
    out.confidence = new_level
    out.safeguard_report = verdict.to_dict()
    if new_level == REFERENCE:
        out.provenance.verified_by = "safeguards"
    return out


def screen_graph(mechs: List[Mechanism],
                 context: Optional[Dict[str, Any]] = None) -> List[Mechanism]:
    """Скрининг всего графа: возвращает механизмы с проставленными уровнями."""
    return [screen_mechanism(m, context) for m in mechs]


__all__ = ["SafeguardResult", "Verdict", "run_gauntlet", "screen_mechanism",
           "screen_graph", "mechanism_to_claim"]
