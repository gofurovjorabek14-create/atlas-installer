# -*- coding: utf-8 -*-
"""Процедурный мандат: правило, которое клиент установил САМ СЕБЕ.

Платформа не имеет тела и не имеет полномочий: она не подписывает документы и
не переводит деньги. Поэтому вето здесь исходит не от неё. Мандат подписывается
органом управления клиента, а платформа его ИСПОЛНЯЕТ — и делает обход дорогим,
медленным и видимым.

Отсюда два жёстких свойства:

* политика без подписи не активируется, сколько бы её ни просили включить;
* политика ВСЕГДА срочная — бессрочный мандат перестают пересматривать, и через
  год он начинает блокировать то, ради чего его вводили.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence


class Verdict(str, Enum):
    """Что мандат предписывает сделать с решением."""

    CLEAR = "clear"                      # порог не задет
    ADVISORY = "advisory"                # предупредить
    REQUIRE_ACK = "require_ack"          # требуется подтверждение ознакомления
    REQUIRE_OVERRIDE = "require_override"  # требуется протокол обхода
    HARD_BLOCK = "hard_block"            # регистрация решения не принимается


#: порядок строгости — нужен для выбора самого строгого вердикта из сработавших
_SEVERITY = {Verdict.CLEAR: 0, Verdict.ADVISORY: 1, Verdict.REQUIRE_ACK: 2,
             Verdict.REQUIRE_OVERRIDE: 3, Verdict.HARD_BLOCK: 4}

#: области решений, на которые может распространяться мандат
SCOPES = ("credit_limit", "pricing", "expansion", "product", "liquidity")

#: максимальный срок действия политики. Дольше — не мандат, а обычай.
MAX_TERM_DAYS = 400


class UnsignedPolicy(ValueError):
    """Политика без действительной подписи органа управления."""


@dataclass(frozen=True)
class MandatePolicy:
    """Правило мандата.

    ``threshold`` — словарь ``{метрика: предел}``. Сравнение — «больше предела»
    для метрик риска и «меньше предела» для метрик запаса; направление задаётся
    префиксом ``min_`` в имени метрики.
    """

    policy_id: str
    scope: str
    threshold: Dict[str, float]
    action: Verdict
    override_roles: Sequence[str] = ()
    quorum: int = 1
    signed_by: Sequence[str] = ()
    signed_at: float = 0.0
    expires_at: float = 0.0
    signature: str = ""

    def __post_init__(self) -> None:
        if self.scope not in SCOPES:
            raise ValueError("неизвестная область мандата: %s" % self.scope)
        if not isinstance(self.action, Verdict):
            raise ValueError("действие мандата вне перечня")
        if self.expires_at <= 0.0:
            raise ValueError("мандат обязан быть срочным: expires_at не задан")

    # -- подпись ----------------------------------------------------------
    def canonical(self) -> str:
        return json.dumps({"policy_id": self.policy_id, "scope": self.scope,
                           "threshold": {k: self.threshold[k]
                                         for k in sorted(self.threshold)},
                           "action": self.action.value,
                           "override_roles": sorted(self.override_roles),
                           "quorum": self.quorum,
                           "signed_by": sorted(self.signed_by),
                           "expires_at": round(self.expires_at, 3)},
                          ensure_ascii=False, separators=(",", ":"),
                          sort_keys=True)

    def sign(self, secret: str) -> "MandatePolicy":
        sig = hmac.new(secret.encode("utf-8"), self.canonical().encode("utf-8"),
                       hashlib.sha256).hexdigest()
        return MandatePolicy(**{**asdict(self), "action": self.action,
                                "signature": sig})

    def verify(self, secret: str) -> bool:
        if not self.signature or not self.signed_by:
            return False
        expect = hmac.new(secret.encode("utf-8"),
                          self.canonical().encode("utf-8"),
                          hashlib.sha256).hexdigest()
        return hmac.compare_digest(expect, self.signature)

    def active(self, secret: str, now: Optional[float] = None) -> bool:
        """Политика действует только подписанной и только до срока."""
        now = time.time() if now is None else now
        return bool(self.verify(secret)) and now < self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["action"] = self.action.value
        d["override_roles"] = list(self.override_roles)
        d["signed_by"] = list(self.signed_by)
        return d


@dataclass(frozen=True)
class MandateCheck:
    """Результат проверки решения против набора политик."""

    verdict: Verdict
    fired: List[str]
    reasons: List[str]
    inactive: List[str] = field(default_factory=list)

    @property
    def blocks(self) -> bool:
        return self.verdict in (Verdict.REQUIRE_OVERRIDE, Verdict.HARD_BLOCK)

    def to_dict(self) -> Dict[str, Any]:
        return {"verdict": self.verdict.value, "fired": list(self.fired),
                "reasons": list(self.reasons), "inactive": list(self.inactive)}


def _breached(metric: str, value: float, limit: float) -> bool:
    """``min_*`` — нарушение, когда НИЖЕ предела; остальное — когда выше."""
    return value < limit if metric.startswith("min_") else value > limit


def check(metrics: Dict[str, float], policies: Sequence[MandatePolicy],
          *, secret: str, scope: Optional[str] = None,
          now: Optional[float] = None) -> MandateCheck:
    """Проверить решение против политик. Неподписанные молча не действуют.

    Молча — но не бесследно: они попадают в ``inactive``, и это обязано быть
    видно. Политика, которая «включена», но не подписана, — худший вид
    ложной безопасности: все считают, что контроль есть.
    """
    fired: List[str] = []
    reasons: List[str] = []
    inactive: List[str] = []
    worst = Verdict.CLEAR
    for p in policies:
        if scope is not None and p.scope != scope:
            continue
        if not p.active(secret, now):
            inactive.append(p.policy_id)
            continue
        for metric, limit in sorted(p.threshold.items()):
            if metric not in metrics:
                continue
            if _breached(metric, float(metrics[metric]), float(limit)):
                fired.append(p.policy_id)
                reasons.append("%s: %s=%.4g при пределе %.4g"
                               % (p.policy_id, metric, metrics[metric], limit))
                if _SEVERITY[p.action] > _SEVERITY[worst]:
                    worst = p.action
                break
    return MandateCheck(worst, fired, reasons, inactive)


__all__ = ["Verdict", "MandatePolicy", "MandateCheck", "check", "SCOPES",
           "MAX_TERM_DAYS", "UnsignedPolicy"]
