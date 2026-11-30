# Переменные окружения

Список собран автоматически по коду `payload/` (вызовы `os.environ.get`, `os.getenv`, `os.environ[...]`, `ключ(...)`).
Переменные-флаги `IKI_<МОДУЛЬ>` включают и выключают модули; часть из них относится к частям, вырезанным из банковской
поставки (Метатрон, вуз, геостратегия и др.), и в этой версии ни на что не влияет.
Значения, помеченные «секрет», задавать только в окружении или в локальном `.env`, не в git. Шаблон — `config/runtime.env.example`.

Для сборки: `ATLAS_ASSETS_DIR`, `ISCC` (см. `config/build.env.example`).

Всего переменных: 144.

| Переменная | Секрет | Где читается |
|---|---|---|
| `ALPHAVANTAGE_KEY` | секрет | `backend/market-brain/atlas_core/публичные.py`, `backend/market-brain/tests/test_atlas_core_publichnye.py` |
| `ATLAS_ALLOW_BROWSER` |  | `backend/market-brain/iki/api/только_атлас.py` |
| `ATLAS_CORE_CACHE` |  | `backend/market-brain/atlas_core/scraper.py` |
| `ATLAS_CORE_FFC` |  | `backend/market-brain/atlas_core/ffc.py` |
| `ATLAS_DATA_DIR` |  | `backend/market-brain/atlas_core/market_radar.py` |
| `ATLAS_ENV_REPAIR_DONE` |  | `backend/market-brain/start_pc.py` |
| `ATLAS_HTTPS` |  | `backend/market-brain/iki/api/server.py` |
| `ATLAS_LOG_ANSWERS` |  | `backend/market-brain/iki/api/server.py` |
| `ATLAS_ONLY_APP` |  | `backend/market-brain/iki/api/только_атлас.py` |
| `ATLAS_OPEN` |  | `backend/market-brain/iki/банк/платформа/ядро.py` |
| `ATLAS_OWN_MACHINE` |  | `backend/market-brain/iki/license_state.py` |
| `ATLAS_PROMISES` |  | `backend/market-brain/iki/api/server.py` |
| `ATLAS_SKIP_ENV_CHECK` |  | `backend/market-brain/start_pc.py` |
| `HOST` |  | `backend/market-brain/main.py`, `backend/market-brain/start_pc.py` |
| `IKI_1C_ODATA` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_ACCURACY` |  | `backend/market-brain/iki/config.py` |
| `IKI_AGENTS` |  | `backend/market-brain/iki/config.py` |
| `IKI_AGENTS_SELF` |  | `backend/market-brain/iki/самоулучшение/__init__.py` |
| `IKI_ALERTS_DAEMON` |  | `backend/market-brain/iki/config.py`, `backend/market-brain/tests/test_chetvyortyy_kontur_vklyuchyon.py` |
| `IKI_ATLAS` |  | `backend/atlas-cycle-component/atlas/config.py` |
| `IKI_BANK_DB` |  | `backend/market-brain/iki/банк/платформа/общее.py`, `backend/market-brain/tests/test_банк_платформа.py`, `backend/market-brain/ретро_проверка/показ/проверка_как_настоящий_банк.py` |
| `IKI_BANK_MAPPING` |  | `backend/market-brain/iki/банк/платформа/источники.py`, `backend/market-brain/ретро_проверка/показ/проверка_как_настоящий_банк.py` |
| `IKI_BANK_PACKET_DAYS` |  | `backend/market-brain/iki/банк/платформа/ядро.py` |
| `IKI_BANK_PLATFORM_DIR` |  | `backend/market-brain/iki/банк/платформа/общее.py`, `backend/market-brain/tests/test_банк_платформа.py`, `backend/market-brain/ретро_проверка/показ/проверка_как_настоящий_банк.py` |
| `IKI_BASKET` |  | `backend/market-brain/iki/config.py` |
| `IKI_BRAIN` |  | `backend/market-brain/iki/config.py` |
| `IKI_CAUSAL` |  | `backend/market-brain/iki/config.py` |
| `IKI_CLIENT_DB_DSN` | секрет | `backend/market-brain/iki/integrations/transports.py` |
| `IKI_COMPETITOR_INTEL` |  | `backend/market-brain/iki/config.py` |
| `IKI_CORE_ENDPOINT` |  | `backend/market-brain/iki/config.py` |
| `IKI_CORE_MODEL_AUTODL` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_MODEL_CACHE` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_MODEL_INTERNET` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_MODEL_REQUIRE_HASH` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_MODEL_SOURCE` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_MODEL_URL` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_CORE_SECRET` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_CORE_TOKEN` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_DATA_DIR` |  | `backend/atlas-cycle-component/atlas/config.py`, `backend/market-brain/iki/api/tls.py`, `backend/market-brain/iki/config.py` и ещё 6 |
| `IKI_DECISION_MODE` |  | `backend/market-brain/iki/config.py` |
| `IKI_DEMO_CAP` |  | `backend/market-brain/iki/api/server.py` |
| `IKI_DISCOVER` |  | `backend/market-brain/iki/api/server.py` |
| `IKI_DOMINANCE` |  | `backend/market-brain/iki/config.py` |
| `IKI_ENGINE` |  | `backend/market-brain/iki/engine/engine.py` |
| `IKI_EVENTS_DAEMON` |  | `backend/market-brain/iki/config.py` |
| `IKI_EXPERIMENTS` |  | `backend/market-brain/iki/config.py` |
| `IKI_FEDERATION` |  | `backend/market-brain/iki/config.py` |
| `IKI_FFC` |  | `backend/market-brain/iki/config.py` |
| `IKI_FININT` |  | `backend/market-brain/iki/config.py` |
| `IKI_FLOW_ROOTS` |  | `backend/market-brain/iki/поток/конвейер.py` |
| `IKI_FOLDER_WATCH` |  | `backend/market-brain/iki/config.py` |
| `IKI_FORECAST` |  | `backend/market-brain/iki/config.py` |
| `IKI_FUZZY_STITCH` |  | `backend/market-brain/iki/config.py` |
| `IKI_GEO` |  | `backend/market-brain/iki/api/server.py` |
| `IKI_GEOSTRATEGY` |  | `backend/market-brain/iki/config.py` |
| `IKI_GROUNDTRUTH` |  | `backend/market-brain/iki/config.py` |
| `IKI_HISTORY` |  | `backend/market-brain/iki/config.py` |
| `IKI_HISTORY_OFFLINE` |  | `backend/market-brain/iki/config.py` |
| `IKI_HUB_TOKEN` | секрет | `backend/iki_core/service/net.py`, `backend/market-brain/iki/api/server.py` |
| `IKI_HUB_URL` |  | `backend/market-brain/iki/api/server.py` |
| `IKI_HYPOTHESES` |  | `backend/market-brain/iki/config.py` |
| `IKI_INCREMENTAL` |  | `backend/market-brain/iki/config.py` |
| `IKI_INDUSTRY` |  | `backend/market-brain/iki/config.py` |
| `IKI_INGEST_CACHE_MB` |  | `backend/market-brain/iki/integrations/store.py`, `backend/market-brain/tests/test_zhurnal_priyoma_lenivyy.py` |
| `IKI_INGEST_RESIDENT_ROWS` |  | `backend/market-brain/iki/integrations/store.py`, `backend/market-brain/tests/test_zhurnal_priyoma_lenivyy.py` |
| `IKI_INTAKE_BUDGET` |  | `backend/market-brain/iki/config.py` |
| `IKI_INTAKE_DEADLINE` |  | `backend/market-brain/iki/config.py` |
| `IKI_INTEGRATIONS` |  | `backend/market-brain/iki/config.py` |
| `IKI_INTEGRATIONS_DAEMON` |  | `backend/market-brain/iki/config.py` |
| `IKI_INTEGRITY` |  | `backend/market-brain/iki/config.py` |
| `IKI_KEEP_TEST_TMP` |  | `backend/market-brain/conftest.py` |
| `IKI_LEARNING` |  | `backend/market-brain/iki/config.py` |
| `IKI_LICENSE` |  | `backend/market-brain/iki/license_state.py` |
| `IKI_LICENSE_DAEMON` |  | `backend/market-brain/iki/config.py` |
| `IKI_LICENSE_KEY` | секрет | `backend/market-brain/iki/api/server.py` |
| `IKI_LINKGRAPH` |  | `backend/market-brain/iki/config.py` |
| `IKI_MACRO` |  | `backend/market-brain/iki/config.py` |
| `IKI_MAIL_INTAKE` |  | `backend/market-brain/iki/config.py` |
| `IKI_MANDATE` |  | `backend/market-brain/iki/config.py` |
| `IKI_METATRON` |  | `backend/market-brain/iki/api/server.py`, `backend/market-brain/iki/config.py` |
| `IKI_METATRON_TRIAL` |  | `backend/market-brain/iki/config.py` |
| `IKI_MFI` |  | `backend/market-brain/iki/config.py` |
| `IKI_MINIO_ACCESS` | секрет | `backend/iki_core/models/bootstrap.py` |
| `IKI_MINIO_BUCKET` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_MINIO_ENDPOINT` |  | `backend/iki_core/models/bootstrap.py` |
| `IKI_MINIO_SECRET` | секрет | `backend/iki_core/models/bootstrap.py` |
| `IKI_MODEL_DIR` |  | `backend/market-brain/iki/hypotheses/runtime.py` |
| `IKI_MORPH` |  | `backend/market-brain/iki/config.py` |
| `IKI_NEWS_RSS` |  | `backend/market-brain/iki/autoscan.py` |
| `IKI_OCR` |  | `backend/market-brain/iki/config.py` |
| `IKI_OCR_BIN` |  | `backend/market-brain/iki/config.py` |
| `IKI_ONTOLOGY` |  | `backend/market-brain/iki/config.py` |
| `IKI_OSINT` |  | `backend/market-brain/iki/config.py` |
| `IKI_PARTNER_CHECK` |  | `backend/market-brain/iki/config.py` |
| `IKI_PII_AT_INGEST` |  | `backend/market-brain/iki/config.py`, `backend/market-brain/tests/test_obezlichivanie.py` |
| `IKI_PROCESS_MINING` |  | `backend/market-brain/iki/config.py` |
| `IKI_PSEUDONYM_KEY` | секрет | `backend/iki_core/service/accumulator.py` |
| `IKI_REACTIVE` |  | `backend/market-brain/iki/config.py` |
| `IKI_RECOGNIZE_AFTER_INGEST` |  | `backend/market-brain/iki/после_приёма.py` |
| `IKI_RECONCILE_EVERY` |  | `backend/market-brain/iki/config.py` |
| `IKI_RECONCILE_HOURS` |  | `backend/market-brain/iki/config.py` |
| `IKI_RESPONSE` |  | `backend/market-brain/iki/config.py` |
| `IKI_ROOMS` |  | `backend/market-brain/iki/config.py` |
| `IKI_SATELLITE` |  | `backend/market-brain/iki/config.py` |
| `IKI_SCALE` |  | `backend/market-brain/iki/config.py` |
| `IKI_SOVEREIGN` |  | `backend/market-brain/iki/config.py` |
| `IKI_STRATEGIC` |  | `backend/market-brain/iki/config.py` |
| `IKI_TELEGRAM_BOT_TOKEN` | секрет | `backend/market-brain/iki/verification.py` |
| `IKI_TELEMETRY` |  | `backend/market-brain/iki/config.py` |
| `IKI_TELEMETRY_CLIENT_ID` |  | `backend/market-brain/iki/config.py` |
| `IKI_TELEMETRY_ENDPOINT` |  | `backend/market-brain/iki/config.py` |
| `IKI_TELEMETRY_TOKEN` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_TENDENCIES` |  | `backend/market-brain/iki/config.py` |
| `IKI_TEST_DB_SERVERS` |  | `backend/market-brain/tests/_вуз_живые_субд.py` |
| `IKI_TEST_MARIADB_DIR` |  | `backend/market-brain/tests/_вуз_живые_субд.py` |
| `IKI_TEST_PG_DIR` |  | `backend/market-brain/tests/_вуз_живые_субд.py` |
| `IKI_TOTP_SECRET` | секрет | `backend/market-brain/iki/api/access.py`, `backend/market-brain/start_pc.py` |
| `IKI_UNIVERSITY` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_ASOF` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_AUDIENCE` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_DB` |  | `backend/market-brain/iki/config.py`, `backend/market-brain/start_pc.py` |
| `IKI_UNIVERSITY_DB_EXPLORER` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_DB_EXPLORER_PII` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_DB_EXPLORER_ROLES` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_EXTENSION_IDS` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_ISSUER` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_MAP` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_PORTAL_URL` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_SAMPLE` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_SSO_ROLES` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_SSO_SECRET` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_SSO_SECRET_FILE` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_SSO_SECRET_PREV` | секрет | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_TRUST_PROXY` |  | `backend/market-brain/iki/config.py` |
| `IKI_UNIVERSITY_WIDGET_ORIGINS` |  | `backend/market-brain/iki/config.py` |
| `IKI_VIEWS` |  | `backend/market-brain/iki/config.py` |
| `IKI_WARGAME` |  | `backend/market-brain/iki/config.py` |
| `IKI_WEB_CACHE` |  | `backend/market-brain/iki/intake/webfetch.py` |
| `IKI_WEB_CACHE_TTL` |  | `backend/market-brain/iki/intake/webfetch.py` |
| `IKI_WEB_FAIL_TTL` |  | `backend/market-brain/iki/intake/webfetch.py` |
| `IKI_WHATSAPP_PHONE_ID` |  | `backend/market-brain/iki/verification.py` |
| `IKI_WHATSAPP_TOKEN` | секрет | `backend/market-brain/iki/verification.py` |
| `IKI_WINDOWS` |  | `backend/market-brain/iki/config.py` |
| `PORT` |  | `backend/market-brain/main.py`, `backend/market-brain/start_pc.py` |
