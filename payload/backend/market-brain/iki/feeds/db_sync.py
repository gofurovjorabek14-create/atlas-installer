# -*- coding: utf-8 -*-
"""Синхронизация АВТОРИЗОВАННЫХ баз данных предприятия в эфемерную память Атласа.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Часть данных лежит не в открытом вебе, а в базах, к
которым у владельца есть ПРАВО ДОСТУПА по служебным учёткам. Этот модуль подключается к
такой базе, читает её схему, берёт только новые записи (по верхней отметке времени),
превращает их в векторы и узлы графа и стирает выгрузку. Хранилище не пухнет: остаётся
сжатый след, не копия базы.

ЧЕМ ЭТО ОТЛИЧАЕТСЯ ОТ ТЗ, КОТОРОЕ Я ПИСАТЬ ОТКАЗАЛСЯ (11.11.2026). Там просили ломать
закрытые базы: подбирать и красть чужие учётки, перехватывать токены, искать дыры
доступа, лить инъекции, выкачивать чужое и заметать следы. Здесь — ровно наоборот:

* подключение ТОЛЬКО к адресам из списка авторизованных (``dsn``), заданному владельцем;
* пароль берётся ИЗ ОКРУЖЕНИЯ (переменная среды), не хранится в коде и не подбирается;
* имена таблиц и столбцов берутся из интроспекции схемы и проверяются по ней — запрос
  параметризован, инъекций модуль не строит;
* никакого обхода прав, перехвата сессий, многопоточного «сифонинга» в обход лимитов —
  обычная постраничная выборка с инкрементом.

Драйверы (``pg8000``, ``PyMySQL``, ``python-tds``) грузятся лениво; базовый бэкенд —
``sqlite3`` из стандартной библиотеки (на нём идут тесты и работает локальный файл-склад).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import processor as proc
from .memory import SemanticMemory

# Идентификатор — одно «слово» (буквы Юникода, цифры, подчёркивание): пропускает
# кириллические и узбекские имена таблиц/столбцов, но отсекает кавычки, пробелы, «;», «--».
_IDENT = re.compile(r"^\w+\Z", re.UNICODE)


class SyncError(RuntimeError):
    pass


# ── подключение ───────────────────────────────────────────────────────────────

@dataclass
class Backend:
    """Открытое подключение к авторизованной базе плюс её диалект."""
    conn: Any
    dialect: str                      # sqlite | postgres | mysql | mssql
    label: str

    def cursor(self):
        return self.conn.cursor()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:             # noqa: BLE001
            pass


def _quote(dialect: str, ident: str) -> str:
    if not _IDENT.match(ident):
        raise SyncError(f"недопустимый идентификатор: {ident!r}")
    if dialect == "mysql":
        return f"`{ident}`"
    if dialect == "mssql":
        return f"[{ident}]"
    return f'"{ident}"'


def _placeholder(dialect: str) -> str:
    return "?" if dialect in ("sqlite", "mssql") else "%s"


def connect(dsn: str, *, password_env: Optional[str] = None) -> Backend:
    """Подключиться по DSN. Пароль — из переменной окружения ``password_env`` (или из
    ``<SCHEME>_PASSWORD``), не из DSN и не из кода.

    Примеры: ``sqlite:///C:/path/base.db``; ``postgres://user@host:5432/db``;
    ``mysql://user@host/db``; ``mssql://user@host/db``."""
    u = urllib.parse.urlparse(dsn)
    scheme = u.scheme.lower()
    if scheme == "sqlite":
        path = dsn.split("://", 1)[1]
        return Backend(sqlite3.connect(path), "sqlite", path)
    pw = os.environ.get(password_env or f"{scheme.upper()}_PASSWORD", "")
    host, port, db = u.hostname or "127.0.0.1", u.port, (u.path or "/").lstrip("/")
    user = u.username or ""
    if scheme in ("postgres", "postgresql"):
        import pg8000.dbapi as drv                        # noqa: WPS433 — ленивый драйвер
        return Backend(drv.connect(user=user, password=pw, host=host, port=port or 5432, database=db),
                       "postgres", f"{host}/{db}")
    if scheme == "mysql":
        import pymysql                                    # noqa: WPS433
        return Backend(pymysql.connect(user=user, password=pw, host=host, port=port or 3306, database=db),
                       "mysql", f"{host}/{db}")
    if scheme in ("mssql", "sqlserver"):
        import pytds                                      # noqa: WPS433
        return Backend(pytds.connect(dsn=host, user=user, password=pw, database=db), "mssql", f"{host}/{db}")
    raise SyncError(f"неизвестный DSN-диалект: {scheme}")


# ── интроспекция схемы ─────────────────────────────────────────────────────────

@dataclass
class ColumnInfo:
    name: str
    type: str
    pk: bool = False
    nullable: bool = True


@dataclass
class TableInfo:
    name: str
    columns: List[ColumnInfo]
    row_count: Optional[int] = None

    @property
    def pk(self) -> List[str]:
        return [c.name for c in self.columns if c.pk]

    def text_columns(self) -> List[str]:
        return [c.name for c in self.columns if re.search(r"char|text|clob|string|json|xml|varchar|nvarchar",
                                                          c.type, re.I)]

    def time_columns(self) -> List[str]:
        return [c.name for c in self.columns
                if re.search(r"time|date|updated|modified|created|ts", c.name + " " + c.type, re.I)]


def introspect(be: Backend, *, with_counts: bool = False) -> List[TableInfo]:
    """Таблицы, столбцы, типы и первичные ключи авторизованной базы."""
    cur = be.cursor()
    tables: List[TableInfo] = []
    if be.dialect == "sqlite":
        names = [r[0] for r in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in names:
            cols = [ColumnInfo(r[1], r[2] or "", bool(r[5]), not r[3])
                    for r in cur.execute(f'PRAGMA table_info("{t}")')]
            tables.append(TableInfo(t, cols))
    else:
        schema = {"postgres": "public", "mysql": None, "mssql": "dbo"}.get(be.dialect)
        ph = _placeholder(be.dialect)
        where = "WHERE table_schema = " + ph if schema else "WHERE table_schema = DATABASE()"
        cur.execute(f"SELECT table_name FROM information_schema.tables {where} AND table_type='BASE TABLE' "
                    "ORDER BY table_name", (schema,) if schema else ())
        names = [r[0] for r in cur.fetchall()]
        for t in names:
            w = "WHERE table_name = " + ph + (" AND table_schema = " + ph if schema else "")
            cur.execute(f"SELECT column_name, data_type, is_nullable FROM information_schema.columns {w} "
                        "ORDER BY ordinal_position", (t, schema) if schema else (t,))
            rows = cur.fetchall()
            cur.execute("SELECT column_name FROM information_schema.key_column_usage "
                        f"WHERE table_name = {ph} AND constraint_name LIKE '%pkey%' OR constraint_name='PRIMARY'", (t,))
            pks = {r[0] for r in cur.fetchall()}
            cols = [ColumnInfo(r[0], r[1] or "", r[0] in pks, (r[2] or "YES").upper() == "YES") for r in rows]
            tables.append(TableInfo(t, cols))
    if with_counts:
        for t in tables:
            try:
                t.row_count = int(list(cur.execute(f"SELECT COUNT(*) FROM {_quote(be.dialect, t.name)}"))[0][0])
            except Exception:                             # noqa: BLE001
                t.row_count = None
    return tables


# ── инкрементная выборка ───────────────────────────────────────────────────────

def extract_since(be: Backend, table: TableInfo, watermark_col: str, since: Any, *,
                  limit: int = 5000) -> Tuple[List[Dict[str, Any]], Any]:
    """Записи таблицы с ``watermark_col > since`` (или все, если ``since is None``),
    упорядоченные по отметке, не больше ``limit``. Возвращает (строки, новая отметка).
    Имена проверены по схеме, значение параметризовано — запрос не собирается из строк."""
    names = {c.name for c in table.columns}
    if watermark_col not in names:
        raise SyncError(f"столбца {watermark_col!r} нет в таблице {table.name!r}")
    cols = [c.name for c in table.columns]
    qcols = ", ".join(_quote(be.dialect, c) for c in cols)
    qtab, qwm = _quote(be.dialect, table.name), _quote(be.dialect, watermark_col)
    ph = _placeholder(be.dialect)
    lim = f"LIMIT {int(limit)}" if be.dialect != "mssql" else ""
    top = f"TOP {int(limit)} " if be.dialect == "mssql" else ""
    cur = be.cursor()
    if since is None:
        cur.execute(f"SELECT {top}{qcols} FROM {qtab} ORDER BY {qwm} {lim}")
    else:
        cur.execute(f"SELECT {top}{qcols} FROM {qtab} WHERE {qwm} > {ph} ORDER BY {qwm} {lim}", (since,))
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    new_wm = rows[-1][watermark_col] if rows else since
    return rows, new_wm


# ── эфемерная синхронизация ─────────────────────────────────────────────────────

@dataclass
class TableSyncResult:
    table: str
    rows: int
    records: int
    new_watermark: Any
    staged_bytes: int
    purged_bytes: int


class EphemeralSync:
    """Выборка → временная площадка → векторы в память → площадка стёрта. Отметки хранятся
    (маленький JSON), сырьё — нет."""

    def __init__(self, memory: SemanticMemory, *, state_dir: Optional[os.PathLike] = None,
                 stage_dir: Optional[os.PathLike] = None):
        self.memory = memory
        self.state_path = Path(state_dir or tempfile.gettempdir()) / "atlas_db_sync_state.json"
        self.stage_dir = Path(stage_dir or tempfile.gettempdir()) / "atlas_db_stage"
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        self._state = self._load_state()

    def _load_state(self) -> Dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"watermarks": {}}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self._state, ensure_ascii=False, default=str), encoding="utf-8")

    def _row_text(self, table: TableInfo, row: Dict[str, Any]) -> str:
        cols = table.text_columns() or [c.name for c in table.columns]
        return " ".join(str(row[c]) for c in cols if row.get(c) not in (None, ""))

    def sync_table(self, be: Backend, table: TableInfo, *, watermark_col: Optional[str] = None,
                   batch: int = 5000, max_batches: int = 1000) -> TableSyncResult:
        """Синхронизировать одну таблицу целиком (пока приходят новые строки)."""
        wm_col = watermark_col or (table.time_columns()[0] if table.time_columns() else None)
        if wm_col is None:
            raise SyncError(f"у таблицы {table.name!r} нет столбца-отметки времени; укажите watermark_col")
        key = f"{be.label}:{table.name}"
        since = self._state["watermarks"].get(key)
        total_rows = total_recs = staged = purged = 0
        for _ in range(max_batches):
            rows, new_wm = extract_since(be, table, wm_col, since, limit=batch)
            if not rows:
                break
            stage = self.stage_dir / f"{table.name}.{os.getpid()}.{time.time_ns()}.jsonl"
            payload = "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows)
            stage.write_text(payload, encoding="utf-8")   # эфемерная площадка на диске
            staged += len(payload.encode("utf-8"))
            for r in rows:
                text = self._row_text(table, r)
                if not text:
                    continue
                ents = proc.tag_entities(text)
                total_recs += len(self.memory.remember(
                    text, source=f"db:{be.dialect}:{table.name}",
                    url=f"db://{be.label}/{table.name}#{'|'.join(str(r[k]) for k in table.pk) or new_wm}",
                    entities=ents.flat(), events=proc.tag_events(text), sentiment=proc.sentiment(text),
                    title=text[:120]))
            purged += self.memory.purge_files([stage])    # площадка стёрта сразу после векторизации
            total_rows += len(rows)
            since = new_wm
            self._state["watermarks"][key] = new_wm
            self._save_state()
            if len(rows) < batch:
                break
        return TableSyncResult(table.name, total_rows, total_recs, since, staged, purged)

    def sync_all(self, be: Backend, *, only: Optional[Sequence[str]] = None, **kw: Any) -> List[TableSyncResult]:
        """Синхронизировать все таблицы, у которых есть столбец-отметка (или список ``only``)."""
        out = []
        for t in introspect(be):
            if only and t.name not in only:
                continue
            if t.time_columns():
                out.append(self.sync_table(be, t, **kw))
        return out


__all__ = ["SyncError", "Backend", "connect", "ColumnInfo", "TableInfo", "introspect",
           "extract_since", "TableSyncResult", "EphemeralSync"]
