# -*- coding: utf-8 -*-
"""Шлюз к учётным системам МФО: инкрементальное чтение и запрет записи.

Транспортный слой платформы уже промышленный: ``integrations.transports``
держит SQL-подключения с ``ensure_read_only`` (запрет записи и многооператорных
запросов) и HTTP с защитой от SSRF. Здесь достраивается ровно то, чего не было:

* **водяной знак** — ночной полный дамп АБС нежизнеспособен на миллионах строк;
* **профили локальных систем** — карта полей выгрузки в канонические поля;
* **инвариант «только чтение»** — проверяется на КАЖДОМ запросе, а не один раз
  при настройке. Платформа не пишет в системы клиента ничего и никогда: система
  без права записи не может быть обвинена в самостоятельном действии.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .. import config

#: максимум строк за один заход. Предел есть всегда: без него шлюз на большой
#: базе выглядит как зависший продукт.
MAX_BATCH = 50_000

#: допустимые колонки водяного знака
WATERMARK_COLUMNS = ("updated_at", "modified_at", "id", "rowversion")

#: явный запрет любых операций записи — второй барьер поверх ensure_read_only
_WRITE = re.compile(
    r"\b(insert|update|delete|drop|truncate|alter|create|grant|revoke|merge|"
    r"exec|call)\b", re.IGNORECASE)

#: имя таблицы: только идентификатор, при необходимости со схемой
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")


class WriteAttemptBlocked(PermissionError):
    """Попытка записи во внешнюю систему. Не бывает законной."""


@dataclass
class Watermark:
    """Позиция инкрементального чтения одного биндинга."""

    binding_id: str
    column: str
    last_value: Any = None
    last_run: float = 0.0
    rows_total: int = 0

    def __post_init__(self) -> None:
        if self.column not in WATERMARK_COLUMNS:
            raise ValueError("недопустимая колонка водяного знака: %s" % self.column)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SystemProfile:
    """Карта полей учётной системы в канонические имена.

    Новая учётная система — новая запись справочника, а не новый код. Ровно тот
    же приём, что в ``integrations/directory.py``.
    """

    key: str
    label: str
    table: str
    field_map: Dict[str, str]
    watermark_column: str = "updated_at"

    def canonical(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Перевести строку выгрузки в канонические имена.

        Поля, которых нет в карте, отбрасываются: неизвестное поле учётной
        системы может оказаться персональными данными, и протаскивать его
        «на всякий случай» — прямой путь к утечке.
        """
        return {dst: row.get(src) for dst, src in self.field_map.items()
                if src in row}


#: стартовый справочник профилей. Расширяется записями, не кодом.
PROFILES: Dict[str, SystemProfile] = {
    "abs_generic": SystemProfile(
        key="abs_generic", label="АБС (типовая выгрузка)", table="loans",
        field_map={"loan_id": "contract_no", "client_key": "client_id",
                   "issued_at": "issue_date", "principal": "amount",
                   "term_months": "term", "rate_annual": "rate",
                   "product": "product_code", "branch": "branch_code",
                   "district": "region_code", "dsti": "dti"}),
    "crm_generic": SystemProfile(
        key="crm_generic", label="CRM (типовая выгрузка)", table="applications",
        field_map={"application_id": "app_id", "client_key": "client_id",
                   "created_at": "created", "channel": "source",
                   "decision": "status", "previous_lender": "prev_mfo"}),
    "payments_generic": SystemProfile(
        key="payments_generic", label="Журнал платежей", table="payments",
        field_map={"loan_id": "contract_no", "paid_at": "pay_datetime",
                   "amount": "pay_amount", "planned_amount": "plan_amount",
                   "channel": "pay_channel", "due_date": "due_date"}),
}


def assert_read_only(sql: str) -> str:
    """Второй барьер поверх ``integrations.transports.ensure_read_only``.

    Два независимых барьера на одном пути — не избыточность: первый живёт в
    общем транспорте и может быть обойдён новым коннектором, второй привязан
    к шлюзу мандата и обходится только правкой этого файла.
    """
    if ";" in sql.strip().rstrip(";"):
        raise WriteAttemptBlocked("многооператорный запрос запрещён")
    if _WRITE.search(sql):
        raise WriteAttemptBlocked("операция записи во внешнюю систему запрещена")
    if not re.match(r"^\s*(select|with)\b", sql, re.IGNORECASE):
        raise WriteAttemptBlocked("разрешены только SELECT/WITH")
    return sql


def incremental_query(profile: SystemProfile, wm: Watermark,
                      limit: int = MAX_BATCH) -> str:
    """Собрать инкрементальный SELECT по водяному знаку."""
    if not _IDENT.match(profile.table):
        raise WriteAttemptBlocked("недопустимое имя таблицы: %s" % profile.table)
    if wm.column not in WATERMARK_COLUMNS:
        raise WriteAttemptBlocked("недопустимая колонка водяного знака")
    limit = max(1, min(int(limit), MAX_BATCH))
    sql = ("SELECT * FROM %s WHERE %s > :wm ORDER BY %s LIMIT %d"
           % (profile.table, wm.column, wm.column, limit))
    return assert_read_only(sql)


@dataclass(frozen=True)
class PullResult:
    rows: List[Dict[str, Any]]
    watermark: Watermark
    truncated: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"n_rows": len(self.rows), "truncated": self.truncated,
                "watermark": self.watermark.to_dict(), "note": self.note}


def pull(profile: SystemProfile, wm: Watermark,
         transport: Callable[[str], Sequence[Dict[str, Any]]],
         *, limit: int = MAX_BATCH, now: Optional[float] = None) -> PullResult:
    """Инкрементально прочитать порцию и сдвинуть водяной знак.

    ``truncated=True`` означает, что данные кончились не сами — порция упёрлась
    в предел. Это обязано быть видно наверх: молчаливая обрезка выглядит как
    «прочитали всё» и превращает разбор в разбор огрызка.
    """
    now = time.time() if now is None else now
    sql = incremental_query(profile, wm, limit)
    raw = list(transport(sql) or [])
    rows = [profile.canonical(r) for r in raw]
    last = wm.last_value
    src_col = profile.field_map.get(wm.column, wm.column)
    for r in raw:
        v = r.get(wm.column, r.get(src_col))
        if v is not None and (last is None or v > last):
            last = v
    new_wm = Watermark(wm.binding_id, wm.column, last, now,
                       wm.rows_total + len(rows))
    truncated = len(raw) >= limit
    return PullResult(rows, new_wm, truncated,
                      "порция упёрлась в предел — читать дальше" if truncated
                      else "прочитано до конца доступного")


class WatermarkStore:
    """Персистентные позиции чтения."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.mandate_dir()

    def _path(self) -> Path:
        return self.root / "watermarks.json"

    def load(self, binding_id: str, column: str = "updated_at") -> Watermark:
        p = self._path()
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as f:
                    d = json.load(f).get(binding_id)
                if d:
                    return Watermark(binding_id, str(d.get("column", column)),
                                     d.get("last_value"),
                                     float(d.get("last_run", 0.0)),
                                     int(d.get("rows_total", 0)))
            except (OSError, json.JSONDecodeError):
                pass
        return Watermark(binding_id, column)

    def save(self, wm: Watermark) -> None:
        p = self._path()
        p.parent.mkdir(parents=True, exist_ok=True)
        data: Dict[str, Any] = {}
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                data = {}
        data[wm.binding_id] = wm.to_dict()
        with p.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())


__all__ = ["Watermark", "SystemProfile", "PROFILES", "assert_read_only",
           "incremental_query", "pull", "PullResult", "WatermarkStore",
           "WriteAttemptBlocked", "MAX_BATCH"]
