"""Долговечное хранилище на SQLite (stdlib) — чтобы данные не пропадали при перезапуске.

Фундамент — на стандартной библиотеке, поэтому durable-слой тоже без внешнего сервера:
`sqlite3` (один файл, транзакции, WAL). Три хранилища под три контура накопителя:

* `SqliteSinkStore` — долговечный ЖУРНАЛ обезличенных событий накопителя. Витрины/агрегаты
  (k-анонимность) держатся в памяти для скорости и ВОССТАНАВЛИВАЮТСЯ из журнала при старте
  (повтор событий через тот же `_accumulate` даёт тот же результат — точно, детерминированно).
* `SqliteContentStore` — долговечное хранилище защищённого контента (сейф субтитров).
* `SqliteConsentStore` — долговечные согласия (кто на что согласился), переживают перезапуск.

Приватность не меняется: в журнал накопителя пишется то же обезличенное событие (после
псевдонимизации и стирания прямых идентификаторов), контент — в отдельный файл-сейф.
Ключ псевдонимизации фиксирован у сервиса, поэтому один субъект → тот же псевдоним и после
перезапуска (k-анонимные группы не «расщепляются»).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Iterable

from iki_core.consent.gate import Consent
from iki_core.events.envelope import CanonicalEvent


def _connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")       # устойчивость к сбоям + конкурентность чтения
    conn.execute("PRAGMA synchronous=NORMAL")     # разумный баланс надёжность/скорость
    return conn


# ---------------------------------------------------------------------------
# Журнал накопителя (реализует контракт SinkStore: append / all / __len__)
# ---------------------------------------------------------------------------
class SqliteSinkStore:
    """Долговечный журнал обезличенных событий накопителя.

    Журнал append-only ДЛЯ ЗАПИСИ, но не для retention: срок хранения обязан
    действовать и на диске, иначе `GlobalSink.purge` вычистит только память, а
    перезапуск воскресит удалённое из журнала (минимизация данных, §15, была бы
    обещанием без исполнения). Поэтому рядом с событием пишутся три колонки
    группировки — `source`, `group_key`, `ts`, — по которым `purge_groups`
    удаляет ровно те окна, которые накопитель удалил у себя.

    Колонки дублируют то, что лежит внутри JSON-блоба, намеренно: удаление по
    сроку не должно требовать разбора блоба каждой строки.
    """

    #: колонки группировки, добавляемые к историческим базам при открытии
    _GROUP_COLUMNS = (("source", "TEXT NOT NULL DEFAULT ''"),
                      ("group_key", "TEXT NOT NULL DEFAULT ''"),
                      ("ts", "REAL NOT NULL DEFAULT 0"))

    def __init__(self, path: str | Path) -> None:
        self._conn = _connect(path)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS events "
            "(seq INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL, "
            " source TEXT NOT NULL DEFAULT '', group_key TEXT NOT NULL DEFAULT '', "
            " ts REAL NOT NULL DEFAULT 0)")
        self._migrate()
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS events_group "
            "ON events (source, group_key, ts)")
        self._conn.commit()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ схема
    def _migrate(self) -> None:
        """Довести историческую базу (seq, data) до текущей схемы и заполнить колонки.

        Без бэкфилла старые строки остались бы с пустой группой и не удалялись бы
        никогда — то есть ровно тот баг, который здесь чинится, только тише."""
        have = {r[1] for r in self._conn.execute("PRAGMA table_info(events)")}
        added = [name for name, decl in self._GROUP_COLUMNS if name not in have]
        for name, decl in self._GROUP_COLUMNS:
            if name not in have:
                self._conn.execute(f"ALTER TABLE events ADD COLUMN {name} {decl}")
        if not added:
            return
        rows = list(self._conn.execute("SELECT seq, data FROM events"))
        for seq, blob in rows:
            src, gkey, ts = self._group_of(CanonicalEvent.from_dict(json.loads(blob)))
            self._conn.execute(
                "UPDATE events SET source = ?, group_key = ?, ts = ? WHERE seq = ?",
                (src, gkey, ts, seq))
        self._conn.commit()

    @staticmethod
    def _group_of(event: CanonicalEvent) -> tuple[str, str, float]:
        """Ключ группировки события — ТЕ ЖЕ правила, что в `GlobalSink._accumulate`.

        Расхождение здесь означало бы, что накопитель и журнал чистят разные группы,
        поэтому подстановка `_ungrouped` и обработка отсутствующего времени повторены
        буквально."""
        return (event.source.value,
                event.group_key or "_ungrouped",
                event.occurred_at.timestamp() if event.occurred_at is not None else 0.0)

    # ------------------------------------------------------------------ запись
    def append(self, event: CanonicalEvent) -> None:
        payload = json.dumps(event.to_dict(), default=str, ensure_ascii=False)
        src, gkey, ts = self._group_of(event)
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (data, source, group_key, ts) VALUES (?, ?, ?, ?)",
                (payload, src, gkey, ts))
            self._conn.commit()

    # ------------------------------------------------------------------ чтение
    def all(self) -> list[CanonicalEvent]:
        with self._lock:
            cur = self._conn.execute("SELECT data FROM events ORDER BY seq")
            return [CanonicalEvent.from_dict(json.loads(row[0])) for row in cur.fetchall()]

    def __len__(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    # ------------------------------------------------------------------ retention
    def purge_groups(self, groups: Iterable[tuple[str, str, int]], *,
                     bucket_seconds: float | None) -> int:
        """Физически удалить события перечисленных окон. Возвращает число строк.

        `groups` — то, что накопитель уже удалил у себя: тройки
        (source, group_key, bucket_id). При выключенном бакетировании окно одно на
        группу, поэтому `bucket_id` игнорируется и удаляется вся группа."""
        total = 0
        with self._lock:
            for source, group_key, bucket_id in groups:
                if bucket_seconds is None:
                    cur = self._conn.execute(
                        "DELETE FROM events WHERE source = ? AND group_key = ?",
                        (source, group_key))
                else:
                    lo = float(bucket_id) * bucket_seconds
                    cur = self._conn.execute(
                        "DELETE FROM events WHERE source = ? AND group_key = ? "
                        "AND ts >= ? AND ts < ?",
                        (source, group_key, lo, lo + bucket_seconds))
                total += cur.rowcount
            self._conn.commit()
        return total

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Хранилище защищённого контента (сейф субтитров)
# ---------------------------------------------------------------------------
class SqliteContentStore:
    """Долговечное хранилище идентифицированного контента (для content-vault)."""

    def __init__(self, path: str | Path) -> None:
        self._conn = _connect(path)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS content "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT, meeting_id TEXT, "
            " occurred_at REAL, data TEXT NOT NULL)")
        self._conn.commit()
        self._lock = threading.Lock()

    def append(self, event: CanonicalEvent) -> None:
        ts = event.occurred_at.timestamp() if event.occurred_at is not None else 0.0
        data = json.dumps(event.to_dict(), default=str, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "INSERT INTO content (subject, meeting_id, occurred_at, data) VALUES (?,?,?,?)",
                (event.subject_ref, event.payload.get("meeting_id"), ts, data))
            self._conn.commit()

    def all(self) -> list[CanonicalEvent]:
        with self._lock:
            cur = self._conn.execute("SELECT data FROM content ORDER BY id")
            return [CanonicalEvent.from_dict(json.loads(row[0])) for row in cur.fetchall()]

    def remove_subject(self, subject: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM content WHERE subject = ?", (subject,))
            self._conn.commit()
            return cur.rowcount

    def purge_older(self, cutoff_ts: float) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM content WHERE occurred_at < ?", (cutoff_ts,))
            self._conn.commit()
            return cur.rowcount

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Хранилище согласий
# ---------------------------------------------------------------------------
class SqliteConsentStore:
    """Долговечные согласия (реализует контракт ConsentStore: get + grant + revoke)."""

    def __init__(self, path: str | Path) -> None:
        self._conn = _connect(path)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS consent "
            "(subject TEXT PRIMARY KEY, policy_version TEXT, scope TEXT, "
            " granted_at TEXT, revoked_at TEXT)")
        self._conn.commit()
        self._lock = threading.Lock()

    def get(self, subject: str) -> Consent | None:
        from datetime import datetime
        with self._lock:
            row = self._conn.execute(
                "SELECT policy_version, scope, granted_at, revoked_at FROM consent WHERE subject = ?",
                (subject,)).fetchone()
        if row is None:
            return None
        policy_version, scope_json, granted_at, revoked_at = row
        return Consent(
            subject=subject, policy_version=policy_version,
            scope=tuple(json.loads(scope_json)),
            granted_at=datetime.fromisoformat(granted_at),
            revoked_at=datetime.fromisoformat(revoked_at) if revoked_at else None)

    def grant(self, consent: Consent) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO consent (subject, policy_version, scope, granted_at, revoked_at) "
                "VALUES (?,?,?,?,?)",
                (consent.subject, consent.policy_version, json.dumps(list(consent.scope)),
                 consent.granted_at.isoformat(),
                 consent.revoked_at.isoformat() if consent.revoked_at else None))
            self._conn.commit()

    def revoke(self, subject: str, *, at=None) -> bool:
        from datetime import datetime, timezone
        with self._lock:
            row = self._conn.execute(
                "SELECT revoked_at FROM consent WHERE subject = ?", (subject,)).fetchone()
            if row is None:
                return False
            if row[0] is None:      # ещё не отозвано — проставляем момент (идемпотентно)
                moment = (at or datetime.now(timezone.utc)).isoformat()
                self._conn.execute(
                    "UPDATE consent SET revoked_at = ? WHERE subject = ?", (moment, subject))
                self._conn.commit()
            return True

    def subjects(self) -> Iterable[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT subject FROM consent").fetchall()]

    def close(self) -> None:
        self._conn.close()
