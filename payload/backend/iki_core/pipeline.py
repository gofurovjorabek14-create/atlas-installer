"""Единый privacy-конвейер — сердце гармонизации платформ.

Событие ЛЮБОЙ платформы (телефон/видео/аудио/Iki/субтитры/OSINT-разведка),
приведённое к CanonicalEvent, проходит единый contour, но МАРШРУТИЗИРУЕТСЯ по классу
приватности. OSINT-находки — такой же слой: инфра-находки идут обезличенным
операционным потоком, а находки с PII псевдонимизируются здесь же (мандат — основание
СБОРА в market-brain, хаб — основание ХРАНЕНИЯ; см. iki_core/fusion/iki_osint.py):

    CanonicalEvent
        │
        ▼  consent-gate (единый)      — work/identified требуют согласия; operational
        │                               проходит; personal/sensitive-контент отбрасывается
        ▼  РАЗВИЛКА по классу приватности
        ├─ обезличенный поток ──▶ pseudonymize → strip → global sink (k-анонимно)
        └─ IDENTIFIED_CONTENT ──▶ БЕЗ обезличивания → protected content vault
                                   (доступ по правам + аудит; §content)

Обезличенное копится в общем k-анонимном накопителе; идентифицированный контент
(субтитры: речь + голосовая биометрия) НЕ обезличивается и идёт в изолированный
защищённый vault. Платформы не дублируют эти шаги — они дают события, а контур один.
"""

from __future__ import annotations

from dataclasses import dataclass

from iki_core.consent.gate import ConsentGate
from iki_core.content.vault import ProtectedContentVault
from iki_core.events.envelope import CanonicalEvent
from iki_core.observability.metrics import ContourMetrics
from iki_core.pseudonymize.core import Pseudonymizer, PseudonymizationUnavailable
from iki_core.sink.sink import DirectIdentifierRejected, GlobalSink


@dataclass
class PipelineResult:
    ingested: bool
    reason: str
    event: CanonicalEvent | None = None


class UnifiedPipeline:
    """Единый конвейер с маршрутизацией по классу приватности. Общий для всех платформ."""

    def __init__(self, *, consent_gate: ConsentGate, pseudonymizer: Pseudonymizer,
                 sink: GlobalSink, content_vault: ProtectedContentVault | None = None,
                 metrics: ContourMetrics | None = None) -> None:
        self._consent = consent_gate
        self._pseudonymizer = pseudonymizer
        self._sink = sink
        self._content_vault = content_vault
        self._metrics = metrics       # опциональная наблюдаемость (None → no-op)

    def process(self, event: CanonicalEvent) -> PipelineResult:
        m = self._metrics
        if m is not None:
            m.record_event(source=event.source, privacy_class=event.privacy_class)

        # 1) единый consent (для identified_content — тоже требует явного согласия)
        decision = self._consent.evaluate(event)
        if not decision.passed:
            if m is not None:
                m.record_dropped(reason=decision.reason, source=event.source)
                if event.requires_consent():
                    m.record_consent_check(granted=False)
            return PipelineResult(False, decision.reason)
        event = decision.event  # type: ignore[assignment]
        if m is not None and event.requires_consent():
            m.record_consent_check(granted=True)

        # 2) РАЗВИЛКА: идентифицированный контент (субтитры) — в защищённый vault,
        # БЕЗ обезличивания (кто говорил — суть) и не в общий k-анонимный накопитель.
        if event.privacy_class.is_identified_content():
            if self._content_vault is None:
                if m is not None:
                    m.record_dropped(reason="content_vault_not_configured", source=event.source)
                return PipelineResult(False, "content_vault_not_configured")
            self._content_vault.ingest(event)
            if m is not None:
                m.record_passed(source=event.source)
            return PipelineResult(True, "vaulted", event)

        # 3) обезличенный поток: псевдонимизация субъекта (если он есть)
        subject = event.subject_ref
        if subject is not None and not subject.startswith("u_"):
            try:
                event.pseudonym = self._pseudonymizer.pseudonymize(subject)
            except PseudonymizationUnavailable:
                # MUST §07.7: ключ недоступен -> НЕ пишем PII, fail-closed
                if m is not None:
                    m.record_dropped(reason="pseudonymization_unavailable", source=event.source)
                return PipelineResult(False, "pseudonymization_unavailable")
            if m is not None:
                m.record_pseudonymization()
        elif subject is not None:            # уже псевдоним
            event.pseudonym = subject

        # 4) БЕЗУСЛОВНОЕ стирание прямых идентификаторов — безопасно и для
        # operational-событий без субъекта (fast-path, когда стирать нечего).
        event.strip_direct_identifiers()

        # 5) единый накопитель (страховка: отвергнутый прямой идентификатор →
        # чистый drop, а не необработанное исключение).
        try:
            self._sink.ingest(event)
        except DirectIdentifierRejected:
            if m is not None:
                m.record_dropped(reason="direct_identifier_rejected", source=event.source)
            return PipelineResult(False, "direct_identifier_rejected")
        if m is not None:
            m.record_passed(source=event.source)
            m.record_sink_ingest(source=event.source)
        return PipelineResult(True, "ingested", event)

    def handle_revocation(self, subject: str) -> bool:
        """Единая точка отзыва согласия (I3): помечает согласие отозванным
        немедленно И реализует ПРАВО НА ЗАБВЕНИЕ — физически удаляет контент
        субъекта из защищённого vault (обезличенные k-анонимные агрегаты субъекта
        отдельно не содержат, поэтому не подлежат удалению по одному отзыву — как в
        DPIA телефонов). Возвращает True, если субъект был известен."""
        known = self._consent.handle_revocation(subject)
        if self._content_vault is not None:
            self._content_vault.purge_subject(subject, reason="consent_revoked")
        return known
