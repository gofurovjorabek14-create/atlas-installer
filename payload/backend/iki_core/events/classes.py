"""Единый словарь классов приватности и источников — язык гармонизации платформ.

Любое событие любой платформы (телефоны, видео-локатор, аудио-локатор, Iki)
описывается этими общими понятиями, поэтому все компоненты говорят на одном
языке и питаются через один privacy-контур.
"""

from __future__ import annotations

from enum import Enum


class PrivacyClass(str, Enum):
    """Класс приватности события — определяет, как с ним обращаться.

    * WORK — рабочая коммуникация/активность привязанного субъекта; анализируется
      ТОЛЬКО при действующем согласии (телефоны §06).
    * PERSONAL — личное; никогда не анализируется, отбрасывается.
    * SENSITIVE — чувствительное (HR/здоровье/профсоюз/бедствие); никогда не
      анализируется как контент, только защищённые события/алерты.
    * ANONYMOUS_OPERATIONAL — обезличенная операционная метрика/событие, НЕ
      привязанное к личности (подсчёт людей, аудио-событие о зоне, рыночный
      сигнал). Согласия субъекта не требует, т.к. субъекта нет.
    """

    WORK = "work"
    PERSONAL = "personal"
    SENSITIVE = "sensitive"
    ANONYMOUS_OPERATIONAL = "anonymous_operational"
    # Полный контент С ИДЕНТИФИКАЦИЕЙ личности (расшифровка речи совещаний +
    # голосовая биометрия «Iki субтитры»). Максимальная чувствительность:
    # НЕ обезличивается (идентификация — суть продукта), обрабатывается ТОЛЬКО
    # при явном расширенном согласии, хранится в ИЗОЛИРОВАННОМ защищённом контуре
    # (не в общем k-анонимном накопителе), доступ — по правам + аудит.
    IDENTIFIED_CONTENT = "identified_content"

    def requires_subject_consent(self) -> bool:
        """Нужно ли согласие конкретного субъекта для обработки этого класса."""
        return self in (PrivacyClass.WORK, PrivacyClass.PERSONAL,
                        PrivacyClass.SENSITIVE, PrivacyClass.IDENTIFIED_CONTENT)

    def is_analyzable_content(self) -> bool:
        """Допустим ли контентный анализ. PERSONAL/SENSITIVE — никогда.
        IDENTIFIED_CONTENT анализируется (расшифровка), но ИЗОЛИРОВАННО (§ vault)."""
        return self in (PrivacyClass.WORK, PrivacyClass.ANONYMOUS_OPERATIONAL,
                        PrivacyClass.IDENTIFIED_CONTENT)

    def is_identified_content(self) -> bool:
        """Идентифицированный контент → отдельный защищённый маршрут, не k-анонимный."""
        return self is PrivacyClass.IDENTIFIED_CONTENT

    def goes_to_anonymous_sink(self) -> bool:
        """Идёт ли класс в ОБЩИЙ обезличенный накопитель. Идентифицированный
        контент — нет (у него отдельный защищённый контур)."""
        return not self.is_identified_content()


class DataSource(str, Enum):
    """Источник события — какая платформа/слой его породил."""

    # Цифровой слой (платформа телефонов)
    PHONE_MESSAGE = "phone_message"
    PHONE_USAGE = "phone_usage"
    PHONE_SCREEN = "phone_screen"
    # Физический слой — видео-локатор
    VIDEO_DETECTION = "video_detection"
    VIDEO_FLOW = "video_flow"
    VIDEO_SAFETY = "video_safety"
    # Физический слой — аудио-локатор
    AUDIO_EVENT = "audio_event"
    # Расшифровка видео/совещаний с идентификацией спикеров (Iki субтитры)
    MEETING_TRANSCRIPT = "meeting_transcript"
    # Аналитический мозг (Iki)
    MARKET_SIGNAL = "market_signal"
    # Контур разведки (OSINT) — лиды из открытых источников под мандатом. Мандат —
    # правовое основание СБОРА (узда в market-brain/iki.osint); хаб — основание
    # ХРАНЕНИЯ: инфра-находки без личности идут как операционные, находки о сущности
    # с PII псевдонимизируются ядром (сырой идентификатор в накопитель не попадает).
    OSINT_INFRA = "osint_infra"        # инфраструктурная находка (домен/IP/сертификат)
    OSINT_ENTITY = "osint_entity"      # находка о сущности с PII (e-mail/лицо/утечка)
    # Служебные
    CONSENT_REVOKED = "consent_revoked"

    def layer(self) -> str:
        """Слой системы: digital | physical | content | brain | recon | control."""
        if self.name.startswith("PHONE"):
            return "digital"
        if self.name.startswith(("VIDEO", "AUDIO")):
            return "physical"
        if self.name.startswith("OSINT"):
            return "recon"
        if self == DataSource.MEETING_TRANSCRIPT:
            return "content"
        if self == DataSource.MARKET_SIGNAL:
            return "brain"
        return "control"


# Дефолтный требуемый scope согласия по источнику.
DEFAULT_CONSENT_SCOPE: dict[DataSource, str] = {
    DataSource.PHONE_MESSAGE: "metadata_analytics",
    DataSource.PHONE_USAGE: "metadata_analytics",
    DataSource.PHONE_SCREEN: "screen_capture",
    # Субтитры — расширенное согласие: запись/расшифровка речи + голосовая биометрия.
    DataSource.MEETING_TRANSCRIPT: "speech_transcription",
}

# ЕДИНЫЙ источник истины: прямые идентификаторы, недопустимые в аналитическом
# контуре (§04/§07/I4). Все модули (envelope.strip, sink.reject, privacy.invariants)
# берут список ОТСЮДА — рассинхрон списков = утечка идентификатора.
DIRECT_IDENTIFIERS: tuple[str, ...] = (
    "full_name", "employee_no", "device_ref", "raw_subject_id",
    "badge", "plate", "face", "voice", "biometric",
)
DIRECT_IDENTIFIERS_SET = frozenset(DIRECT_IDENTIFIERS)
