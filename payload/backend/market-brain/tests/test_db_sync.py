# -*- coding: utf-8 -*-
"""Синхронизация авторизованных БД (iki/feeds/db_sync.py) на бэкенде sqlite3 (стандартная
библиотека): интроспекция, инкремент по отметке, эфемерная площадка и стирание сырья."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from iki.feeds import db_sync as db
from iki.feeds.memory import SemanticMemory


def make_db(path, rows=6, start_ts=1_000_000):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE новости (id INTEGER PRIMARY KEY, заголовок TEXT, тело TEXT, "
                "страна TEXT, updated_at INTEGER)")
    con.execute("CREATE TABLE служебная (id INTEGER PRIMARY KEY, флаг INTEGER)")   # без отметки времени
    for i in range(rows):
        con.execute("INSERT INTO новости (заголовок, тело, страна, updated_at) VALUES (?,?,?,?)",
                    (f"Новость {i}", f"Узбекистан и Казахстан, запись {i} про экспорт газа", "UZB",
                     start_ts + i))
    con.commit()
    con.close()


def test_connect_and_introspect(tmp_path):
    p = tmp_path / "base.db"
    make_db(p)
    be = db.connect(f"sqlite:///{p}")
    assert be.dialect == "sqlite"
    tables = {t.name: t for t in db.introspect(be, with_counts=True)}
    assert set(tables) == {"новости", "служебная"}
    n = tables["новости"]
    assert n.pk == ["id"] and n.row_count == 6
    assert set(n.text_columns()) == {"заголовок", "тело", "страна"}
    assert n.time_columns() == ["updated_at"]
    assert tables["служебная"].time_columns() == []
    be.close()


def test_identifier_validation_blocks_injection(tmp_path):
    p = tmp_path / "b.db"
    make_db(p)
    be = db.connect(f"sqlite:///{p}")
    n = next(t for t in db.introspect(be) if t.name == "новости")
    with pytest.raises(db.SyncError):
        db.extract_since(be, n, "updated_at; DROP TABLE новости", None)
    bad = db.TableInfo('новости"; DROP TABLE новости; --', n.columns)
    with pytest.raises(db.SyncError):
        db.extract_since(be, bad, "updated_at", None)
    be.close()


def test_incremental_extract_advances_watermark(tmp_path):
    p = tmp_path / "c.db"
    make_db(p, rows=5, start_ts=100)
    be = db.connect(f"sqlite:///{p}")
    n = next(t for t in db.introspect(be) if t.name == "новости")
    rows, wm = db.extract_since(be, n, "updated_at", None, limit=3)
    assert len(rows) == 3 and wm == 102 and rows[0]["заголовок"] == "Новость 0"
    rows2, wm2 = db.extract_since(be, n, "updated_at", wm)
    assert [r["updated_at"] for r in rows2] == [103, 104] and wm2 == 104
    assert db.extract_since(be, n, "updated_at", wm2)[0] == []     # новых нет
    be.close()


def test_ephemeral_sync_vectorizes_and_wipes_staging(tmp_path):
    p = tmp_path / "d.db"
    make_db(p, rows=6, start_ts=500)
    mem = SemanticMemory(dim=256)
    sync = db.EphemeralSync(mem, state_dir=tmp_path / "state", stage_dir=tmp_path / "stage")
    be = db.connect(f"sqlite:///{p}")
    table = next(t for t in db.introspect(be) if t.name == "новости")
    res = sync.sync_table(be, table, batch=4)
    assert res.rows == 6 and res.records == 6 and res.new_watermark == 505
    assert res.staged_bytes > 0 and res.purged_bytes > 0
    assert not list((tmp_path / "stage").glob("*.jsonl")), "эфемерная площадка стёрта, сырья не осталось"
    assert mem.footprint()["records"] == 6 and mem.footprint()["raw_retained"] is False
    assert "UZB" in mem.nodes, "сущности из строк попали в граф"
    assert (tmp_path / "state" / "atlas_db_sync_state.json").exists()
    # второй прогон: новые строки — только новые
    con = sqlite3.connect(p)
    con.execute("INSERT INTO новости (заголовок, тело, страна, updated_at) VALUES (?,?,?,?)",
                ("Свежая", "Россия и Газпром, новая запись", "RUS", 999))
    con.commit()
    con.close()
    res2 = sync.sync_table(be, table, batch=50)
    assert res2.rows == 1 and res2.new_watermark == 999 and mem.footprint()["records"] == 7
    assert "RUS" in mem.nodes
    be.close()


def test_sync_all_skips_tables_without_timestamp(tmp_path):
    p = tmp_path / "e.db"
    make_db(p, rows=3, start_ts=1)
    mem = SemanticMemory(dim=128)
    sync = db.EphemeralSync(mem, state_dir=tmp_path / "st", stage_dir=tmp_path / "sg")
    be = db.connect(f"sqlite:///{p}")
    results = sync.sync_all(be)
    assert [r.table for r in results] == ["новости"], "таблица без отметки времени пропущена"
    assert sum(r.records for r in results) == 3
    be.close()


def test_quote_dialects():
    assert db._quote("postgres", "t") == '"t"' and db._quote("mysql", "t") == "`t`"
    assert db._quote("mssql", "t") == "[t]"
    for d in ("sqlite", "postgres", "mysql", "mssql"):
        with pytest.raises(db.SyncError):
            db._quote(d, "bad; name")
