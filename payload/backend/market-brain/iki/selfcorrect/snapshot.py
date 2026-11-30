# -*- coding: utf-8 -*-
"""Фиксация прогнозного среза: что именно мы обещали и чем это считали.

==========================================================================
ПОЧЕМУ СНИМОК, А НЕ ПРОСТО ЧИСЛО
==========================================================================

Записать «прогноз цены 112» недостаточно, чтобы потом чему-то научиться. Через
месяц выяснится, что факт 120, — и дальше сделать нельзя ничего: неизвестно,
чем считали, при каких допущениях, на каких коэффициентах и какой был разброс.
Ошибка есть, а исправлять нечего.

Поэтому срез хранит всё, что нужно, чтобы прогон ПОВТОРИТЬ и чтобы ошибку
можно было на что-то отнести:

* сами обещанные величины и границы, в которые мы обещали попасть;
* горизонт: на какой момент прогноз, а не «через месяц»;
* зерно и версию — чтобы повторить тот же прогон байт в байт;
* коэффициенты и допущения, которые в него вошли, — чтобы знать, что чинить.

Без последнего пункта весь контур самокоррекции превращается в счётчик
промахов: видно, что мимо, и непонятно, что двигать.

==========================================================================
СРЕЗ НЕИЗМЕНЯЕМ
==========================================================================

Записанный прогноз не правится никогда. Соблазн подкрутить его после того, как
факт стал известен, велик и незаметен — достаточно «уточнить» границы, и
точность станет прекрасной навсегда. Поэтому запись только добавляется, у неё
есть отпечаток содержимого, и попытка изменить срез видна по расхождению
отпечатка.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

#: что вообще умеем прогнозировать и потом сверять
KIND_PRICE = "цена"
KIND_DEMAND = "спрос"
KIND_CRISIS = "вероятность кризиса"

KINDS = (KIND_PRICE, KIND_DEMAND, KIND_CRISIS)


@dataclass
class Snapshot:
    """Прогнозный срез на горизонт T+1. Неизменяем после записи."""

    kind: str
    #: чего касается прогноз: товар, рынок, показатель
    subject: str
    #: когда сделан
    made_at: float
    #: на какой момент. Не «через месяц», а конкретная отметка: «через месяц»
    #: невозможно сверить, потому что непонятно, от какого дня считать
    horizon_at: float
    #: точечное обещание
    point: float
    #: границы, в которые обещали попасть
    low: float
    high: float
    #: вероятность попадания в эти границы, как её объявил прогноз
    stated_probability: float = 0.8
    #: чем считали — чтобы повторить прогон
    seed: int = 0
    model_version: str = ""
    #: коэффициенты и допущения, вошедшие в прогноз: без них ошибку не на что
    #: отнести, и контур превращается в счётчик промахов
    inputs: Dict[str, float] = field(default_factory=dict)
    note: str = ""
    snapshot_id: str = ""

    def fingerprint(self) -> str:
        """Отпечаток содержимого. Правка среза видна по его расхождению."""
        payload = json.dumps({
            "kind": self.kind, "subject": self.subject,
            "made_at": round(self.made_at, 3),
            "horizon_at": round(self.horizon_at, 3),
            "point": self.point, "low": self.low, "high": self.high,
            "stated_probability": self.stated_probability,
            "seed": self.seed, "model_version": self.model_version,
            "inputs": {k: round(float(v), 6) for k, v in sorted(self.inputs.items())},
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return {"snapshot_id": self.snapshot_id or self.fingerprint(),
                "вид": self.kind, "предмет": self.subject,
                "сделан": self.made_at, "горизонт": self.horizon_at,
                "прогноз": self.point, "нижняя": self.low, "верхняя": self.high,
                "заявленная вероятность попадания": self.stated_probability,
                "зерно": self.seed, "версия": self.model_version,
                "входы": dict(self.inputs), "примечание": self.note,
                "отпечаток": self.fingerprint()}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Snapshot":
        s = cls(kind=d.get("вид", ""), subject=d.get("предмет", ""),
                made_at=float(d.get("сделан", 0.0)),
                horizon_at=float(d.get("горизонт", 0.0)),
                point=float(d.get("прогноз", 0.0)),
                low=float(d.get("нижняя", 0.0)),
                high=float(d.get("верхняя", 0.0)),
                stated_probability=float(
                    d.get("заявленная вероятность попадания", 0.8)),
                seed=int(d.get("зерно", 0)),
                model_version=str(d.get("версия", "")),
                inputs={k: float(v) for k, v in (d.get("входы") or {}).items()},
                note=str(d.get("примечание", "")))
        s.snapshot_id = str(d.get("snapshot_id") or s.fingerprint())
        return s

    @property
    def tampered(self) -> bool:
        """Расходится ли отпечаток с содержимым — то есть правили ли срез."""
        return bool(self.snapshot_id) and self.snapshot_id != self.fingerprint()


def from_cone(cone: Any, subject: str, horizon_at: float, *,
              made_at: Optional[float] = None, seed: int = 0,
              model_version: str = "", inputs: Optional[Dict[str, float]] = None
              ) -> List[Snapshot]:
    """Снять срез с конуса сценариев (:mod:`iki.ensemble.cone`).

    Записываются ДВА прогноза: по цене и по вероятности кризиса. Они
    проверяются по-разному — цена сверяется величиной, вероятность частотой,
    — и смешивать их в одну запись значит потом не суметь оценить ни одну.
    """
    now = time.time() if made_at is None else made_at
    base = dict(inputs or {})
    out: List[Snapshot] = []

    by_name = {s.name: s for s in getattr(cone, "scenarios", [])}
    mid = by_name.get("базовый")
    if mid is not None:
        lows = [s.band[0] for s in cone.scenarios]
        highs = [s.band[1] for s in cone.scenarios]
        s = Snapshot(kind=KIND_PRICE, subject=subject, made_at=now,
                     horizon_at=horizon_at, point=mid.final_change,
                     low=mid.band[0], high=mid.band[1],
                     stated_probability=mid.probability,
                     seed=seed, model_version=model_version,
                     inputs=dict(base),
                     note=(f"полоса базового сценария; весь конус "
                           f"[{min(lows):.3f}..{max(highs):.3f}]"))
        s.snapshot_id = s.fingerprint()
        out.append(s)

    p = getattr(cone, "crisis_probability", None)
    if p is not None:
        s = Snapshot(kind=KIND_CRISIS, subject=subject, made_at=now,
                     horizon_at=horizon_at, point=float(p), low=0.0, high=1.0,
                     stated_probability=1.0, seed=seed,
                     model_version=model_version, inputs=dict(base),
                     note=(f"порог обвала "
                           f"{getattr(cone, 'crisis_threshold', None)}"))
        s.snapshot_id = s.fingerprint()
        out.append(s)
    return out


__all__ = ["Snapshot", "from_cone", "KIND_PRICE", "KIND_DEMAND",
           "KIND_CRISIS", "KINDS"]
