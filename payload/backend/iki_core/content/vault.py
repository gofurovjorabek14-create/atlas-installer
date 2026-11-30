"""Защищённый контентный vault — изолированное хранение идентифицированного контента.

IDENTIFIED_CONTENT (расшифровка речи с идентификацией спикера, голосовая биометрия)
— самый чувствительный класс. Он НЕ обезличивается (кто говорил — суть) и не
попадает в общий k-анонимный накопитель. Здесь он хранится изолированно, а доступ
— привилегированная операция (по образцу reident телефонов):

  * требует явного права `content:read`;
  * требует обоснования (justification);
  * КАЖДЫЙ доступ пишется в неизменяемый аудит-журнал (кто/когда/что/зачем);
  * приём разрешён только для IDENTIFIED_CONTENT (другой класс — ошибка: обезличенное
    сюда не кладут, оно идёт в общий накопитель).

Так фундамент учитывает контур субтитров, не смешивая его с обезличенными потоками
и не нарушая принцип «в общий накопитель — только обезличенное».
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from iki_core.events.envelope import CanonicalEvent

CONTENT_READ_PERMISSION = "content:read"


class WrongPrivacyClass(ValueError):
    """В контентный vault кладут только IDENTIFIED_CONTENT (обезличенное — в накопитель)."""


class AccessDenied(PermissionError):
    """Доступ к идентифицированному контенту без права/обоснования запрещён."""


@dataclass(frozen=True)
class ContentAccessEntry:
    """Неизменяемая аудит-запись доступа к контенту."""

    at: datetime
    actor: str
    permission_ok: bool
    justification: str
    meeting_id: str | None
    result: str          # "granted" | "denied"


class ProtectedContentVault:
    """Изолированное хранилище идентифицированного контента с доступом по правам + аудит."""

    def __init__(self, *, store=None) -> None:
        # store (опц.) — долговечное хранилище: при старте контент восстанавливается,
        # каждый приём/чистка отражаются на диск. None — как раньше (в памяти).
        self._store = store
        self._items: list[CanonicalEvent] = list(store.all()) if store is not None else []
        self._audit: list[ContentAccessEntry] = []

    # -- приём --------------------------------------------------------------

    def ingest(self, event: CanonicalEvent) -> None:
        """Принять идентифицированный контент. Обезличенное сюда не кладут."""
        if not event.privacy_class.is_identified_content():
            raise WrongPrivacyClass(
                f"vault accepts only IDENTIFIED_CONTENT, got {event.privacy_class.value}")
        self._items.append(event)
        if self._store is not None:
            self._store.append(event)               # долговечно

    def total(self) -> int:
        return len(self._items)

    # -- retention / право на забвение -------------------------------------

    def purge(self, *, now: datetime, ttl_seconds: float) -> int:
        """Retention: физически удалить контент старше TTL (чувствительное хранится
        коротко). Возвращает число удалённых записей."""
        cutoff = now.timestamp() - ttl_seconds
        before = len(self._items)
        self._items = [e for e in self._items
                       if e.occurred_at is not None and e.occurred_at.timestamp() >= cutoff]
        if self._store is not None:
            self._store.purge_older(cutoff)          # долговечно
        return before - len(self._items)

    def purge_subject(self, subject: str, *, reason: str = "consent_revoked") -> int:
        """Право на забвение: физически удалить ВЕСЬ контент субъекта (напр. при
        отзыве согласия) и записать факт в аудит. Возвращает число удалённых."""
        before = len(self._items)
        self._items = [e for e in self._items if e.subject_ref != subject]
        removed = before - len(self._items)
        if self._store is not None:
            self._store.remove_subject(subject)      # долговечно (право на забвение)
        self._audit.append(ContentAccessEntry(
            at=datetime.now(timezone.utc), actor="system:purge", permission_ok=True,
            justification=reason, meeting_id=None, result=f"purged:{removed}"))
        return removed

    # -- привилегированный доступ (право + обоснование + аудит) -------------

    def read(self, *, actor: str, permissions: Iterable[str], justification: str,
             meeting_id: str | None = None) -> list[CanonicalEvent]:
        """Прочитать контент — ТОЛЬКО с правом content:read и обоснованием.
        Любой доступ (успех/отказ) пишется в аудит (§I8)."""
        has_perm = CONTENT_READ_PERMISSION in set(permissions)
        ok = has_perm and bool(justification and justification.strip())
        self._audit.append(ContentAccessEntry(
            at=datetime.now(timezone.utc), actor=actor, permission_ok=has_perm,
            justification=justification, meeting_id=meeting_id,
            result="granted" if ok else "denied"))
        if not has_perm:
            raise AccessDenied(f"actor {actor!r} lacks {CONTENT_READ_PERMISSION!r}")
        if not (justification and justification.strip()):
            raise AccessDenied("justification required to read identified content")
        if meeting_id is None:
            return list(self._items)
        return [e for e in self._items if e.payload.get("meeting_id") == meeting_id]

    def audit_log(self) -> tuple[ContentAccessEntry, ...]:
        """Неизменяемый снимок журнала доступа."""
        return tuple(self._audit)
