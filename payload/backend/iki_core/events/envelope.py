"""Канонический конверт события — единая обёртка для ВСЕХ платформ.

Событие любого источника (сообщение телефона, видео-детекция, аудио-событие,
рыночный сигнал Iki) укладывается в один `CanonicalEvent` с общими privacy-полями.
Это то, на чём держится гармонизация: один consent-контур, одна псевдонимизация,
одна k-анонимность, один накопитель работают над этим типом, не зная, какая
платформа его породила.

Совместимо по духу с `platform_core.contracts.envelope.Envelope` (телефоны) и
событиями локаторов — адаптеры (events/adapters.py) приводят их к этому виду.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from iki_core.events.classes import (
    DEFAULT_CONSENT_SCOPE,
    DIRECT_IDENTIFIERS as _DIRECT_IDENTIFIERS,
    DIRECT_IDENTIFIERS_SET as _DIRECT_IDENTIFIERS_SET,
    DataSource,
    PrivacyClass,
)


@dataclass(slots=True)
class CanonicalEvent:
    """Единое событие платформы. Обезличенные данные — в payload.

    `slots=True` — быстрее создание и доступ (горячий путь: миллионы событий)."""

    source: DataSource
    kind: str
    privacy_class: PrivacyClass
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: UUID = field(default_factory=uuid4)
    # Время: None => проставится один раз в __post_init__ (один datetime.now на всё).
    occurred_at: datetime | None = None
    received_at: datetime | None = None
    # Субъект: сырой ref до псевдонимизации (удаляется в §07); pseudonym — после.
    subject_ref: str | None = None
    pseudonym: str | None = None
    # Согласие
    consent_scope: str | None = None      # какой scope нужен (None => не требуется)
    consent_ok: bool = False
    # Измерение k-анонимности (команда/зона/сегмент/период-ключ)
    group_key: str | None = None
    trace_id: str = ""

    def __post_init__(self) -> None:
        if self.occurred_at is None or self.received_at is None:
            now = datetime.now(timezone.utc)          # один вызов на событие
            if self.occurred_at is None:
                self.occurred_at = now
            if self.received_at is None:
                self.received_at = now
        # дефолтный scope согласия по источнику для WORK. Пустой scope ("") тоже
        # трактуется как отсутствующий → проставляется дефолт (fail-closed: событие,
        # требующее согласия, не должно иметь «пустой» scope, обходящий проверку).
        if not self.consent_scope and self.privacy_class.requires_subject_consent():
            self.consent_scope = DEFAULT_CONSENT_SCOPE.get(self.source, "metadata_analytics")

    # -- privacy-логика (единая для всех платформ) --------------------------

    def requires_consent(self) -> bool:
        """Нужно ли согласие субъекта. ANONYMOUS_OPERATIONAL — нет (субъекта нет)."""
        return self.privacy_class.requires_subject_consent()

    def subject_identifier(self) -> str | None:
        """Текущий идентификатор субъекта: pseudonym, иначе сырой ref."""
        return self.pseudonym or self.subject_ref

    def strip_direct_identifiers(self) -> None:
        """MUST §07: после псевдонимизации прямые идентификаторы удаляются везде.

        Быстрый путь: если в payload нет ни одного прямого идентификатора (обычный
        случай), цикл pop пропускается."""
        self.subject_ref = None
        if _DIRECT_IDENTIFIERS_SET.isdisjoint(self.payload):
            return
        for f in _DIRECT_IDENTIFIERS:
            self.payload.pop(f, None)

    def is_droppable_content(self) -> bool:
        """PERSONAL/SENSITIVE как контент — всегда drop (никогда не анализ)."""
        return not self.privacy_class.is_analyzable_content()

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": str(self.event_id),
            "source": self.source.value,
            "kind": self.kind,
            "privacy_class": self.privacy_class.value,
            "occurred_at": self.occurred_at.isoformat(),
            "received_at": self.received_at.isoformat(),
            "subject_ref": self.subject_ref,
            "pseudonym": self.pseudonym,
            "consent_scope": self.consent_scope,
            "consent_ok": self.consent_ok,
            "group_key": self.group_key,
            "trace_id": self.trace_id,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CanonicalEvent":
        """Восстановить событие из `to_dict` (round-trip для сетевого накопителя)."""
        return cls(
            source=DataSource(d["source"]),
            kind=d["kind"],
            privacy_class=PrivacyClass(d["privacy_class"]),
            payload=dict(d.get("payload") or {}),
            event_id=UUID(d["event_id"]) if d.get("event_id") else uuid4(),
            occurred_at=datetime.fromisoformat(d["occurred_at"]) if d.get("occurred_at") else None,
            received_at=datetime.fromisoformat(d["received_at"]) if d.get("received_at") else None,
            subject_ref=d.get("subject_ref"),
            pseudonym=d.get("pseudonym"),
            consent_scope=d.get("consent_scope"),
            consent_ok=bool(d.get("consent_ok", False)),
            group_key=d.get("group_key"),
            trace_id=d.get("trace_id", ""),
        )
