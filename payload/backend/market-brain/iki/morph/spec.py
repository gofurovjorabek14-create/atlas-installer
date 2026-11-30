# -*- coding: utf-8 -*-
"""Описание агента, мира и плана прогона — и их проверка.

Модель возвращает JSON. Здесь он превращается в план, который движок способен
считать, а всё, что модель напутала, отсеивается ЯВНО: неизвестная сила,
несуществующее поле, коэффициент в миллион, тридцать тысяч агентов на слабой
машине. Каждое такое отсечение попадает в :attr:`MorphPlan.warnings` и потом в
отчёт.

Это важнее, чем кажется. Молча поправленный план даёт правдоподобную симуляцию
с неизвестно какими допущениями — а по ней принимают решение. Список правок
рядом с результатом превращает «система так посчитала» в «система посчитала
так, потому что вот это пришлось поджать».

Целевая функция агента — не украшение. Агент, у которого она задана, каждый шаг
подстраивает своё усилие: стало лучше по цели — двигается в ту же сторону,
стало хуже — разворачивается. Поэтому «корпорация, максимизирующая объём» и
«тело, которому всё равно» ведут себя по-разному при одних и тех же силах.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .catalog import (CATALOG, FIELD_MEANING, LEARNED, STATE_FIELDS,
                      WORLD_FIELDS, Primitive)

#: сколько разных видов агентов допускается в одном прогоне
MAX_KINDS = 6

#: сколько агентов всего. Предел есть всегда: прогон идёт на машине клиента,
#: пока он ждёт ответа, и «десять тысяч агентов на сто шагов» — это не более
#: точная модель, а минута тишины в интерфейсе.
MAX_AGENTS = 2000

#: сколько шагов симуляции
MAX_STEPS = 240

#: сколько сил на одного агента. Больше шести — это не модель, а подгонка:
#: любую кривую можно повторить, если разрешить достаточно слагаемых.
MAX_RULES = 6


# ==========================================================================
# Целевые функции
# ==========================================================================
def _obj_max_level(s: Dict[str, float]) -> float:
    return s["level"]


def _obj_min_stress(s: Dict[str, float]) -> float:
    return -s["stress"]


def _obj_survive(s: Dict[str, float]) -> float:
    return s["stock"]


def _obj_adopt(s: Dict[str, float]) -> float:
    return s["activation"]


def _obj_none(s: Dict[str, float]) -> float:
    return 0.0


#: закрытый список целей. Модель выбирает из него и не может задать свою:
#: произвольная цель — это произвольный код в сердце симуляции.
OBJECTIVES: Dict[str, Callable[[Dict[str, float]], float]] = {
    "none": _obj_none,
    "maximize_level": _obj_max_level,
    "minimize_stress": _obj_min_stress,
    "survive": _obj_survive,
    "maximize_adoption": _obj_adopt,
}

OBJECTIVE_MEANING: Dict[str, str] = {
    "none": "цели нет — агент просто подчиняется силам (физическое тело)",
    "maximize_level": "наращивать величину (объём, долю, координату)",
    "minimize_stress": "снижать нагрузку (риск, долг, дозу)",
    "survive": "не дать запасу упасть до нуля (ликвидность, топливо)",
    "maximize_adoption": "добиваться включённости (принятие, охват)",
}

#: в каких пределах агенту разрешено менять своё усилие. Узкий коридор
#: намеренно: цель должна подкручивать поведение, а не отменять физику.
EFFORT_LOW, EFFORT_HIGH = 0.5, 1.5


# ==========================================================================
# Правило
# ==========================================================================
@dataclass
class RuleRef:
    """Ссылка на силу из каталога с настроенными коэффициентами."""

    primitive: str
    params: Dict[str, float] = field(default_factory=dict)
    weight: float = 1.0
    formula_gap: str = ""      # только для силы «learned»
    writes: str = "flow"       # куда пишет выученная формула

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"primitive": self.primitive,
                             "params": dict(self.params),
                             "weight": round(self.weight, 6)}
        if self.primitive == LEARNED:
            d["formula_gap"] = self.formula_gap
            d["writes"] = self.writes
        return d


@dataclass
class ResolvedRule:
    """Правило, готовое к счёту: сила найдена, коэффициенты поджаты."""

    name: str
    weight: float = 1.0
    params: Dict[str, float] = field(default_factory=dict)
    primitive: Optional[Primitive] = None
    formula: Any = None                     # SafeFormula для «learned»
    writes: str = "flow"


# ==========================================================================
# Агент
# ==========================================================================
@dataclass
class AgentSpec:
    """Вид агента: кто это, сколько их, из чего состоят и чего добиваются.

    ``nature`` — свободный текст модели: «гравитационное поле», «филиал
    конкурента», «поток заявок». Он идёт только в отчёт и НЕ участвует в счёте:
    считают силы, а не название.
    """

    label: str = "агент"
    nature: str = ""
    count: int = 1
    state: Dict[str, float] = field(default_factory=dict)
    spread: Dict[str, float] = field(default_factory=dict)
    rules: List[RuleRef] = field(default_factory=list)
    objective: str = "none"

    def to_dict(self) -> Dict[str, Any]:
        return {"label": self.label, "nature": self.nature, "count": self.count,
                "state": {k: round(v, 6) for k, v in self.state.items()},
                "spread": {k: round(v, 6) for k, v in self.spread.items()},
                "objective": self.objective,
                "rules": [r.to_dict() for r in self.rules]}


@dataclass
class WorldSpec:
    """Обстановка: сколько шагов, с каким зерном, что приходит извне."""

    steps: int = 60
    seed: int = 0
    center: float = 0.0
    price: float = 1.0
    shock: List[float] = field(default_factory=list)
    note: str = ""

    def shock_at(self, step: int) -> float:
        if not self.shock:
            return 0.0
        return self.shock[min(step, len(self.shock) - 1)]

    def to_dict(self) -> Dict[str, Any]:
        return {"steps": self.steps, "seed": self.seed, "center": self.center,
                "price": self.price, "shock": [round(x, 6) for x in self.shock],
                "note": self.note}


@dataclass
class MorphPlan:
    """Что именно будет посчитано. План — единственный вход в симуляцию."""

    question: str = ""
    agents: List[AgentSpec] = field(default_factory=list)
    world: WorldSpec = field(default_factory=WorldSpec)
    readout: str = "level"
    note: str = ""
    by: str = "эвристика"
    warnings: List[str] = field(default_factory=list)

    def population(self) -> int:
        return sum(a.count for a in self.agents)

    def to_spec(self) -> Dict[str, Any]:
        """План в том же виде, в каком его присылает модель.

        Отдельный метод от :meth:`to_dict` нужен по существу: ``to_dict``
        собирает отчёт для человека, с русскими подписями, и обратно в план он
        не разбирается. Заготовка же обязана разбираться обратно ТЕМ ЖЕ
        проверяющим — иначе она молча не находится, платформа каждый раз
        собирает мир заново, а по журналу всё выглядит исправным.

        ``note`` сюда НЕ входит намеренно. Он описывает конкретный прогон («мир
        собран по словам вопроса», «заготовка по прошлому вопросу такому-то») и
        меняется от раза к разу. Если считать его частью мира, один и тот же
        мир каждый раз опознавался бы как новый, и заготовка никогда не набрала
        бы повторных попаданий.
        """
        return {"agents": [a.to_dict() for a in self.agents],
                "world": self.world.to_dict(), "readout": self.readout}

    def to_dict(self) -> Dict[str, Any]:
        return {"вопрос": self.question, "кто собрал": self.by,
                "показатель": self.readout,
                "агенты": [a.to_dict() for a in self.agents],
                "мир": self.world.to_dict(), "особи": self.population(),
                "примечание": self.note, "правки": list(self.warnings)}


# ==========================================================================
# Проверка
# ==========================================================================
def _num(value: Any, default: float = 0.0) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def validate_rule(raw: Any, warnings: List[str], *, where: str = ""
                  ) -> Optional[RuleRef]:
    """Превратить кусок ответа модели в правило или отбросить его с пометкой."""
    if not isinstance(raw, dict):
        warnings.append(f"{where}: правило не разобрано")
        return None
    name = str(raw.get("primitive") or raw.get("name") or "").strip()
    if name == LEARNED:
        gap = str(raw.get("formula_gap") or "").strip()
        writes = str(raw.get("writes") or "flow").strip()
        if not gap:
            warnings.append(f"{where}: выученная формула без имени пробела")
            return None
        if writes not in STATE_FIELDS:
            warnings.append(f"{where}: формула писала бы в поле '{writes}', "
                            f"которого нет")
            return None
        return RuleRef(primitive=LEARNED, formula_gap=gap, writes=writes,
                       weight=_num(raw.get("weight"), 1.0))
    prim = CATALOG.get(name)
    if prim is None:
        warnings.append(f"{where}: силы '{name}' нет в каталоге — отброшена")
        return None
    params: Dict[str, float] = {}
    given = raw.get("params") if isinstance(raw.get("params"), dict) else {}
    for spec in prim.params:
        if spec.name in given:
            value, pinched = spec.clamp(given[spec.name])
            if pinched:
                warnings.append(
                    f"{where}: '{name}.{spec.name}' = {given[spec.name]!r} "
                    f"поджат к {value:g} (границы {spec.low:g}..{spec.high:g})")
            params[spec.name] = value
        else:
            params[spec.name] = spec.default
    for extra in given:
        if all(extra != s.name for s in prim.params):
            warnings.append(f"{where}: у силы '{name}' нет параметра '{extra}'")
    weight, pinched = _clamp_weight(raw.get("weight", 1.0))
    if pinched:
        warnings.append(f"{where}: вес силы '{name}' поджат к {weight:g}")
    return RuleRef(primitive=name, params=params, weight=weight)


def _clamp_weight(value: Any) -> Tuple[float, bool]:
    x = _num(value, 1.0)
    if x < 0.0:
        return 0.0, True
    if x > 10.0:
        return 10.0, True
    return x, False


def validate_agent(raw: Any, warnings: List[str], index: int
                   ) -> Optional[AgentSpec]:
    if not isinstance(raw, dict):
        warnings.append(f"агент №{index + 1}: не разобран")
        return None
    label = str(raw.get("label") or f"агент {index + 1}").strip()[:60]
    where = f"агент «{label}»"
    count = int(_num(raw.get("count"), 1))
    if count < 1:
        count, note = 1, True
    else:
        note = False
    if note:
        warnings.append(f"{where}: число особей поднято до 1")

    state: Dict[str, float] = {f: 0.0 for f in STATE_FIELDS}
    state["mass"] = 1.0
    state["price"] = 1.0
    given = raw.get("state") if isinstance(raw.get("state"), dict) else {}
    for k, v in given.items():
        if k not in STATE_FIELDS:
            warnings.append(f"{where}: поля состояния '{k}' не существует")
            continue
        state[k] = _num(v, state[k])
    state["activation"] = min(1.0, max(0.0, state["activation"]))

    spread: Dict[str, float] = {}
    given_spread = raw.get("spread") if isinstance(raw.get("spread"), dict) else {}
    for k, v in given_spread.items():
        if k in STATE_FIELDS:
            spread[k] = abs(_num(v, 0.0))

    rules: List[RuleRef] = []
    for r in (raw.get("rules") or [])[:MAX_RULES * 2]:
        got = validate_rule(r, warnings, where=where)
        if got is not None and len(rules) < MAX_RULES:
            rules.append(got)
    if not rules:
        warnings.append(f"{where}: ни одной силы не осталось — вид отброшен")
        return None

    objective = str(raw.get("objective") or "none").strip()
    if objective not in OBJECTIVES:
        warnings.append(f"{where}: цели '{objective}' нет в списке — снята")
        objective = "none"

    return AgentSpec(label=label, nature=str(raw.get("nature") or "")[:200],
                     count=count, state=state, spread=spread, rules=rules,
                     objective=objective)


def validate_plan(raw: Any, question: str = "", *, by: str = "модель"
                  ) -> MorphPlan:
    """Собрать план из ответа модели. Всегда возвращает план, а не исключение.

    Пустой план — законный результат: значит, из ответа модели не осталось
    ничего, что движок умеет считать, и вызывающий обязан это увидеть, а не
    получить исключение посреди разбора.
    """
    warnings: List[str] = []
    plan = MorphPlan(question=question, by=by, warnings=warnings)
    if not isinstance(raw, dict):
        warnings.append("ответ модели не разобран как план")
        return plan

    for i, a in enumerate((raw.get("agents") or [])[:MAX_KINDS * 2]):
        got = validate_agent(a, warnings, i)
        if got is None:
            continue
        if len(plan.agents) >= MAX_KINDS:
            warnings.append(f"видов агентов больше {MAX_KINDS} — лишние отброшены")
            break
        # По названию вида потом собираются ряды прогона. Два одинаковых
        # названия склеили бы два разных вида в один ряд — молча, и в отчёте
        # это выглядело бы как один вид с чужими числами.
        if any(a.label == got.label for a in plan.agents):
            got.label = f"{got.label} {len(plan.agents) + 1}"
            warnings.append(f"два вида назывались одинаково — второй стал "
                            f"«{got.label}»")
        plan.agents.append(got)

    total = sum(a.count for a in plan.agents)
    if total > MAX_AGENTS and total > 0:
        k = MAX_AGENTS / float(total)
        for a in plan.agents:
            a.count = max(1, int(a.count * k))
        warnings.append(f"особей было {total} — сжато до {MAX_AGENTS}: прогон "
                        f"идёт на машине клиента, пока он ждёт")

    w = raw.get("world") if isinstance(raw.get("world"), dict) else {}
    steps = int(_num(w.get("steps"), 60))
    if steps < 2 or steps > MAX_STEPS:
        warnings.append(f"шагов было {steps} — приведено в 2..{MAX_STEPS}")
        steps = min(MAX_STEPS, max(2, steps))
    shock_raw = w.get("shock")
    shock = [_num(x, 0.0) for x in shock_raw[:MAX_STEPS]] \
        if isinstance(shock_raw, list) else []
    plan.world = WorldSpec(steps=steps, seed=int(_num(w.get("seed"), 0)),
                           center=_num(w.get("center"), 0.0),
                           price=_num(w.get("price"), 1.0), shock=shock,
                           note=str(w.get("note") or "")[:200])

    readout = str(raw.get("readout") or "level").strip()
    if readout not in STATE_FIELDS:
        warnings.append(f"показателя '{readout}' нет — взят 'level'")
        readout = "level"
    plan.readout = readout
    plan.note = str(raw.get("note") or "")[:400]
    if not plan.agents:
        warnings.append("из ответа модели не осталось ни одного вида агентов")
    return plan


def fields_prompt() -> str:
    """Словарь полей для запроса модели."""
    lines = ["Поля состояния агента:"]
    lines += [f"- {k}: {v}" for k, v in FIELD_MEANING.items()]
    lines.append("Поля обстановки (считает движок, менять нельзя): "
                 + ", ".join(WORLD_FIELDS))
    lines.append("Целевые функции:")
    lines += [f"- {k}: {v}" for k, v in OBJECTIVE_MEANING.items()]
    return "\n".join(lines)


__all__ = ["RuleRef", "ResolvedRule", "AgentSpec", "WorldSpec", "MorphPlan",
           "OBJECTIVES", "OBJECTIVE_MEANING", "validate_plan", "validate_agent",
           "validate_rule", "fields_prompt", "MAX_KINDS", "MAX_AGENTS",
           "MAX_STEPS", "MAX_RULES", "EFFORT_LOW", "EFFORT_HIGH"]
