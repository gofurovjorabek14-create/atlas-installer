"""AccumulatorService — единый инстанс накопителя на все платформы.

Один контур на весь процесс: consent → псевдонимизация → k-анонимный накопитель
(обезличенное) / изолированный content-vault (идентифицированный контент). Платформы
пишут в НЕГО через свои мосты, а не поднимают собственные копии. Это и есть «единый
сервер», куда стекаются данные всех слоёв.

Потокобезопасность: несколько платформ (потоков) пишут КОНКУРЕНТНО в один и тот же
накопитель, а `GlobalSink`/vault не рассчитаны на гонки. Поэтому мутации и запросы
идут под общим `RLock` — сериализованно. Для настоящего сетевого сервиса этот класс
оборачивается тонким API-слоем (FastAPI и т.п.), но контур — здесь один.

Процессный синглтон: `configure_accumulator(...)` задаёт инстанс (обычно на старте),
`get_accumulator()` возвращает его (ленивая инициализация с дефолтами, если не задан),
`reset_accumulator()` — сброс (для тестов).
"""

from __future__ import annotations

import os
import secrets
import threading
from datetime import datetime, timezone
from typing import Iterable

from iki_core.anonymity.query_guard import QuerySetGuard
from iki_core.consent.gate import Consent, ConsentGate, ConsentStore, InMemoryConsentStore
from iki_core.content.vault import ProtectedContentVault
from iki_core.events.envelope import CanonicalEvent
from iki_core.observability.metrics import ContourMetrics
from iki_core.pipeline import PipelineResult, UnifiedPipeline
from iki_core.pseudonymize.core import KeyEpoch, Pseudonymizer
from iki_core.sink.sink import GlobalSink, MartRow


def _resolve_pseudonym_key(explicit: bytes | None, persist_path: str | None) -> bytes:
    """Ключ псевдонимизации: явный → окружение → файл рядом с БД → случайный.

    Раньше здесь стояла константа, вшитая в исходник, поэтому У ВСЕХ развёртываний
    ключ был одинаковый — а зная его, псевдоним разворачивается обратно в субъекта.
    Теперь секрета в коде нет.

    Ключ обязан быть СТАБИЛЬНЫМ между перезапусками: иначе один и тот же субъект
    получит разные псевдонимы, и k-анонимные группы расщепятся. Поэтому в durable-
    режиме ключ хранится файлом рядом с базой и создаётся один раз; случайный
    ключ на процесс остаётся только для памяти (дев/тесты), где расщеплять нечего.

    Порядок: явный аргумент → `IKI_PSEUDONYM_KEY` → `<persist_path>/pseudonym.key`
    (создаётся при первом старте) → случайный на процесс.
    """
    if explicit is not None:
        return explicit
    env = os.environ.get("IKI_PSEUDONYM_KEY", "").strip()
    if env:
        return env.encode("utf-8")
    if persist_path is None:
        return secrets.token_bytes(32)          # в памяти: стабильность не нужна

    from pathlib import Path

    key_file = Path(persist_path) / "pseudonym.key"
    if key_file.exists():
        return key_file.read_bytes()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    key_file.write_bytes(key)
    try:                                        # только владелец (на POSIX)
        os.chmod(key_file, 0o600)
    except OSError:                             # Windows/ФС без прав — не критично
        pass
    return key


class AccumulatorService:
    """Единый потокобезопасный инстанс контура-накопителя на все платформы."""

    def __init__(self, *, pipeline: UnifiedPipeline | None = None, k: int = 5,
                 bucket_seconds: float | None = 3600.0,
                 consent_store: ConsentStore | None = None,
                 pseudonym_key: bytes | None = None,
                 persist_path: str | None = None,
                 query_guard: "QuerySetGuard | None" = None) -> None:
        self._lock = threading.RLock()
        self._stores: list = []          # долговечные хранилища (для close)
        # защита от разностных атак: действует на запросы с указанным актором
        # (то есть на всё, что приходит по сети). `query_guard=False` — отключить.
        self._query_guard = (QuerySetGuard(k=k) if query_guard is None
                             else (query_guard or None))
        if pipeline is None:
            if persist_path is not None:
                # DURABLE: журнал накопителя + сейф контента + согласия на SQLite.
                # Витрины/сейф восстанавливаются из файлов при старте — данные не пропадают.
                from pathlib import Path

                from iki_core.persistence.sqlite_store import (
                    SqliteConsentStore, SqliteContentStore, SqliteSinkStore)
                base = Path(persist_path)
                base.mkdir(parents=True, exist_ok=True)
                sink_store = SqliteSinkStore(base / "sink.db")
                content_store = SqliteContentStore(base / "vault.db")
                if consent_store is None:
                    consent_store = SqliteConsentStore(base / "consent.db")
                sink = GlobalSink(store=sink_store, k=k, bucket_seconds=bucket_seconds)
                vault = ProtectedContentVault(store=content_store)
                self._stores = [s for s in (sink_store, content_store, consent_store)
                                if hasattr(s, "close")]
            else:
                if consent_store is None:
                    consent_store = InMemoryConsentStore({})
                sink = GlobalSink(k=k, bucket_seconds=bucket_seconds)
                vault = ProtectedContentVault()
            self._consent_store = consent_store
            key = _resolve_pseudonym_key(pseudonym_key, persist_path)
            pipeline = UnifiedPipeline(
                consent_gate=ConsentGate(consent_store),
                pseudonymizer=Pseudonymizer([KeyEpoch(
                    "shared", key, datetime(2020, 1, 1, tzinfo=timezone.utc))]),
                sink=sink, content_vault=vault, metrics=ContourMetrics(),
            )
        else:
            self._consent_store = consent_store if consent_store is not None else InMemoryConsentStore({})
        self._pipeline = pipeline

    # -- приём (обезличенное → накопитель; идентифицированное → vault) --------

    def ingest(self, event: CanonicalEvent) -> PipelineResult:
        """Принять одно событие любой платформы через единый контур."""
        with self._lock:
            return self._pipeline.process(event)

    def ingest_many(self, events: Iterable[CanonicalEvent]) -> list[PipelineResult]:
        with self._lock:
            return [self._pipeline.process(e) for e in events]

    # -- согласие (единый источник истины для work/identified) ----------------

    def grant_consent(self, subject: str, *, scope: Iterable[str] = ("metadata_analytics",),
                      policy_version: str = "v3", granted_at: datetime | None = None) -> None:
        """Зарегистрировать согласие субъекта в общем контуре."""
        grant = getattr(self._consent_store, "grant", None)
        if grant is None:
            raise TypeError("consent store не поддерживает grant (задайте InMemoryConsentStore)")
        with self._lock:
            grant(Consent(subject, policy_version, tuple(scope),
                          granted_at or datetime.now(timezone.utc)))

    def handle_revocation(self, subject: str) -> bool:
        """Отзыв согласия + право на забвение (чистит контент субъекта из vault)."""
        with self._lock:
            return self._pipeline.handle_revocation(subject)

    # -- запросы (единая витрина по всем платформам) --------------------------

    def query(self, *, source: str | None = None,
              metric_fields: Iterable[str] = (),
              actor: str | None = None) -> list[MartRow]:
        """Единый k-анонимный запрос по общему накопителю (все источники сразу).

        При переданном `actor` включается защита от разностных атак (§13.5):
        `QuerySetGuard` помнит, какие размеры групп этот актор уже видел, и
        подавляет строку, чей новый размер отличается от виденного меньше чем на k.

        Зачем это нужно, хотя фильтров в запросе нет. Витрина бакетирована по
        времени, и актор, опрашивающий её раз за разом, видит, как счётчик группы
        растёт ПО ОДНОМУ субъекту. Наблюдение «в группе стало на одного больше
        в 14:00» вместе с внешним знанием (кто вошёл в здание) опознаёт человека —
        k-анонимность обходится наблюдением во времени, а не фильтром.

        Подавляется ОТДЕЛЬНАЯ строка, а не весь ответ: остальная витрина работает
        (тот же приём, что у k-анонимного подавления). Без `actor` — как раньше:
        вызов внутри процесса и так находится внутри контура доверия, у него есть
        ссылка на объект, и «защищать» его от самого себя было бы самообманом.
        """
        with self._lock:
            rows = self._pipeline._sink.query(source=source, metric_fields=metric_fields)
            if actor is None or self._query_guard is None:
                return rows
            return [self._guard_row(actor, source, row) for row in rows]

    def _guard_row(self, actor: str, source: str | None, row: MartRow) -> MartRow:
        """Пропустить строку через страж разностных атак; при риске — подавить."""
        if row.suppressed or row.subject_count is None:
            return row                       # уже подавлена либо субъектов нет
        # ведро сравнения: одна и та же группа в одном и том же временном окне.
        # `source` берётся из запроса: у MartRow своего поля источника нет, поэтому
        # при запросе «по всем источникам» одноимённые группы делят ведро — это
        # избыточно строго (лишнее подавление), но не протекает.
        key = (source or "*", row.key, row.time_bucket)
        if self._query_guard.check_and_record(actor, key, row.subject_count):
            return MartRow(row.key, None, None, row.event_count, True,
                           "query_set", row.time_bucket)
        return row

    def sources(self) -> set[str]:
        with self._lock:
            return self._pipeline._sink.sources()

    def total(self) -> int:
        with self._lock:
            return self._pipeline._sink.total()

    def read_content(self, *, actor: str, permissions: Iterable[str], justification: str,
                     meeting_id: str | None = None) -> list[CanonicalEvent]:
        """Привилегированное чтение идентифицированного контента (право+обоснование+аудит)."""
        with self._lock:
            return self._pipeline._content_vault.read(
                actor=actor, permissions=permissions, justification=justification,
                meeting_id=meeting_id)

    def stats(self) -> dict:
        """Обезличенный снимок метрик контура (события/дропы/по источникам/латентность)."""
        with self._lock:
            m = self._pipeline._metrics
            return m.snapshot() if m is not None else {}

    # -- retention (минимизация данных) ---------------------------------------

    def purge(self, *, now: datetime, sink_max_age_seconds: float,
              vault_ttl_seconds: float | None = None) -> dict:
        """Физически удалить данные старше срока в накопителе (и, опц., в vault)."""
        with self._lock:
            removed_sink = self._pipeline._sink.purge(now=now, max_age_seconds=sink_max_age_seconds)
            removed_vault = 0
            if vault_ttl_seconds is not None and self._pipeline._content_vault is not None:
                removed_vault = self._pipeline._content_vault.purge(now=now, ttl_seconds=vault_ttl_seconds)
            return {"sink_groups": removed_sink, "vault_items": removed_vault}

    def close(self) -> None:
        """Закрыть долговечные хранилища (файлы БД). Данные уже на диске."""
        with self._lock:
            for store in self._stores:
                try:
                    store.close()
                except Exception:
                    pass
            self._stores = []

    # -- доступ к внутренним контурам (для витрин/интеграции) ------------------

    @property
    def pipeline(self) -> UnifiedPipeline:
        """Единый конвейер — передаётся мостам платформ (общий инстанс)."""
        return self._pipeline

    @property
    def sink(self) -> GlobalSink:
        return self._pipeline._sink

    @property
    def vault(self) -> ProtectedContentVault | None:
        return self._pipeline._content_vault


# ---------------------------------------------------------------------------
# Процессный синглтон — «единый сервер», на который смотрят все платформы
# ---------------------------------------------------------------------------
_INSTANCE: AccumulatorService | None = None
_INSTANCE_LOCK = threading.Lock()


def configure_accumulator(**kwargs) -> AccumulatorService:
    """Задать (пере)создать общий инстанс накопителя. Обычно вызывается на старте
    процесса-сервиса; после этого все `get_accumulator()` возвращают его."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        _INSTANCE = AccumulatorService(**kwargs)
        return _INSTANCE


def get_accumulator() -> AccumulatorService:
    """Вернуть общий инстанс (ленивая инициализация с дефолтами, если не задан)."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = AccumulatorService()
        return _INSTANCE


def reset_accumulator() -> None:
    """Сбросить общий инстанс (для тестов/переинициализации)."""
    global _INSTANCE
    with _INSTANCE_LOCK:
        _INSTANCE = None
