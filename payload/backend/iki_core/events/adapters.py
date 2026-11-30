"""Адаптеры: нативные события каждой платформы → единый CanonicalEvent.

Это стыковка гармонизации — доказательство, что все четыре компонента говорят на
одном языке. Каждый адаптер принимает нативные данные платформы и возвращает
CanonicalEvent, дальше с ним работает ОДИН privacy-контур (consent → pseudonymize
→ k-anonymity → sink), не зная про исходную платформу.

Адаптеры намеренно тонкие и не тянут зависимости самих платформ — принимают
простые dict/значения, чтобы iki_core оставался автономным фундаментом.

`occurred_at` (опц.) — время события платформы: пробрасывается в CanonicalEvent,
чтобы работала ВРЕМЕННÁЯ корреляция (бакетирование накопителя по окнам). Без него
поведение прежнее (событие без времени — одна вечная ячейка).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from iki_core.events.classes import DataSource, PrivacyClass
from iki_core.events.envelope import CanonicalEvent


def from_phone_message(payload: Mapping[str, Any], *, device_ref: str | None = None,
                       occurred_at: datetime | None = None) -> CanonicalEvent:
    """Цифровой слой: рабочее сообщение телефона (metadata, не тело) → WORK."""
    channel = payload.get("channel_class", "work")
    privacy = {
        "work": PrivacyClass.WORK,
        "personal": PrivacyClass.PERSONAL,
        "sensitive": PrivacyClass.SENSITIVE,
    }.get(channel, PrivacyClass.WORK)
    return CanonicalEvent(
        source=DataSource.PHONE_MESSAGE, kind="message.sent", privacy_class=privacy,
        payload=dict(payload), subject_ref=device_ref or payload.get("sender_pseudonym"),
        group_key=payload.get("team") or payload.get("chat_id"), occurred_at=occurred_at,
    )


def from_phone_usage(payload: Mapping[str, Any], *, device_ref: str | None = None,
                     occurred_at: datetime | None = None) -> CanonicalEvent:
    """Цифровой слой: app-usage телефона → WORK (метаданные использования)."""
    return CanonicalEvent(
        source=DataSource.PHONE_USAGE, kind="device.usage", privacy_class=PrivacyClass.WORK,
        payload=dict(payload), subject_ref=device_ref, group_key=payload.get("team"),
        occurred_at=occurred_at,
    )


def from_video_detection(*, camera_id: str, site_id: str, cls: str, count: int = 1,
                         zone: str | None = None, severity: str | None = None,
                         detail: Mapping[str, Any] | None = None,
                         occurred_at: datetime | None = None) -> CanonicalEvent:
    """Физический слой (видео): обезличенная детекция/ситуация → ANONYMOUS_OPERATIONAL.

    Субъекта НЕТ (класс объекта/ситуация, не личность) — согласие субъекта не
    требуется. `cls` — класс объекта ИЛИ вид ситуации (crowd/fall/fire/…);
    `severity` и числовые поля `detail` (напр. people/queue_len) сохраняются как
    обезличенные метрики зоны."""
    payload: dict[str, Any] = {"camera_id": camera_id, "class": cls, "count": count, "zone": zone}
    if severity is not None:
        payload["severity"] = severity
    if detail:
        # только обезличенные значения-метрики; личностные ключи и так не попадают
        payload.update({str(k): v for k, v in detail.items()})
    return CanonicalEvent(
        source=DataSource.VIDEO_DETECTION, kind=f"detection.{cls}",
        privacy_class=PrivacyClass.ANONYMOUS_OPERATIONAL,
        payload=payload,
        group_key=f"{site_id}:{zone}" if zone else site_id, occurred_at=occurred_at,
    )


def from_audio_event(*, camera_id: str, site_id: str, kind: str, severity: str,
                     zone: str | None = None, distress: bool = False,
                     occurred_at: datetime | None = None) -> CanonicalEvent:
    """Физический слой (аудио): обезличенное событие безопасности → ANONYMOUS_OPERATIONAL.

    Все аудио-события (включая сигнал бедствия) — это ОБЕЗЛИЧЕННЫЕ АЛЕРТЫ о зоне/
    времени, а не контент речи и не привязка к личности. Поэтому класс —
    ANONYMOUS_OPERATIONAL: событие ДОЛЖНО дойти до контура и поднять тревогу
    («зовут на помощь в зоне X»), а не быть отброшенным как sensitive-контент.
    Флаг `distress` в payload лишь помечает приоритет алерта — сама речь не
    распознаётся и не хранится (см. локатор: SPEECH_CONTENT_TRANSCRIPTION off)."""
    return CanonicalEvent(
        source=DataSource.AUDIO_EVENT, kind=f"audio.{kind}",
        privacy_class=PrivacyClass.ANONYMOUS_OPERATIONAL,
        payload={"camera_id": camera_id, "severity": severity, "zone": zone, "distress": distress},
        group_key=f"{site_id}:{zone}" if zone else site_id, occurred_at=occurred_at,
    )


def from_meeting_transcript(*, speaker_id: str, meeting_id: str, text: str | None = None,
                            segments: list | None = None, voice_matched: bool = False,
                            occurred_at: datetime | None = None) -> CanonicalEvent:
    """Контентный слой (Iki субтитры): расшифровка речи С ИДЕНТИФИКАЦИЕЙ спикера.

    Класс IDENTIFIED_CONTENT — максимально чувствительный: НЕ обезличивается
    (кто говорил — суть продукта), обрабатывается ТОЛЬКО при явном согласии
    (scope speech_transcription) и идёт в ИЗОЛИРОВАННЫЙ защищённый контур
    (content vault), а не в общий k-анонимный накопитель. `voice_matched` — был
    ли спикер опознан по голосовому отпечатку (voice biometrics)."""
    return CanonicalEvent(
        source=DataSource.MEETING_TRANSCRIPT, kind="transcript.segment",
        privacy_class=PrivacyClass.IDENTIFIED_CONTENT,
        subject_ref=speaker_id,      # идентификация сохраняется (не псевдоним)
        payload={"meeting_id": meeting_id, "text": text, "segments": segments or [],
                 "voice_matched": voice_matched},
        group_key=meeting_id, occurred_at=occurred_at,
    )


def from_market_signal(*, geo: str, metric: str, value: float, segment: str | None = None,
                       occurred_at: datetime | None = None) -> CanonicalEvent:
    """Аналитический мозг (Iki): рыночный/поведенческий сигнал → ANONYMOUS_OPERATIONAL.

    Работает на синтетической популяции — реальных субъектов нет."""
    # Число кладём под ИМЕНЕМ метрики (а не под общим "value"): тогда несколько
    # метрик одного (geo, segment) — yes_rate/final_yes/elasticity — не складываются
    # в накопителе в одну сумму, а остаются раздельными полями витрины (как work_ms
    # у телефонов / people у видео).
    return CanonicalEvent(
        source=DataSource.MARKET_SIGNAL, kind=f"market.{metric}",
        privacy_class=PrivacyClass.ANONYMOUS_OPERATIONAL,
        payload={"geo": geo, "segment": segment, metric: value},
        group_key=f"{geo}:{segment}" if segment else geo, occurred_at=occurred_at,
    )


def from_osint_infra(*, typology: str, entity: str, severity: float, case_ref: str,
                     seed_kind: str = "", evidence: int = 0,
                     occurred_at: datetime | None = None) -> CanonicalEvent:
    """Контур разведки (OSINT): ИНФРАСТРУКТУРНАЯ находка → ANONYMOUS_OPERATIONAL.

    Домен/поддомен/IP/сертификат — не личность, субъекта нет → согласие субъекта
    не требуется, находка идёт в общий k-анонимный накопитель как операционный
    сигнал (коррелирует с другими слоями). `entity` — инфра-значение (не PII);
    `severity` — приоритет ВНИМАНИЯ (не вероятность вины). Группировка — по делу
    (`case_ref`), не по сырой цели (цель может быть PII)."""
    return CanonicalEvent(
        source=DataSource.OSINT_INFRA, kind=f"osint.{typology}",
        privacy_class=PrivacyClass.ANONYMOUS_OPERATIONAL,
        payload={"typology": typology, "entity": entity, "severity": float(severity),
                 "evidence": int(evidence), "seed_kind": seed_kind},
        group_key=case_ref, occurred_at=occurred_at,
    )


def from_osint_entity(*, typology: str, subject_pii: str, severity: float, case_ref: str,
                      seed_kind: str = "", occurred_at: datetime | None = None) -> CanonicalEvent:
    """Контур разведки (OSINT): находка о СУЩНОСТИ С PII → псевдонимизируется ядром.

    E-mail/лицо/утечка — идентификатор кладётся в `subject_ref`, и единый privacy-
    контур превращает его в псевдоним (`u_…`), физически стирая сырой идентификатор:
    в k-анонимный накопитель попадает только псевдоним + обезличенные метрики. Как
    аудио-алерт о человеке идёт обезличенным сигналом зоны — так и лид разведки идёт
    псевдонимизированным сигналом. Мандат (правовое основание сбора) обеспечен выше
    по потоку (`ReconEngine.scan` требует operator+mandate+case_ref). Сырой
    идентификатор в payload НЕ кладётся (только в защищённом OSINT-аудите)."""
    return CanonicalEvent(
        source=DataSource.OSINT_ENTITY, kind=f"osint.{typology}",
        privacy_class=PrivacyClass.ANONYMOUS_OPERATIONAL,
        subject_ref=subject_pii,        # → псевдонимизация + стирание в контуре
        payload={"typology": typology, "severity": float(severity), "pii": True,
                 "seed_kind": seed_kind},
        group_key=case_ref, occurred_at=occurred_at,
    )
