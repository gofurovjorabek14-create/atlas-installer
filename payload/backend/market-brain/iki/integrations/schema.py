"""Схемы слоя интеграций — платформы, биндинги, согласие, маппинг, приём.

Iki подключается к системам, которые АВТОРИЗОВАЛ клиент, и тянет оттуда данные в
world-model/онтологию. Максимизация охвата — но по закону: каждый приём проходит
гейт согласия (:class:`ConsentScope`) и ToS источника, ingest'ятся ТОЛЬКО явно
смапленные поля (минимизация данных), PII помечается, всё несёт провенанс.

Линидж тот же, что во всём Iki: контент-хэш id без времени (``wde.model.content_hash``).
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from ..wde.model import content_hash


#: категории платформ, к которым подключается Iki. Расширено (2026-07-27) под
#: отрасли за пределами банка/розницы — завод (industrial_iot), страховая
#: (insurance), телеком (telecom), логистика (logistics) и т.д. — без
#: изменения уже существующих категорий (см. README форка: "не дробя").
PLATFORM_CATEGORIES = ("crm", "erp", "warehouse", "analytics", "saas",
                       "storage", "webhook", "spreadsheet", "social", "public",
                       "pos", "ecommerce", "accounting", "hr", "industrial_iot",
                       "core_banking", "logistics", "healthcare", "telecom",
                       "insurance", "real_estate", "government")
#: транспорты приёма; «odata» — 1С 8.3 через стандартный OData (этап 4 ТЗ приёма,
#: iki/integrations/коннектор_1с.py)
TRANSPORTS = ("rest", "sql", "file", "stream", "memory", "odata")
#: правовые основания обработки (GDPR-совместимо)
LAWFUL_BASES = ("contract", "consent", "legitimate_interest", "legal_obligation")


@dataclass(frozen=True)
class Platform:
    """Описание внешней платформы-источника (каталог коннекторов)."""
    key: str                          # "salesforce" | "postgres" | "hubspot"
    name: str
    category: str                     # см. PLATFORM_CATEGORIES
    transport: str                    # см. TRANSPORTS
    auth_kind: str = "api_key"        # oauth2 | api_key | basic | none
    tos_allows_automated: bool = True # ToS допускает автоматический доступ
    default_pii_fields: tuple = ()    # известные PII-поля этой платформы
    note: str = ""                    # честная оговорка о транспорте/охвате (если есть)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ConsentScope:
    """Согласие клиента на приём: цель + правовое основание + удержание."""
    client_id: str
    purpose: str                      # для чего используются данные
    lawful_basis: str = "contract"    # см. LAWFUL_BASES
    granted: bool = False             # без явного согласия приём запрещён
    retention_days: int = 365
    allowed_categories: tuple = ()    # какие категории полей разрешены (пусто = все смапленные)
    consent_id: str = ""

    def resolved_id(self) -> str:
        return self.consent_id or ("c_" + content_hash(
            self.client_id, self.purpose, self.lawful_basis, self.granted)[:14])

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["consent_id"] = self.resolved_id()
        return d


@dataclass(frozen=True)
class FieldMapping:
    """Маппинг поля источника → свойство целевого объекта онтологии."""
    source_field: str
    target_prop: str
    is_pii: bool = False
    category: str = "general"         # для сверки с allowed_categories согласия
    transform: str = "none"           # none | lower | round2 | to_number

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class IntegrationBinding:
    """Пер-клиентское подключение к платформе (без секрета — только ссылка на него)."""
    client_id: str
    platform_key: str
    credentials_ref: str              # ХЭНДЛ секрета в хранилище, НЕ сам секрет
    consent: ConsentScope
    field_map: List[FieldMapping] = field(default_factory=list)
    target_object_type: str = ""      # ObjectType онтологии, куда ложатся записи
    pk_field: str = ""                # какое поле источника — первичный ключ объекта
    endpoint: str = ""                # url/таблица/путь ресурса
    enabled: bool = True
    name: str = ""                    # человекочитаемое имя подключения (для UI)
    binding_id: str = ""
    #: ВОДЯНОЙ ЗНАК (09.10.2026, этап 3 ТЗ приёма; флаг IKI_INCREMENTAL): колонка
    #: источника, по которой видно новое и изменённое, — дата изменения или
    #: растущий номер. Ставится ТОЛЬКО подтверждением человека (автопривязка
    #: лишь предлагает, iki/integrations/инкремент.py). Пусто — полная выгрузка.
    watermark_field: str = ""
    #: REST: имя параметра запроса «с какого значения» (``updated_since``…), если
    #: API его понимает; пусто — REST забирается целиком, как раньше.
    watermark_param: str = ""

    def __post_init__(self) -> None:
        if not self.binding_id:
            self.binding_id = "b_" + content_hash(
                self.client_id, self.platform_key, self.endpoint,
                self.credentials_ref)[:14]

    def to_dict(self) -> Dict[str, Any]:
        d = {"binding_id": self.binding_id, "client_id": self.client_id,
             "platform_key": self.platform_key,
             "credentials_ref": self.credentials_ref,
             "consent": self.consent.to_dict(),
             "field_map": [m.to_dict() for m in self.field_map],
             "target_object_type": self.target_object_type,
             "pk_field": self.pk_field, "endpoint": self.endpoint,
             "enabled": self.enabled, "name": self.name}
        # Водяной знак — только если задан: запись подключения без него
        # остаётся побайтно прежней.
        if self.watermark_field:
            d["watermark_field"] = self.watermark_field
        if self.watermark_param:
            d["watermark_param"] = self.watermark_param
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "IntegrationBinding":
        """Пересобрать биндинг из сохранённой записи (``IntegrationStore.bindings()``).

        Общая точка для всего, что синхронизирует по сохранённому биндингу —
        и ручной вызов из ``POST /api/sources/sync``, и автономный демон
        (:mod:`iki.integrations_daemon`) — одна реализация, не две копии."""
        c = d.get("consent") or {}
        consent = ConsentScope(
            client_id=c.get("client_id", d.get("client_id", "default")),
            purpose=c.get("purpose", ""), lawful_basis=c.get("lawful_basis", "contract"),
            granted=bool(c.get("granted", False)),
            allowed_categories=tuple(c.get("allowed_categories", []) or ()),
            consent_id=c.get("consent_id", ""))
        fmap = [FieldMapping(source_field=m["source_field"], target_prop=m["target_prop"],
                             is_pii=bool(m.get("is_pii", False)),
                             category=m.get("category", "general"),
                             transform=m.get("transform", "none"))
                for m in d.get("field_map", []) if m.get("source_field")]
        return cls(
            client_id=d.get("client_id", "default"), platform_key=d.get("platform_key", ""),
            credentials_ref=d.get("credentials_ref", ""), consent=consent, field_map=fmap,
            target_object_type=d.get("target_object_type", ""),
            pk_field=d.get("pk_field", ""), endpoint=d.get("endpoint", ""),
            enabled=bool(d.get("enabled", True)),
            name=d.get("name", ""), binding_id=d.get("binding_id", ""),
            watermark_field=d.get("watermark_field", "") or "",
            watermark_param=d.get("watermark_param", "") or "")


@dataclass
class IngestRecord:
    """Принятая единица данных (после минимизации/маппинга) с провенансом."""
    binding_id: str
    client_id: str
    platform_key: str
    pk: str
    props: Dict[str, Any]
    pii_fields: List[str]
    fetched_at: float
    consent_id: str
    rid: str = ""

    def __post_init__(self) -> None:
        if not self.rid:
            self.rid = "ir_" + content_hash(self.binding_id, self.pk, self.props)[:14]

    def to_dict(self) -> Dict[str, Any]:
        return {"rid": self.rid, "binding_id": self.binding_id,
                "client_id": self.client_id, "platform_key": self.platform_key,
                "pk": self.pk, "props": self.props, "pii_fields": self.pii_fields,
                "fetched_at": self.fetched_at, "consent_id": self.consent_id}


@dataclass
class IngestReport:
    """Итог синка: сколько принято/отклонено и почему (аудит governance)."""
    binding_id: str
    accepted: int = 0
    rejected: int = 0
    reasons: Dict[str, int] = field(default_factory=dict)
    pii_fields_seen: List[str] = field(default_factory=list)
    records: List[IngestRecord] = field(default_factory=list)
    note: str = ""
    #: Лежат ли в ``records`` ВСЕ принятые записи. Приём по умолчанию их не
    #: копит (O(строк) памяти на миллионах платежей); пустой список при
    #: ``records_kept=False`` значит «не собирали», а не «ничего не приняли».
    records_kept: bool = True
    #: Выборка упёрлась в предел транспорта — таблица принята НЕ целиком
    #: (этап 3 ТЗ приёма: обрезка на 100 000 строк шла молча).
    truncated: bool = False

    def reject(self, reason: str) -> None:
        self.rejected += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def to_dict(self) -> Dict[str, Any]:
        return {"binding_id": self.binding_id, "accepted": self.accepted,
                "rejected": self.rejected, "reasons": self.reasons,
                "pii_fields_seen": sorted(set(self.pii_fields_seen)),
                "records": [r.to_dict() for r in self.records],
                "records_kept": self.records_kept, "note": self.note}


__all__ = ["PLATFORM_CATEGORIES", "TRANSPORTS", "LAWFUL_BASES", "Platform",
           "ConsentScope", "FieldMapping", "IntegrationBinding", "IngestRecord",
           "IngestReport"]
