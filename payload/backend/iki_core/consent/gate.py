"""Единый consent-контур над CanonicalEvent — один для всех платформ.

Обобщает consent-gate телефонов (§05) на весь язык событий:

* ANONYMOUS_OPERATIONAL (видео-подсчёт, аудио-событие зоны, рыночный сигнал) —
  субъекта нет, согласие субъекта НЕ требуется → пропускается.
* PERSONAL / SENSITIVE как КОНТЕНТ — никогда не анализируется → drop
  (для SENSITIVE обезличенный алерт-событие может идти как ANONYMOUS_OPERATIONAL
  через отдельный адаптер; здесь речь о контенте).
* WORK — требует ДЕЙСТВУЮЩЕГО согласия субъекта с нужным scope; иначе drop.
  Fail-closed: при неопределённости — drop (приватность важнее полноты).

Drop не несёт полезной нагрузки события наружу (MUST §05.4) — решение содержит
только служебные поля.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Callable, Protocol

from iki_core.events.envelope import CanonicalEvent


@dataclass(frozen=True)
class Consent:
    subject: str
    policy_version: str
    scope: tuple[str, ...]
    granted_at: datetime
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def covers(self, scope: str) -> bool:
        return self.active and scope in self.scope


class ConsentStore(Protocol):
    """Источник истины согласий (Identity-контур). Реальная реализация — БД."""

    def get(self, subject: str) -> Consent | None: ...


class InMemoryConsentStore:
    """In-memory согласия — dev/тесты (и как эталон контракта)."""

    def __init__(self, seed: dict[str, Consent] | None = None) -> None:
        self._store: dict[str, Consent] = dict(seed or {})

    def get(self, subject: str) -> Consent | None:
        return self._store.get(subject)

    def grant(self, consent: Consent) -> None:
        self._store[consent.subject] = consent

    def revoke(self, subject: str, *, at: datetime | None = None) -> bool:
        """Отзыв согласия субъекта — немедленно (I3 §05.5).

        Возвращает True, если согласие субъекта существовало (теперь отозвано);
        False — субъект неизвестен (безопасный no-op).

        `Consent` — frozen-датакласс, поэтому «отзыв» — это замена записи на копию
        с проставленным `revoked_at` (`dataclasses.replace`), а не мутация frozen-
        объекта на месте (тот hashable и мог бы быть где-то заалиасен). Идемпотентно:
        повторный отзыв сохраняет ПЕРВЫЙ момент отзыва.
        """
        c = self._store.get(subject)
        if c is None:
            return False
        if c.revoked_at is None:
            self._store[subject] = replace(c, revoked_at=at or datetime.now(timezone.utc))
        return True


@dataclass
class ConsentDecision:
    passed: bool
    reason: str
    event: CanonicalEvent | None = None            # проставлен consent_ok, если passed
    audit: dict = field(default_factory=dict)      # служебные поля без контента


class ConsentGate:
    """Единый шлюз согласия над CanonicalEvent."""

    def __init__(self, store: ConsentStore, *,
                 on_revoke: Callable[[str], None] | None = None) -> None:
        self._store = store
        # Хук инвалидации кэша решений по субъекту. Сейчас gate без кэша (решение
        # считается на каждый вызов), поэтому по умолчанию None. Точка расширения:
        # когда поверх gate появится кэш consent-решений, немедленность отзыва (I3)
        # обеспечивается сбросом записи субъекта здесь. Проводка — follow-up.
        self._on_revoke = on_revoke

    def evaluate(self, event: CanonicalEvent) -> ConsentDecision:
        # 1) обезличенное операционное — субъекта нет, согласие не требуется
        if not event.requires_consent():
            event.consent_ok = True
            return ConsentDecision(True, "no_subject", event)

        # 2) личное/чувствительное как контент — никогда не анализируется
        if event.is_droppable_content():
            return self._drop(event, "class_" + event.privacy_class.value)

        # 3) work — нужно действующее согласие субъекта с нужным scope
        subject = event.subject_identifier()
        if not subject:
            return self._drop(event, "subject_unresolved")
        consent = self._store.get(subject)
        if consent is None:
            return self._drop(event, "no_consent")
        if not consent.active:
            # согласие было, но ОТОЗВАНО — учитываем немедленно (I3 §05.5)
            return self._drop(event, "revoked")
        if event.consent_scope and not consent.covers(event.consent_scope):
            return self._drop(event, "scope_missing")

        event.consent_ok = True
        event.payload["policy_version"] = consent.policy_version
        return ConsentDecision(True, "granted", event)

    def handle_revocation(self, subject: str, *, at: datetime | None = None) -> bool:
        """Первоклассный отзыв согласия — контур обязан учесть СРАЗУ (I3 §05.5).

        Помечает согласие субъекта отозванным в источнике истины и сбрасывает
        возможный кэш решений gate (`on_revoke`-хук). После этого следующее WORK-
        событие субъекта отбрасывается с причиной `revoked` (см. `evaluate`).

        Возвращает True, если согласие субъекта существовало (и теперь отозвано);
        False — субъект неизвестен (безопасный no-op). Идентичность субъекта
        наружу не выносится: это управляющая операция, не аналитика.
        """
        revoke = getattr(self._store, "revoke", None)
        if callable(revoke):
            result = revoke(subject, at=at)
            # store.revoke может вернуть bool (известен ли субъект) или None (старый контракт)
            known = bool(result) if result is not None else (self._store.get(subject) is not None)
        else:
            # источник истины без прямого revoke (напр. реальная БД, куда отзыв
            # приходит из Identity-контура): согласие уже помечено там — здесь
            # только инвалидация локального кэша.
            known = self._store.get(subject) is not None
        self._invalidate(subject)
        return known

    def _invalidate(self, subject: str) -> None:
        """Сброс возможного кэша решений по субъекту (хук немедленности отзыва)."""
        if self._on_revoke is not None:
            self._on_revoke(subject)

    def _drop(self, event: CanonicalEvent, reason: str) -> ConsentDecision:
        # MUST: контент не выносится — только служебные поля
        return ConsentDecision(
            False, reason, None,
            audit={"event_id": str(event.event_id), "source": event.source.value,
                   "kind": event.kind, "reason": reason,
                   "ts": datetime.now(timezone.utc).isoformat()},
        )
