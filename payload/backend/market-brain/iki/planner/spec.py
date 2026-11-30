# -*- coding: utf-8 -*-
"""План разбора: что считать, в каком порядке и зачем. И его проверка.

План — это предложение МЕТОДА, а не ответа. Модель говорит, какие шаги имеет
смысл выполнить и в каком порядке; считает всё равно движок, и результат
шага — это то, что насчиталось, а не то, что модель про него написала.

Проверка плана устроена как проверка формулы в :mod:`iki.symbolic.grammar`:
не «почистить и как-нибудь исполнить», а **отвергнуть целиком**. Причина та
же. План с выдуманным шагом — это план, который модель придумала, не зная
возможностей платформы; исполнить из него половину значит выдать за разбор
случайный огрызок, и отличить его от полноценного будет нечем.

Что отвергается:

* шаг, которого нет в :mod:`iki.planner.catalog`;
* шаг, чьи требования не выполнены на этих данных (динамика без дат);
* повтор одного шага дважды — считать одно и то же второй раз незачем;
* пустой план и план длиннее :data:`MAX_STEPS`.

Отвергнутый план не ошибка и не сбой: планировщик берёт запасной, собранный
без модели, и записывает, что произошло. Это же и есть измерение полезности
модели — см. :mod:`iki.planner.proposer`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .catalog import BY_KEY

#: длиннее этого план не бывает: разбор из двух десятков шагов человек не
#: прочитает, а платформа потратит на него минуты
MAX_STEPS = 8


class PlanError(ValueError):
    """План не годится к исполнению. В сообщении — что именно не так."""


@dataclass
class Step:
    """Один шаг плана: что считать и зачем именно это."""

    key: str
    #: зачем этот шаг ЗДЕСЬ — своими словами того, кто планировал. В ответ
    #: попадает как объяснение метода, а не как вывод
    why: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"шаг": self.key, "зачем": self.why}


@dataclass
class Plan:
    """Последовательность шагов и то, кто её составил."""

    steps: List[Step] = field(default_factory=list)
    #: ``модель`` или ``движок`` — по этому полю видно, чей это метод
    author: str = "движок"
    #: чего, по мнению планировщика, не хватает в данных. Не исполняется —
    #: показывается человеку: это единственный способ узнать, каких цифр
    #: недостаёт, не угадывая
    wants: List[str] = field(default_factory=list)
    note: str = ""

    def keys(self) -> List[str]:
        return [s.key for s in self.steps]

    def to_dict(self) -> Dict[str, Any]:
        return {"шаги": [s.to_dict() for s in self.steps],
                "составил": self.author,
                "не хватает данных": list(self.wants),
                "примечание": self.note}


def validate(plan: Plan, facts: Dict[str, Any]) -> Plan:
    """Проверить план целиком. Не годится — :class:`PlanError`.

    Args:
        plan: разобранный план.
        facts: что есть в наличии (``rows``, ``dates``, ``outcome``, …).

    Returns:
        Тот же план, если он исполним.

    Raises:
        PlanError: с указанием первой причины отказа.
    """
    if not plan.steps:
        raise PlanError("план пуст")
    if len(plan.steps) > MAX_STEPS:
        raise PlanError(f"шагов {len(plan.steps)}, предел {MAX_STEPS}")

    seen = set()
    for s in plan.steps:
        kind = BY_KEY.get(s.key)
        if kind is None:
            raise PlanError(f"шага «{s.key}» в платформе нет")
        if s.key in seen:
            raise PlanError(f"шаг «{s.key}» назначен дважды")
        missing = [n for n in kind.needs if not facts.get(n)]
        if missing:
            raise PlanError(
                f"шаг «{s.key}» требует {', '.join(missing)} — на этих данных "
                f"его выполнить нечем")
        # Порядок — часть плана, а не пожелание. Шаг, уточняющий находку,
        # поставленный ДО находки, уточнять будет нечего, и вернёт он пустоту,
        # неотличимую от «ничего не нашлось».
        early = [a for a in kind.after if a not in seen]
        if early:
            raise PlanError(
                f"шаг «{s.key}» поставлен раньше, чем {', '.join(early)} — "
                f"уточнять будет нечего")
        seen.add(s.key)
    return plan


def parse(data: Any, facts: Dict[str, Any], *, author: str) -> Plan:
    """Разобрать план из того, что вернула модель, и проверить.

    Терпимо к форме (модель может назвать поля по-разному), непреклонно к
    содержанию: неизвестный шаг — отказ.
    """
    if not isinstance(data, dict):
        raise PlanError("ответ не является объектом")

    raw = None
    for name in ("шаги", "steps", "plan", "план"):
        if isinstance(data.get(name), list):
            raw = data[name]
            break
    if raw is None:
        raise PlanError("в ответе нет списка шагов")

    steps: List[Step] = []
    for item in raw:
        if isinstance(item, str):
            steps.append(Step(key=item.strip()))
            continue
        if not isinstance(item, dict):
            raise PlanError("шаг записан не строкой и не объектом")
        key = ""
        for name in ("шаг", "step", "key", "имя"):
            if isinstance(item.get(name), str):
                key = item[name].strip()
                break
        why = ""
        for name in ("зачем", "why", "reason", "почему"):
            if isinstance(item.get(name), str):
                why = item[name].strip()
                break
        steps.append(Step(key=key, why=why))

    wants: List[str] = []
    for name in ("не хватает данных", "wants", "missing", "нужны данные"):
        v = data.get(name)
        if isinstance(v, list):
            wants = [str(x).strip() for x in v if str(x).strip()][:6]
            break

    plan = Plan(steps=steps, author=author, wants=wants,
                note=str(data.get("примечание") or data.get("note") or "").strip())
    return validate(plan, facts)


__all__ = ["Step", "Plan", "PlanError", "validate", "parse", "MAX_STEPS"]
