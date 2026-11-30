# -*- coding: utf-8 -*-
"""Протокол обхода мандата и хеш-цепочка журнала.

Обход возможен ВСЕГДА. Он лишь дорог, медленен и виден. Система, которую нельзя
обойти, будет обойдена мимо системы: решения начнут приниматься в переписке, а
платформа останется с журналом, где нет самого важного. Поэтому обход не
запрещается, а протоколируется — роль, второй фактор, содержательная причина,
кворум и необратимая запись.

Записи связаны хеш-цепочкой: каждое звено несёт хеш предыдущего. Изменение
любого байта в середине журнала обнаруживается одним проходом. Цепочка
доказывает целостность; ДАВНОСТЬ она не доказывает — для этого корневой хеш
должен периодически публиковаться вовне (``anchor``), иначе владелец машины
может перегенерировать журнал целиком.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import config

#: минимальная длина причины обхода. Причина «ок» не является причиной.
MIN_REASON_CHARS = 40

GENESIS = "0" * 64


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OverrideRecord:
    """Запись обхода. Все поля входят в хеш — правка любого рвёт цепочку."""

    decision_id: str
    policy_id: str
    requester: str
    role: str
    reason: str
    signatures: Sequence[str] = ()
    quorum: int = 1
    ts: float = 0.0
    outcome_id: str = ""            # заполняется, когда факт подтянут

    def payload(self) -> str:
        return json.dumps({"decision_id": self.decision_id,
                           "policy_id": self.policy_id,
                           "requester": self.requester, "role": self.role,
                           "reason": self.reason,
                           "signatures": sorted(self.signatures),
                           "quorum": self.quorum, "ts": round(self.ts, 3)},
                          ensure_ascii=False, separators=(",", ":"),
                          sort_keys=True)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["signatures"] = list(self.signatures)
        return d


@dataclass(frozen=True)
class OverrideResult:
    granted: bool
    pending: bool
    record: Optional[OverrideRecord]
    need_more: int = 0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"granted": self.granted, "pending": self.pending,
                "need_more": self.need_more, "reason": self.reason,
                "record": self.record.to_dict() if self.record else None}

    @classmethod
    def denied(cls, why: str) -> "OverrideResult":
        return cls(False, False, None, 0, why)


class OverrideLedger:
    """Append-only журнал обходов, связанный хеш-цепочкой."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.mandate_dir()

    def _path(self) -> Path:
        return self.root / "overrides.ndjson"

    def _rows(self) -> List[Dict[str, Any]]:
        p = self._path()
        if not p.exists():
            return []
        out: List[Dict[str, Any]] = []
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        out.append({"__broken__": line})
        return out

    def head(self) -> str:
        rows = [r for r in self._rows() if "__broken__" not in r]
        return rows[-1]["digest"] if rows else GENESIS

    def append(self, rec: OverrideRecord, anchor: str = "") -> Dict[str, Any]:
        rows = [r for r in self._rows() if "__broken__" not in r]
        prev = rows[-1]["digest"] if rows else GENESIS
        seq = len(rows)
        payload_hash = _sha(rec.payload())
        digest = _sha("%d|%s|%s" % (seq, prev, payload_hash))
        link = {"seq": seq, "prev": prev, "payload_hash": payload_hash,
                "digest": digest, "anchor": anchor, "record": rec.to_dict()}
        self._path().parent.mkdir(parents=True, exist_ok=True)
        with self._path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(link, ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return link

    def verify_chain(self) -> Tuple[bool, str]:
        """Проверить цепочку. Возвращает ``(целостна, пояснение)``."""
        prev = GENESIS
        for i, r in enumerate(self._rows()):
            if "__broken__" in r:
                return False, "строка %d нечитаема" % i
            if r.get("prev") != prev:
                return False, "звено %d: разорвана связь с предыдущим" % i
            rec = r.get("record") or {}
            try:
                payload = OverrideRecord(
                    decision_id=str(rec.get("decision_id", "")),
                    policy_id=str(rec.get("policy_id", "")),
                    requester=str(rec.get("requester", "")),
                    role=str(rec.get("role", "")),
                    reason=str(rec.get("reason", "")),
                    signatures=tuple(rec.get("signatures") or ()),
                    quorum=int(rec.get("quorum", 1)),
                    ts=float(rec.get("ts", 0.0))).payload()
            except Exception:
                return False, "звено %d: запись не восстанавливается" % i
            if _sha(payload) != r.get("payload_hash"):
                return False, "звено %d: содержимое изменено" % i
            expect = _sha("%d|%s|%s" % (r.get("seq"), r.get("prev"),
                                        r.get("payload_hash")))
            if expect != r.get("digest"):
                return False, "звено %d: хеш звена не сходится" % i
            prev = r["digest"]
        return True, "цепочка целостна"

    def all(self) -> List[Dict[str, Any]]:
        return [r for r in self._rows() if "__broken__" not in r]

    def anchored(self) -> bool:
        """Есть ли хотя бы один внешний якорь. Без него давность не доказана."""
        return any(r.get("anchor") for r in self.all())


def request_override(*, decision_id: str, policy, requester: str, role: str,
                     reason: str, totp_code: str = "",
                     verify_totp: Optional[Callable[[str, str], bool]] = None,
                     ledger: Optional[OverrideLedger] = None,
                     existing_signatures: Sequence[str] = (),
                     anchor: str = "", now: Optional[float] = None
                     ) -> OverrideResult:
    """Запросить обход политики.

    ``verify_totp`` инъектируется, чтобы модуль не зависел от способа проверки
    второго фактора (в платформе это ``iki.api.totp.verify_code``). Не передан —
    второй фактор считается непроверенным, и обход не выдаётся: «проверки нет»
    и «проверка пройдена» не должны быть одним и тем же состоянием.
    """
    now = time.time() if now is None else now
    if role not in tuple(getattr(policy, "override_roles", ()) or ()):
        return OverrideResult.denied("роль «%s» не входит в перечень мандата" % role)
    if verify_totp is None:
        return OverrideResult.denied("второй фактор не настроен — обход не выдаётся")
    if not verify_totp(requester, totp_code):
        return OverrideResult.denied("второй фактор не подтверждён")
    if len(reason.strip()) < MIN_REASON_CHARS:
        return OverrideResult.denied(
            "причина обхода обязана быть содержательной (не менее %d знаков)"
            % MIN_REASON_CHARS)

    sigs = tuple(sorted(set(tuple(existing_signatures) + (requester,))))
    quorum = int(getattr(policy, "quorum", 1) or 1)
    rec = OverrideRecord(decision_id=decision_id,
                         policy_id=getattr(policy, "policy_id", ""),
                         requester=requester, role=role, reason=reason.strip(),
                         signatures=sigs, quorum=quorum, ts=now)
    if len(sigs) < quorum:
        return OverrideResult(False, True, rec, quorum - len(sigs),
                              "нужно ещё %d подпись(ей) кворума"
                              % (quorum - len(sigs)))
    (ledger or OverrideLedger()).append(rec, anchor=anchor)
    return OverrideResult(True, False, rec, 0, "обход разрешён и записан")


def divergence_report(ledger: OverrideLedger,
                      outcomes: Dict[str, bool]) -> Dict[str, Any]:
    """Кто оказался прав в случаях обхода.

    ``outcomes``: ``{decision_id: обход_оказался_верным}``. Это и есть содержание
    ежемесячного совета: не «кто нарушил», а «где человек видел лучше модели, а
    где наоборот». Обходы без известного исхода считаются отдельно и не
    засчитываются ни в чью пользу.
    """
    rows = ledger.all()
    total = len(rows)
    human_right = model_right = unknown = 0
    by_policy: Dict[str, Dict[str, int]] = {}
    for r in rows:
        rec = r.get("record") or {}
        did = str(rec.get("decision_id", ""))
        pid = str(rec.get("policy_id", ""))
        slot = by_policy.setdefault(pid, {"human": 0, "model": 0, "unknown": 0})
        if did not in outcomes:
            unknown += 1
            slot["unknown"] += 1
        elif outcomes[did]:
            human_right += 1
            slot["human"] += 1
        else:
            model_right += 1
            slot["model"] += 1
    return {"total": total, "human_right": human_right,
            "model_right": model_right, "unknown": unknown,
            "by_policy": {k: by_policy[k] for k in sorted(by_policy)},
            "note": "обходы без подтверждённого исхода не засчитываются никому"}


__all__ = ["OverrideRecord", "OverrideResult", "OverrideLedger",
           "request_override", "divergence_report", "MIN_REASON_CHARS",
           "GENESIS"]
