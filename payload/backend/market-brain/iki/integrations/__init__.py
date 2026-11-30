"""Слой клиентских интеграций Iki — подключение к АВТОРИЗОВАННЫМ системам, за флагом.

Iki подключается к системам, которые авторизовал клиент (CRM/ERP/склад данных/
аналитика/SaaS), и тянет данные в world-model/онтологию, где над ними работают
действия и каскад-симуляция. Максимизация охвата — но по закону:

* приём проходит гейт **согласия** (``ConsentScope``) и **ToS** платформы;
* берутся ТОЛЬКО явно смапленные поля (**минимизация данных**), PII тегируется;
* всё несёт **провенанс** и контент-хэш линидж (как во всём Iki).

За флагом ``IKI_INTEGRATIONS`` (по умолчанию выкл): при OFF пакет не импортируется,
поток и выдача байт-в-байт прежние. Каталог платформ пополняется без переработки ядра.
"""

from __future__ import annotations

from .schema import (Platform, ConsentScope, FieldMapping, IntegrationBinding,
                     IngestRecord, IngestReport, PLATFORM_CATEGORIES, LAWFUL_BASES)
from .directory import (all_platforms, get_platform, register_platform, by_category)
from .base import (PlatformConnector, MemoryConnector, RestConnector,
                   SqlConnector, FileConnector, DEFAULT_CONNECTORS)
from .store import IntegrationStore
from .runtime import IntegrationHub

__all__ = [
    "Platform", "ConsentScope", "FieldMapping", "IntegrationBinding",
    "IngestRecord", "IngestReport", "PLATFORM_CATEGORIES", "LAWFUL_BASES",
    "all_platforms", "get_platform", "register_platform", "by_category",
    "PlatformConnector", "MemoryConnector", "RestConnector", "SqlConnector",
    "FileConnector", "DEFAULT_CONNECTORS", "IntegrationStore", "IntegrationHub",
]
