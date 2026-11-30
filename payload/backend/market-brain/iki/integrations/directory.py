"""Каталог платформ — расширяемый реестр систем, к которым подключается Iki.

«Интеграция во все платформы» = этот справочник + коннекторы по транспорту. Каждая
запись — :class:`Platform` (категория, транспорт, тип авторизации, ToS-флаг, известные
PII-поля). Список пополняется без переработки ядра. Значения ToS консервативны:
если платформа явно запрещает автоматический доступ, приём заблокирован governance'ом.
"""

from __future__ import annotations

from typing import Dict, List

from .schema import Platform


#: стартовый каталог (пополняемый). Категории: crm/erp/warehouse/analytics/saas/
#: storage/webhook/spreadsheet/public.
_PLATFORMS: List[Platform] = [
    # УНИВЕРСАЛЬНОЕ подключение — любой источник по ТИПУ КАНАЛА, а не по бренду.
    # Это основной путь: бренды ниже — лишь пресеты поверх тех же транспортов.
    Platform("custom_sql", "Любая база данных (SQL)", "warehouse", "sql", "basic"),
    Platform("custom_rest", "Любой REST API / веб-сервис", "saas", "rest", "api_key"),
    # Подпись перечисляет то, что приём ЧИТАЕТ (`iki/приём_любого.py`), а не
    # три формата из первой редакции: клиент, подключивший DBF старой 1С, видел
    # у него тип «CSV / JSON / XLSX» и справедливо не понимал, что подключил.
    Platform("custom_file", "Любой файл (Excel, CSV, DBF, XML, ODS, SQLite и другие)",
             "storage", "file", "none"),
    Platform("custom_webhook", "Любой вебхук (push)", "webhook", "stream", "none"),
    # CRM
    Platform("salesforce", "Salesforce", "crm", "rest", "oauth2",
             default_pii_fields=("email", "phone", "name")),
    Platform("hubspot", "HubSpot", "crm", "rest", "oauth2",
             default_pii_fields=("email", "phone")),
    Platform("amocrm", "amoCRM", "crm", "rest", "oauth2",
             default_pii_fields=("email", "phone", "name")),
    Platform("bitrix24", "Битрикс24", "crm", "rest", "oauth2",
             default_pii_fields=("email", "phone", "name")),
    # ERP / учёт
    Platform("sap", "SAP", "erp", "rest", "oauth2"),
    # 1С 8.3 через стандартный интерфейс OData — справочники, документы, регистры
    # накопления со ссылками между ними (этап 4 ТЗ приёма, 09.10.2026). В каталоге
    # виден только с флагом IKI_1C_ODATA (см. all_platforms).
    Platform("1c_odata", "1С:Предприятие 8.3 (OData)",
             "erp", "odata", "basic",
             note="только чтение (GET); логин и пароль пользователя 1С с правом на "
                  "стандартный интерфейс OData хранятся отдельно от подключения"),
    Platform("odoo", "Odoo", "erp", "rest", "api_key"),
    Platform("1c", "1С:Предприятие", "erp", "rest", "basic"),
    # Склады данных / БД
    Platform("postgres", "PostgreSQL", "warehouse", "sql", "basic"),
    Platform("snowflake", "Snowflake", "warehouse", "sql", "oauth2"),
    Platform("bigquery", "BigQuery", "warehouse", "sql", "oauth2"),
    Platform("clickhouse", "ClickHouse", "warehouse", "sql", "basic"),
    # Аналитика / продукт
    Platform("ga4", "Google Analytics 4", "analytics", "rest", "oauth2"),
    Platform("amplitude", "Amplitude", "analytics", "rest", "api_key"),
    Platform("mixpanel", "Mixpanel", "analytics", "rest", "api_key"),
    # BI / отчётность
    Platform("powerbi", "Power BI", "analytics", "rest", "oauth2"),
    Platform("tableau", "Tableau", "analytics", "rest", "oauth2"),
    Platform("metabase", "Metabase", "analytics", "rest", "api_key"),
    Platform("bi_generic", "BI-отчёт (REST/выгрузка)", "analytics", "rest", "api_key"),
    # Соцсети / реклама
    Platform("instagram", "Instagram", "social", "rest", "oauth2",
             default_pii_fields=("username", "full_name")),
    Platform("facebook", "Facebook", "social", "rest", "oauth2",
             default_pii_fields=("username", "full_name")),
    Platform("telegram", "Telegram", "social", "rest", "api_key",
             default_pii_fields=("username", "phone")),
    # Склад / инвентарь
    Platform("warehouse_report", "Отчёты по складам (БД/выгрузка)", "warehouse",
             "sql", "basic"),
    Platform("moysklad", "МойСклад", "warehouse", "rest", "api_key"),
    # SaaS / коллаборация
    Platform("notion", "Notion", "saas", "rest", "oauth2"),
    Platform("gsheets", "Google Sheets", "spreadsheet", "rest", "oauth2"),
    Platform("airtable", "Airtable", "saas", "rest", "api_key"),
    # Банки / платёжные системы / карты (финансовая разведка)
    Platform("bank_core", "Банковская АБС (выписки/операции)", "warehouse", "sql",
             "basic", default_pii_fields=("holder_name", "account_number")),
    Platform("click", "Click", "saas", "rest", "api_key",
             default_pii_fields=("phone", "holder_name")),
    Platform("payme", "Payme", "saas", "rest", "api_key",
             default_pii_fields=("phone", "holder_name")),
    Platform("uzcard", "UzCard (процессинг)", "warehouse", "sql", "basic",
             default_pii_fields=("card_number", "holder_name")),
    Platform("humo", "HUMO (процессинг)", "warehouse", "sql", "basic",
             default_pii_fields=("card_number", "holder_name")),
    Platform("swift", "SWIFT/межбанк", "warehouse", "sql", "basic"),
    # Хранилища / файлы / стримы
    Platform("s3", "S3-совместимое хранилище", "storage", "file", "api_key"),
    Platform("csv", "CSV/файловый экспорт", "storage", "file", "none"),
    Platform("webhook", "Входящий вебхук", "webhook", "stream", "none"),
    # Встроенный/тестовый
    Platform("memory", "Встроенный источник", "public", "memory", "none"),

    # --- Расширение 2026-07-27: отрасли за пределами банка/розницы ---------
    # Касса / точки продаж (розница, HoReCa)
    Platform("square_pos", "Square POS", "pos", "rest", "api_key"),
    Platform("poster_pos", "Poster POS", "pos", "rest", "api_key"),
    Platform("iiko", "iiko (HoReCa)", "pos", "rest", "api_key"),
    Platform("toast_pos", "Toast POS", "pos", "rest", "oauth2"),
    Platform("lightspeed", "Lightspeed Retail", "pos", "rest", "oauth2"),
    # E-commerce / маркетплейсы
    Platform("shopify", "Shopify", "ecommerce", "rest", "oauth2"),
    Platform("woocommerce", "WooCommerce", "ecommerce", "rest", "api_key"),
    Platform("magento", "Magento / Adobe Commerce", "ecommerce", "rest", "oauth2"),
    Platform("wildberries", "Wildberries (кабинет продавца)", "ecommerce", "rest",
             "api_key"),
    Platform("ozon", "Ozon (кабинет продавца)", "ecommerce", "rest", "api_key"),
    Platform("uzum_market", "Uzum Market (кабинет продавца)", "ecommerce", "rest",
             "api_key"),
    # Бухгалтерия и отчётность
    Platform("quickbooks", "QuickBooks", "accounting", "rest", "oauth2"),
    Platform("xero", "Xero", "accounting", "rest", "oauth2"),
    Platform("freshbooks", "FreshBooks", "accounting", "rest", "oauth2"),
    Platform("kontur_extern", "Контур.Экстерн", "accounting", "rest", "api_key"),
    # HR и кадры
    Platform("bamboohr", "BambooHR", "hr", "rest", "api_key"),
    Platform("workday", "Workday HCM", "hr", "rest", "oauth2"),
    Platform("deel", "Deel", "hr", "rest", "api_key"),
    Platform("hibob", "HiBob", "hr", "rest", "api_key"),
    # Промышленный IoT / SCADA / историки данных (завод, цех, добыча) --
    # честная оговорка (note): ни у одной из этих систем нет отдельного
    # "промышленного" транспорта -- используется тот же sql/rest, что и
    # везде, просто через СУБД/API, которые эта конкретная система реально
    # выставляет наружу (см. transports.py::sql_transport про MSSQL).
    Platform("opc_ua", "OPC UA (промышленный протокол)", "industrial_iot", "sql",
             "basic", note=(
                 "OPC UA сам по себе -- бинарный протокол (opc.tcp://), НЕ SQL; "
                 "платформа его напрямую не читает. Через transport=\"sql\" "
                 "подключается SQL-совместимый историк/шлюз, которым OPC UA-сервер "
                 "обычно снабжён на практике (например, MSSQL-база историка). "
                 "Без такого шлюза это подключение не заработает -- честно "
                 "предупреждаем, не выдаём за прямую поддержку протокола.")),
    Platform("aveva_pi", "AVEVA / OSIsoft PI System (историк данных)",
             "industrial_iot", "sql", "basic", note=(
                 "Через PI SQL Data Access/PI OLEDB (обычно поверх MSSQL). "
                 "PI Web API (REST) в этом коннекторе не используется.")),
    Platform("wonderware", "Wonderware (AVEVA)", "industrial_iot", "sql", "basic",
             note="AVEVA/Wonderware Historian обычно работает поверх Microsoft SQL Server."),
    Platform("siemens_wincc", "Siemens WinCC (SCADA)", "industrial_iot", "sql",
             "basic", note=("WinCC Tag/Alarm Logging по умолчанию хранится в "
                            "Microsoft SQL Server -- к нему и подключается этот коннектор.")),
    Platform("ignition_scada", "Ignition (Inductive Automation)", "industrial_iot",
             "rest", "api_key"),
    # Core-banking / процессинг (сверх Click/Payme/UzCard/HUMO/SWIFT выше)
    Platform("temenos", "Temenos (core banking)", "core_banking", "sql", "basic"),
    Platform("oracle_flexcube", "Oracle FLEXCUBE", "core_banking", "sql", "basic"),
    Platform("diasoft", "Diasoft (core banking)", "core_banking", "sql", "basic"),
    Platform("colvir", "Colvir (core banking)", "core_banking", "sql", "basic"),
    # Логистика / управление перевозками
    Platform("sap_tm", "SAP Transportation Management", "logistics", "rest",
             "oauth2"),
    Platform("cargowise", "CargoWise (WiseTech)", "logistics", "rest", "api_key"),
    Platform("logistics_1c", "1С:Логистика", "logistics", "rest", "basic"),
    # Здравоохранение
    Platform("medicine_1c", "1С:Медицина", "healthcare", "sql", "basic",
             default_pii_fields=("patient_name", "diagnosis")),
    Platform("openmrs", "OpenMRS", "healthcare", "rest", "api_key",
             default_pii_fields=("patient_name", "diagnosis")),
    Platform("epic_emr", "Epic Systems (EMR)", "healthcare", "rest", "oauth2",
             default_pii_fields=("patient_name", "diagnosis")),
    # Телеком OSS/BSS
    Platform("amdocs", "Amdocs (OSS/BSS)", "telecom", "rest", "oauth2"),
    Platform("netcracker", "Netcracker (OSS/BSS)", "telecom", "rest", "oauth2"),
    # Страхование — администрирование полисов
    Platform("guidewire", "Guidewire", "insurance", "rest", "oauth2"),
    Platform("duck_creek", "Duck Creek Technologies", "insurance", "rest", "oauth2"),
    # Недвижимость / управление объектами
    Platform("yardi", "Yardi", "real_estate", "rest", "oauth2"),
    Platform("mri_software", "MRI Software", "real_estate", "rest", "oauth2"),
    # Госреестры (Узбекистан)
    Platform("mygov_uz", "my.gov.uz (госуслуги)", "government", "rest", "api_key",
             tos_allows_automated=False),
    Platform("soliq_uz", "soliq.uz (налоговый комитет)", "government", "rest",
             "api_key", tos_allows_automated=False),
]

_BY_KEY: Dict[str, Platform] = {p.key: p for p in _PLATFORMS}


def all_platforms() -> List[Platform]:
    # Новое за флагом (правило ТЗ приёма): без IKI_1C_ODATA тип 1С по OData в
    # каталоге не показывается; уже сохранённые подключения get_platform находит.
    from ..config import odata_1c_default
    if odata_1c_default():
        return list(_PLATFORMS)
    return [p for p in _PLATFORMS if p.transport != "odata"]


def get_platform(key: str) -> Platform:
    if key not in _BY_KEY:
        raise KeyError(f"неизвестная платформа '{key}'")
    return _BY_KEY[key]


def register_platform(p: Platform) -> None:
    """Добавить платформу в каталог (расширение без переработки ядра)."""
    _BY_KEY[p.key] = p
    _PLATFORMS.append(p)


def by_category(category: str) -> List[Platform]:
    return [p for p in _PLATFORMS if p.category == category]


__all__ = ["all_platforms", "get_platform", "register_platform", "by_category"]
