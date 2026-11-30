# -*- coding: utf-8 -*-
"""Директива: расчёт, превращённый в проверяемое управленческое предписание.

Три инварианта вшиты в конструктор, потому что регламентом они не держатся:

1. **Нет ``forecast_id`` — нет директивы.** Всё, что предъявлено руководству,
   обязано быть автоматически проверяемым через месяц. Это единственное, что
   отличает систему от консультанта: консультант не оставляет следа, по
   которому его можно сверить.
2. **``expected`` — всегда интервал.** Точечное обещание в документе уровня
   правления разрушает доверие при первом же промахе, а промахи будут.
3. **``cost_of_inaction`` обязательна.** Рекомендация без цены бездействия не
   создаёт решения — она создаёт папку.

Директива строится поверх существующего ``brief.Action``: ядро продолжает
собирать брифы как раньше, а слой мандата надстраивает над ними проверяемую
форму.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .policy import MandateCheck, Verdict

#: предел длины заголовка: директива, которая не помещается в строку, не
#: доезжает до решения
MAX_HEADLINE = 90

#: следующий уровень эскалации по ролям
NEXT_LEVEL = {"analyst": "head_of_risk", "head_of_risk": "cro",
              "underwriter": "head_of_credit", "head_of_credit": "cro",
              "cro": "board", "board": "board"}


class InvalidDirective(ValueError):
    """Директива, которая не может быть проверена, и потому не выпускается."""


@dataclass(frozen=True)
class Directive:
    """Проверяемое предписание с окном, владельцем и ценой бездействия."""

    directive_id: str
    verdict: Verdict
    headline: str
    because: Sequence[str]
    window_days: int
    owner_role: str
    metric: str
    expected_lo: float
    expected_hi: float
    cost_of_inaction_lo: float
    cost_of_inaction_hi: float
    forecast_id: str
    confidence: float = 0.0
    reversible: bool = True
    created_at: float = 0.0
    status: str = "open"                 # open | done | expired | escalated

    def __post_init__(self) -> None:
        if not self.forecast_id.strip():
            raise InvalidDirective(
                "директива без записанного прогноза — это мнение, не директива")
        if self.expected_hi <= self.expected_lo:
            raise InvalidDirective("ожидание обязано быть интервалом, не точкой")
        if self.cost_of_inaction_hi <= 0.0:
            raise InvalidDirective(
                "директива без цены бездействия не создаёт решения")
        if not (1 <= self.window_days <= 365):
            raise InvalidDirective("окно директивы вне разумных границ")
        if len(self.headline) > MAX_HEADLINE:
            raise InvalidDirective("заголовок длиннее %d знаков" % MAX_HEADLINE)
        if not (2 <= len(self.because) <= 4):
            raise InvalidDirective(
                "обоснование — от двух до четырёх наблюдений")

    @property
    def expires_at(self) -> float:
        return self.created_at + self.window_days * 86400.0

    def expired(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return now > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["verdict"] = self.verdict.value
        d["because"] = list(self.because)
        d["expected"] = [self.expected_lo, self.expected_hi]
        d["cost_of_inaction"] = [self.cost_of_inaction_lo,
                                 self.cost_of_inaction_hi]
        return d


@dataclass(frozen=True)
class Escalation:
    directive_id: str
    from_role: str
    to_role: str
    note: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def escalate(d: Directive, now: Optional[float] = None) -> Optional[Escalation]:
    """Поднять просроченную директиву на уровень выше.

    Не напоминание, а переадресация с фиксацией: у окна есть цена, и когда оно
    истекло, вопрос перестаёт быть вопросом исполнителя.
    """
    if d.status != "open" or not d.expired(now):
        return None
    to = NEXT_LEVEL.get(d.owner_role, "board")
    return Escalation(d.directive_id, d.owner_role, to,
                      "окно %d дн. истекло; цена бездействия %.0f–%.0f"
                      % (d.window_days, d.cost_of_inaction_lo,
                         d.cost_of_inaction_hi))


def from_action(action: Any, *, directive_id: str, forecast_id: str,
                check: MandateCheck, metric: str,
                expected: Tuple[float, float],
                cost_of_inaction: Tuple[float, float], owner_role: str,
                window_days: int = 14, because: Sequence[str] = (),
                confidence: float = 0.0, reversible: bool = True,
                now: Optional[float] = None) -> Directive:
    """Собрать директиву из существующего ``brief.Action``.

    Ядро продолжает собирать брифы как раньше; здесь надстраивается форма,
    которую можно проверить. Заголовок берётся из действия, обоснование — из
    сработавших политик и переданных наблюдений.
    """
    now = time.time() if now is None else now
    head = str(getattr(action, "title", None) or getattr(action, "text", "")
               or str(action))
    head = head.strip()[:MAX_HEADLINE]
    reasons = list(because) + list(check.reasons)
    if len(reasons) < 2:
        reasons = (reasons + ["мандат: %s" % check.verdict.value,
                              "метрика под наблюдением: %s" % metric])[:2]
    return Directive(directive_id=directive_id, verdict=check.verdict,
                     headline=head, because=tuple(reasons[:4]),
                     window_days=window_days, owner_role=owner_role,
                     metric=metric, expected_lo=float(expected[0]),
                     expected_hi=float(expected[1]),
                     cost_of_inaction_lo=float(cost_of_inaction[0]),
                     cost_of_inaction_hi=float(cost_of_inaction[1]),
                     forecast_id=forecast_id, confidence=confidence,
                     reversible=reversible, created_at=now)


__all__ = ["Directive", "Escalation", "escalate", "from_action",
           "InvalidDirective", "NEXT_LEVEL", "MAX_HEADLINE"]
