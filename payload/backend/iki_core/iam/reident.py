"""Единый привилегированный контур реидентификации — обратный путь к личности.

Фундамент даёт одностороннюю псевдонимизацию (identity → pseudonym, §07): в
аналитическом контуре личности нет. Но легитимные исключения (расследование
инцидента, юридическое требование) иногда требуют КОНТРОЛИРУЕМОГО обратного
разрешения псевдонима в реальную личность. Раньше это жило в платформе телефонов
(§07.4); здесь оно поднято в iki_core, чтобы ВСЕ платформы делили один контур с
одинаково жёсткими гарантиями.

Гарантии (ни одну нельзя ослабить конфигом):

  * обязательный контроль «в четыре глаза» (4-eyes): запросивший и одобривший —
    ОБЯЗАТЕЛЬНО РАЗНЫЕ принципалы. Это безусловный поток управления (обычный
    `if ... raise`), а НЕ переключаемый флаг;
  * право `reident:execute` у запросившего и ОТДЕЛЬНОЕ право `reident:approve`
    у одобрившего (разделение обязанностей, rbac.py);
  * обязательное обоснование (justification);
  * лимит частоты на запросившего (по умолчанию 5/сутки) — против массового
    «просвечивания» аналитики по одному;
  * КАЖДАЯ попытка (запрос/одобрение/отказ/отказ-по-праву/превышение-лимита)
    пишется в append-only аудит; обновления/удаления записей не предоставляется;
  * само разрешение псевдонима идёт ТОЛЬКО через внедрённый `PseudonymMapLookup`
    (карта соответствий в Identity-контуре), и ТОЛЬКО после успешного 4-eyes.
    Аналитический контур иного пути к личности не имеет.

ВАЖНО про аудит: журнал НЕ хранит разрешённый `employee_id` — иначе сам журнал
стал бы обратной картой, обходящей 4-eyes. Он фиксирует псевдоним, участников,
обоснование, время и исход; сама личность возвращается только вызвавшему.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol
from uuid import uuid4

from iki_core.iam.rbac import (
    REIDENT_APPROVE,
    REIDENT_EXECUTE,
    Principal,
    has_permission,
)

DEFAULT_RATE_LIMIT_PER_DAY = 5


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# -- ошибки контура (наследуют встроенные, чтобы ловить и то, и то) ----------

class ReidentError(Exception):
    """Базовая ошибка контура реидентификации."""


class ReidentPermissionDenied(ReidentError, PermissionError):
    """Нет требуемого права (`reident:execute` у запросившего / `reident:approve`
    у одобрившего)."""


class SelfApprovalRejected(ReidentError, ValueError):
    """Нарушение 4-eyes: запросивший и одобряющий — один принципал."""


class JustificationRequired(ReidentError, ValueError):
    """Реидентификация без обоснования запрещена."""


class RateLimitExceeded(ReidentError, RuntimeError):
    """Превышен суточный лимит запросов реидентификации на принципала."""


class ReidentNotFound(ReidentError, KeyError):
    """Нет ожидающей записи с таким audit_id."""


class ReidentStateError(ReidentError, ValueError):
    """Запись уже разрешена/отклонена — повторное действие недопустимо."""


# -- контракт обратной карты (в тестах — Fake) -------------------------------

class PseudonymMapLookup(Protocol):
    """Контракт обратного отображения псевдоним → идентичность.

    Реальная реализация живёт в Identity-контуре (защищённый vault соответствий),
    недоступном аналитической стороне. `ReidentService` дергает его ТОЛЬКО после
    успешного 4-eyes. Возврат None — для псевдонима нет записи (не ошибка контроля,
    а отсутствие данных)."""

    def resolve(self, pseudonym: str) -> str | None: ...


class FakePseudonymMapLookup:
    """Тестовый двойник Identity-vault соответствий псевдоним → employee_id.

    Стоит на месте реального защищённого хранилища карты: аналитический код к нему
    прямого доступа не имеет — только через `ReidentService` после 4-eyes."""

    def __init__(self, mapping: dict[str, str] | None = None) -> None:
        self._map: dict[str, str] = dict(mapping or {})

    def resolve(self, pseudonym: str) -> str | None:
        return self._map.get(pseudonym)


# -- аудит (append-only) -----------------------------------------------------

@dataclass(frozen=True)
class ReidentAuditEntry:
    """Неизменяемая аудит-запись одной попытки реидентификации.

    НЕ содержит разрешённой личности (`employee_id`) — только псевдоним и
    служебные поля, чтобы журнал не стал обратной картой в обход 4-eyes."""

    at: datetime
    audit_id: str
    action: str                 # "request" | "approve" | "deny"
    result: str                 # см. значения ниже
    pseudonym: str
    requested_by: str           # principal_id запросившего
    approver: str | None        # principal_id одобряющего (номинант/фактический)
    justification: str
    detail: str = ""            # доп. контекст без PII (напр. какого права нет)


# допустимые значения result (для читаемости и тестов)
RESULT_REQUESTED = "requested"
RESULT_APPROVED = "approved"
RESULT_DENIED = "denied"
RESULT_PERMISSION_DENIED = "permission_denied"
RESULT_SELF_APPROVAL = "self_approval_rejected"
RESULT_JUSTIFICATION = "justification_required"
RESULT_RATE_LIMITED = "rate_limited"
RESULT_INVALID_STATE = "invalid_state"


class AuditLog:
    """Append-only журнал попыток реидентификации.

    Предоставляет ТОЛЬКО добавление и чтение снимка — ни обновления, ни удаления
    записей (§07.4/I8). Аналог неизменяемого журнала контентного vault."""

    def __init__(self) -> None:
        self._entries: list[ReidentAuditEntry] = []

    def append(self, entry: ReidentAuditEntry) -> None:
        self._entries.append(entry)

    def entries(self) -> tuple[ReidentAuditEntry, ...]:
        """Неизменяемый снимок журнала."""
        return tuple(self._entries)

    def __len__(self) -> int:
        return len(self._entries)


# -- запрос и запись ---------------------------------------------------------

@dataclass(frozen=True)
class ReidentRequest:
    """Запрос реидентификации: кто, кого (псевдоним), зачем и кто номинирован
    вторым глазом."""

    pseudonym: str
    justification: str
    requested_by: Principal
    approver: Principal


@dataclass
class ReidentRecord:
    """Ожидающая/разрешённая запись контура. Реального `employee_id` не хранит."""

    audit_id: str
    pseudonym: str
    justification: str
    requested_by_id: str
    approver_id: str            # номинированный при запросе
    created_at: datetime
    status: str = "pending"     # "pending" | "resolved" | "denied"
    resolved_by_id: str | None = None
    resolved_at: datetime | None = None


# -- сервис ------------------------------------------------------------------

class ReidentService:
    """Привилегированный сервис реидентификации с обязательным 4-eyes и аудитом."""

    def __init__(self, lookup: PseudonymMapLookup, *,
                 audit: AuditLog | None = None,
                 rate_limit_per_day: int = DEFAULT_RATE_LIMIT_PER_DAY,
                 clock: Callable[[], datetime] = _utcnow) -> None:
        if rate_limit_per_day < 1:
            raise ValueError("rate_limit_per_day must be >= 1")
        # карта соответствий приватна: аналитический код не получает к ней доступа
        self._lookup = lookup
        self._audit = audit if audit is not None else AuditLog()
        self._rate_limit = rate_limit_per_day
        self._clock = clock
        self._records: dict[str, ReidentRecord] = {}
        # моменты успешно СОЗДАННЫХ запросов на принципала — для лимита частоты
        self._request_times: dict[str, list[datetime]] = {}

    # -- запрос -------------------------------------------------------------

    def request_reident(self, request: ReidentRequest) -> str:
        """Подать запрос. Создаёт PENDING-запись и возвращает audit_id.

        Порядок проверок (каждая при провале — аудит + исключение):
        право исполнителя → 4-eyes (не сам себе одобряющий) → обоснование →
        лимит частоты. Только пройдя всё — создаётся PENDING."""
        now = self._clock()
        audit_id = uuid4().hex
        requester = request.requested_by
        approver = request.approver
        pseudonym = request.pseudonym
        just = request.justification

        # 1) исполнитель ОБЯЗАН держать право execute
        if not has_permission(requester, REIDENT_EXECUTE):
            self._audit_entry(now, audit_id, "request", RESULT_PERMISSION_DENIED,
                              pseudonym, requester.principal_id, approver.principal_id,
                              just, detail=f"missing {REIDENT_EXECUTE}")
            raise ReidentPermissionDenied(
                f"principal {requester.principal_id!r} lacks {REIDENT_EXECUTE!r}")

        # 2) 4-eyes на этапе запроса: нельзя назначить одобряющим самого себя.
        #    Безусловный контроль (обычный if), не переключаемый флаг.
        if requester.principal_id == approver.principal_id:
            self._audit_entry(now, audit_id, "request", RESULT_SELF_APPROVAL,
                              pseudonym, requester.principal_id, approver.principal_id,
                              just, detail="requester nominated self as approver")
            raise SelfApprovalRejected(
                "reident requires two distinct principals (4-eyes)")

        # 3) обоснование обязательно
        if not (just and just.strip()):
            self._audit_entry(now, audit_id, "request", RESULT_JUSTIFICATION,
                              pseudonym, requester.principal_id, approver.principal_id,
                              just, detail="empty justification")
            raise JustificationRequired("justification required for reident")

        # 4) лимит частоты на исполнителя
        if self._recent_request_count(requester.principal_id, now) >= self._rate_limit:
            self._audit_entry(now, audit_id, "request", RESULT_RATE_LIMITED,
                              pseudonym, requester.principal_id, approver.principal_id,
                              just, detail=f"limit={self._rate_limit}/day")
            raise RateLimitExceeded(
                f"principal {requester.principal_id!r} exceeded "
                f"{self._rate_limit} reident requests/day")

        # всё пройдено → PENDING + аудит
        self._records[audit_id] = ReidentRecord(
            audit_id=audit_id, pseudonym=pseudonym, justification=just,
            requested_by_id=requester.principal_id, approver_id=approver.principal_id,
            created_at=now)
        self._request_times.setdefault(requester.principal_id, []).append(now)
        self._audit_entry(now, audit_id, "request", RESULT_REQUESTED,
                          pseudonym, requester.principal_id, approver.principal_id, just)
        return audit_id

    # -- одобрение ----------------------------------------------------------

    def approve_reident(self, audit_id: str, approver: Principal) -> dict:
        """Одобрить запрос ДРУГИМ принципалом с правом approve и разрешить личность.

        Возвращает {"employee_id", "audit_id"}. Разрешение карты происходит ТОЛЬКО
        здесь, после безусловной проверки 4-eyes и права approve."""
        now = self._clock()
        record = self._require_pending(audit_id, now, "approve", approver.principal_id)

        # 4-eyes БЕЗУСЛОВНО: одобряющий обязан отличаться от запросившего.
        if approver.principal_id == record.requested_by_id:
            self._audit_entry(now, audit_id, "approve", RESULT_SELF_APPROVAL,
                              record.pseudonym, record.requested_by_id,
                              approver.principal_id, record.justification,
                              detail="approver == requester")
            raise SelfApprovalRejected(
                "approver must differ from requester (4-eyes)")

        # одобряющий обязан держать ОТДЕЛЬНОЕ право approve
        if not has_permission(approver, REIDENT_APPROVE):
            self._audit_entry(now, audit_id, "approve", RESULT_PERMISSION_DENIED,
                              record.pseudonym, record.requested_by_id,
                              approver.principal_id, record.justification,
                              detail=f"missing {REIDENT_APPROVE}")
            raise ReidentPermissionDenied(
                f"principal {approver.principal_id!r} lacks {REIDENT_APPROVE!r}")

        # только теперь — разрешение через внедрённую карту соответствий
        employee_id = self._lookup.resolve(record.pseudonym)
        record.status = "resolved"
        record.resolved_by_id = approver.principal_id
        record.resolved_at = now
        self._audit_entry(now, audit_id, "approve", RESULT_APPROVED,
                          record.pseudonym, record.requested_by_id,
                          approver.principal_id, record.justification)
        return {"employee_id": employee_id, "audit_id": audit_id}

    # -- отказ --------------------------------------------------------------

    def deny_reident(self, audit_id: str, reviewer: Principal, *, reason: str = "") -> None:
        """Отклонить ожидающий запрос. Отказ безопасен (личность не раскрывается),
        но остаётся решением рецензента с правом approve и пишется в аудит."""
        now = self._clock()
        record = self._require_pending(audit_id, now, "deny", reviewer.principal_id)
        if not has_permission(reviewer, REIDENT_APPROVE):
            self._audit_entry(now, audit_id, "deny", RESULT_PERMISSION_DENIED,
                              record.pseudonym, record.requested_by_id,
                              reviewer.principal_id, record.justification,
                              detail=f"missing {REIDENT_APPROVE}")
            raise ReidentPermissionDenied(
                f"principal {reviewer.principal_id!r} lacks {REIDENT_APPROVE!r}")
        record.status = "denied"
        record.resolved_by_id = reviewer.principal_id
        record.resolved_at = now
        self._audit_entry(now, audit_id, "deny", RESULT_DENIED,
                          record.pseudonym, record.requested_by_id,
                          reviewer.principal_id, record.justification, detail=reason)

    # -- чтение (без пути к личности) ---------------------------------------

    def audit_entries(self) -> tuple[ReidentAuditEntry, ...]:
        """Неизменяемый снимок аудита."""
        return self._audit.entries()

    def get_record(self, audit_id: str) -> ReidentRecord | None:
        """Служебная запись (без `employee_id`) — для статуса, не для личности."""
        return self._records.get(audit_id)

    def pending_ids(self) -> tuple[str, ...]:
        return tuple(a for a, r in self._records.items() if r.status == "pending")

    # -- внутреннее ---------------------------------------------------------

    def _require_pending(self, audit_id: str, now: datetime, action: str,
                         actor_id: str) -> ReidentRecord:
        record = self._records.get(audit_id)
        if record is None:
            self._audit_entry(now, audit_id, action, RESULT_INVALID_STATE,
                              "", "", actor_id, "", detail="unknown audit_id")
            raise ReidentNotFound(audit_id)
        if record.status != "pending":
            self._audit_entry(now, audit_id, action, RESULT_INVALID_STATE,
                              record.pseudonym, record.requested_by_id, actor_id,
                              record.justification, detail=f"status={record.status}")
            raise ReidentStateError(
                f"reident {audit_id} is {record.status}, not pending")
        return record

    def _recent_request_count(self, requester_id: str, now: datetime) -> int:
        """Число успешно созданных запросов принципала за скользящие сутки."""
        window_start = now - timedelta(days=1)
        times = self._request_times.get(requester_id, ())
        return sum(1 for t in times if t >= window_start)

    def _audit_entry(self, at: datetime, audit_id: str, action: str, result: str,
                     pseudonym: str, requested_by: str, approver: str | None,
                     justification: str, *, detail: str = "") -> None:
        self._audit.append(ReidentAuditEntry(
            at=at, audit_id=audit_id, action=action, result=result,
            pseudonym=pseudonym, requested_by=requested_by, approver=approver,
            justification=justification, detail=detail))
