# -*- coding: utf-8 -*-
"""Самостоятельный приём: сырой поток любого вида → таблицы со смыслом → связи → траектории.

ЗАЧЕМ (ТЗ владельца 11.11.2026). `iki/приём_любого.py` читает деловые выгрузки (DBF, XLSX,
1С, HTML-«эксель») и отдаёт строки автосопоставителю, который ищет договор, остаток и
просрочку. Телеметрию, журналы станков, треки и реестры с координатами платформа не
понимала: им нужен человек, который объяснит, что в каком столбце. Этот модуль обходится
без объяснений: смысл столбца выводится из ФОРМЫ ЗНАЧЕНИЙ, имя столбца — только подсказка.

ЧТО ДЕЛАЕТ, ПО ШАГАМ.

1. **Формат — по байтам** (:func:`sniff`): SQLite, GPX, KML, GeoJSON, JSON, NDJSON, NMEA 0183,
   G-код и журналы станков, журналы «ключ=значение», текст с разделителями, двоичные
   записи постоянной длины. Остальное (DBF, XLSX, ODS, HTML…) уходит в `приём_любого`.
2. **Тип столбца — по значениям** (:func:`infer_column`): целое, дробное, время (в том
   числе число секунд Unix), логическое, категория, идентификатор, текст.
3. **Роль столбца** (:func:`assign_roles`): время, широта, долгота, объект, состояние,
   откуда, куда, стоимость, пропускная способность, объём, ключ, показатель. Координаты
   без имён принимаются только после ФИЗИЧЕСКОЙ проверки: если прочитать пару как
   широту и долготу, скорость между соседними точками должна быть земной.
4. **Чистка без удаления** (:func:`clean`): выбросы, дубли, пропуски помечаются масками —
   строки остаются на месте (правило платформы: ничего не удалять молча).
5. **Траектории** (:func:`reconstruct_tracks`): сортировка, отсев «телепортов», сглаживание
   фильтром Калмана со сглаживателем Рауха — Тунга — Штрибеля, стоянки, рейсы, разрывы.
6. **Рабочие циклы** (:func:`reconstruct_workflow`): длительности состояний, переходы,
   узкое место — для журналов событий и G-кода.
7. **Онтология** (:func:`build_ontology`): типы объектов из реестров, ссылки между
   таблицами по вложенности значений, общие словари, пространственные связи
   «объект останавливался у места».

ГРАНИЦЫ, НАЗВАННЫЕ ПРЯМО.

* Безымянный числовой поток неоднозначен по природе. Каждая роль несёт ``confidence`` и
  ``evidence``; где решает соглашение (например, порядок «широта, долгота» в Узбекистане,
  где обе величины лежат в диапазоне широт), так и написано.
* Раскладка двоичной записи — ГИПОТЕЗА по статистике байтов (длина записи по энтропии
  столбцов, поля — жадным подбором). Заголовки в двоичных файлах не поддержаны.
* Связи между таблицами — по точному совпадению нормализованных значений. Нечёткая
  сшивка людей и компаний — дело `iki/сущности` (там она измерена), здесь не дублируется.
* В хранилище онтологии Атласа модуль сам НЕ пишет: запись там идёт только действием по
  наряду. Результат отдаётся словарём (:meth:`IngestResult.to_dict`).

Только стандартная библиотека и numpy.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

MISSING = {"", "na", "n/a", "nan", "null", "none", "-", "—", "нет", "нет данных"}
MAX_ROWS = 200_000
MAX_BYTES = 200 * 1024 * 1024
EARTH_R = 6_371_000.0

HINTS = {
    "time": r"time|date|дата|врем|timestamp|\bts\b|vaqt|sana",
    "lat": r"lat|широт|kenglik",
    "lon": r"lon|lng|долгот|uzunlik",
    "alt": r"alt|elev|высот|\bele\b",
    "src": r"^(from|src|source|origin|откуда|отправ)|^из$",
    "dst": r"^(to|dst|dest|target|куда|получ|назнач)|^в$",
    "cost": r"cost|price|тариф|стоим|цена|длин|\bкм\b|km|dist|length|расст|duration",
    "capacity": r"cap|мощн|пропуск|вместим|лимит",
    "amount": r"amount|qty|quantity|объ[её]м|колич|тонн|demand|спрос|груз|заказ",
    "state": r"state|status|mode|\bop\b|сост|режим|операц|этап|шаг",
    "entity": r"\bid\b|_id$|^id_|device|vehicle|unit|борт|станок|machine|imei|serial|track|машин|номер",
}


# ═══════════════════════════════════════════════════════════════════════════
# Структуры
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class RawTable:
    """Таблица как прочитана: строки значений, до вывода типов."""
    name: str
    header: List[str]
    rows: List[List[Any]]
    fmt: str
    source: str
    notes: List[str] = field(default_factory=list)
    roles: Dict[str, str] = field(default_factory=dict)      # смысл, известный из формата
    header_guessed: bool = False                             # True — имена столбцов условные (c0, f4@4…)


@dataclass
class Column:
    name: str
    kind: str = "empty"            # int | float | bool | datetime | category | id | text | empty
    role: Optional[str] = None
    values: Any = None             # float64 (числа; время — секунды Unix) или массив объектов
    missing: float = 0.0
    unique: int = 0
    key_like: bool = False
    confidence: float = 1.0
    evidence: str = ""
    anomalies: Optional[np.ndarray] = None

    @property
    def numeric(self) -> bool:
        return self.kind in ("int", "float", "datetime")


@dataclass
class Table:
    name: str
    source: str
    fmt: str
    columns: Dict[str, Column]
    n_rows: int
    kind: str = "table"            # track | network | flows | events | timeseries | registry | table
    notes: List[str] = field(default_factory=list)
    unnamed: bool = False          # имена столбцов условные — смысл только по значениям

    def col(self, role: str) -> Optional[Column]:
        return next((c for c in self.columns.values() if c.role == role), None)

    def by_role(self, role: str) -> List[Column]:
        return [c for c in self.columns.values() if c.role == role]

    def describe(self) -> Dict[str, Any]:
        return {"name": self.name, "source": self.source, "format": self.fmt, "kind": self.kind,
                "rows": self.n_rows, "notes": self.notes,
                "columns": [{"name": c.name, "kind": c.kind, "role": c.role, "missing": round(c.missing, 4),
                             "unique": c.unique, "confidence": round(c.confidence, 2), "evidence": c.evidence,
                             "anomalies": int(c.anomalies.sum()) if c.anomalies is not None else 0}
                            for c in self.columns.values()]}


@dataclass
class Track:
    entity: str
    t: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    speed: np.ndarray              # м/с, сглаженная
    raw_points: int
    outliers: int
    stops: List[Dict[str, Any]]
    trips: List[Dict[str, Any]]
    gaps: List[Tuple[float, float]]
    length_m: float
    noise_m: float


# ═══════════════════════════════════════════════════════════════════════════
# Разбор значений
# ═══════════════════════════════════════════════════════════════════════════

_FLOAT = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_DT_FORMATS = ["%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M",
               "%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y%m%d%H%M%S",
               "%Y%m%dT%H%M%S", "%d.%m.%y", "%H:%M:%S"]
_UTC = dt.timezone.utc


def _num(s: str) -> Optional[float]:
    """Число из строки: десятичная запятая, пробелы-разделители, «1,234.56»."""
    t = s.replace("\u00a0", "").replace(" ", "")
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".")
    return float(t) if _FLOAT.match(t) else None


def _parse_dt(s: str) -> Optional[float]:
    """Момент времени → секунды Unix (время без пояса считается всемирным)."""
    s = s.strip()
    if len(s) < 6 or not s[0].isdigit():
        return None
    try:
        d = dt.datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        d = None
        for i, f in enumerate(_DT_FORMATS):
            try:
                d = dt.datetime.strptime(s, f)
            except ValueError:
                continue
            if i:                                   # сработавший формат — вперёд: столбец однороден
                _DT_FORMATS.insert(0, _DT_FORMATS.pop(i))
            break
        if d is None:
            return None
    if d.year < 1971 and d.year != 1900:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_UTC)
    return d.timestamp() if d.year != 1900 else float(d.hour * 3600 + d.minute * 60 + d.second)


def _norm_key(v: Any) -> str:
    s = str(v).strip().lower()
    return str(int(float(s))) if re.fullmatch(r"\d+(\.0+)?", s) else s


def _monotone(v: np.ndarray) -> float:
    d = np.diff(v[np.isfinite(v)])
    return float((d >= 0).mean()) if len(d) else 0.0


def infer_column(name: str, raw: Sequence[Any]) -> Column:
    """Тип столбца по значениям. Порядок проверок: число → время → логическое → строки."""
    sv: List[Optional[str]] = []
    for v in raw:
        if v is None:
            sv.append(None)
            continue
        s = v.strip() if isinstance(v, str) else (repr(float(v)) if isinstance(v, float) else str(v))
        sv.append(None if s.lower() in MISSING else s)
    n = len(sv)
    present = [s for s in sv if s is not None]
    c = Column(name=name, missing=1.0 - len(present) / n if n else 1.0)
    if not present:
        c.values = np.full(n, np.nan)
        return c
    c.unique = len(set(present))
    nums = [None if s is None else _num(s) for s in sv]
    got = sum(x is not None for x in nums)
    if got >= 0.95 * len(present):
        arr = np.array([np.nan if x is None else x for x in nums], float)
        fin = arr[np.isfinite(arr)]
        whole = bool(np.all(fin == np.round(fin))) and not any(ch in s for s in present[:200] for ch in ".,eE")
        c.kind, c.values = ("int" if whole else "float"), arr
        for lo, hi, div, what in ((9.4e8, 2.3e9, 1.0, "секунды"), (9.4e11, 2.3e12, 1000.0, "миллисекунды")):
            if len(fin) >= 5 and np.mean((fin >= lo) & (fin <= hi)) >= 0.95 and _monotone(arr) >= 0.8:
                c.kind, c.values = "datetime", arr / div
                c.evidence = f"число в диапазоне времени Unix ({what}) и почти не убывает"
                c.confidence = 0.8
        c.key_like = c.kind == "int" and c.missing == 0 and c.unique >= max(5, 0.98 * n)
        return c
    sample = present[:: max(1, len(present) // 40)][:40]
    if sum(_parse_dt(s) is not None for s in sample) >= 0.9 * len(sample):
        c.kind = "datetime"
        c.values = np.array([np.nan if s is None else (_parse_dt(s) or np.nan) for s in sv], float)
        return c
    low = {s.lower() for s in present}
    if low <= {"true", "false", "yes", "no", "да", "нет", "y", "n", "t", "f"} and len(low) <= 2:
        c.kind = "bool"
        c.values = np.array([np.nan if s is None else float(s.lower() in ("true", "yes", "да", "y", "t"))
                             for s in sv], float)
        return c
    c.values = np.array(sv, dtype=object)
    ratio = c.unique / len(present)
    spaces = sum(" " in s for s in present) / len(present)
    avg = sum(map(len, present)) / len(present)
    if spaces > 0.5 and ratio > 0.5 and avg > 15:
        c.kind = "text"
    elif ratio >= 0.9 and len(present) >= 5:
        c.kind, c.key_like = "id", c.missing == 0 and ratio >= 0.98
    else:
        c.kind = "category"
    return c


# ═══════════════════════════════════════════════════════════════════════════
# Формат по байтам и читатели
# ═══════════════════════════════════════════════════════════════════════════

_NMEA = re.compile(r"^\$[A-Z]{2}(RMC|GGA|GLL|VTG|GSA|GSV),")
_TS_PREFIX = r"(?:(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?)\s+)?"
_GCODE = re.compile(r"^" + _TS_PREFIX + r"(?:N\d+\s+)?([GMT]\d+(?:\.\d+)?)(?=\s|$|[A-Z;(])")
_KV = re.compile(r'([A-Za-zА-Яа-я_][\w.\-]*)=("[^"]*"|\S+)')


def _decode(b: bytes) -> str:
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        return b.decode("cp1251", errors="replace")


def sniff(path: Path) -> Tuple[str, Optional[str]]:
    """(формат, текст файла или None для двоичных). Расширение не читается вовсе."""
    with open(path, "rb") as f:
        data = f.read(MAX_BYTES)
    if data.startswith(b"SQLite format 3\x00"):
        return "sqlite", None
    head = data[:65536]
    if not head:
        return "empty", ""
    ctrl = sum(1 for x in head if x < 9 or 13 < x < 32) / len(head)
    if b"\x00" in head or ctrl > 0.05:
        return "binary", None
    text = _decode(data)
    s = text.lstrip()
    if s.startswith("<"):
        low = s[:4000].lower()
        return ("gpx" if "<gpx" in low else "kml" if "<kml" in low else "foreign"), text
    if s[:1] in "{[":
        try:
            obj = json.loads(text)
            geo = isinstance(obj, dict) and obj.get("type") in ("FeatureCollection", "Feature")
            return ("geojson" if geo else "json"), text
        except ValueError:
            pass
    lines = [l for l in s.splitlines()[:300] if l.strip()]
    if not lines:
        return "empty", text
    share = lambda pred: sum(1 for l in lines if pred(l)) / len(lines)
    if s[:1] == "{" and share(lambda l: l.lstrip().startswith("{")) > 0.9:
        return "ndjson", text
    if share(lambda l: bool(_NMEA.match(l))) >= 0.6:
        return "nmea", text
    code = [l for l in lines if l.strip()[:1] not in ";(%"]
    if code and sum(1 for l in code if _GCODE.match(l.strip())) / len(code) >= 0.5:
        return "gcode", text
    if share(lambda l: len(_KV.findall(l)) >= 2) >= 0.7:
        return "logfmt", text
    return "delimited", text


def _has_header(rows: List[List[str]]) -> bool:
    if len(rows) < 3:
        return False
    first, rest = rows[0], rows[1:60]

    def cls(v: str) -> str:
        v = v.strip()
        return "e" if not v else "n" if _num(v) is not None else "d" if _parse_dt(v) is not None else "s"

    typed = differs = 0
    for j in range(len(first)):
        cl = [cls(r[j]) for r in rest]
        if max(set(cl), key=cl.count) in "nd":
            typed += 1
            differs += cls(first[j]) == "s"
    if typed:
        return differs >= 0.5 * typed
    return all(first[j].strip() and not any(ch.isdigit() for ch in first[j])
               and first[j] not in {r[j] for r in rest} for j in range(len(first)))


def read_delimited(text: str, name: str, source: str) -> List[RawTable]:
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return []
    sample, best = lines[:100], None
    for d in (",", ";", "\t", "|"):
        cnt = [l.count(d) for l in sample]
        mode = max(set(cnt), key=cnt.count)
        share = cnt.count(mode) / len(cnt)
        if mode > 0 and share >= 0.8 and (best is None or (mode, share) > best[1:]):
            best = (d, mode, share)
    if best:
        rows = list(csv.reader(lines[:MAX_ROWS + 1], delimiter=best[0]))
    else:
        toks = [len(l.split()) for l in sample]
        mode = max(set(toks), key=toks.count)
        rows = ([l.split() for l in lines[:MAX_ROWS + 1]] if mode >= 2 and toks.count(mode) >= 0.8 * len(toks)
                else [[l] for l in lines[:MAX_ROWS + 1]])
    lens = [len(r) for r in rows]
    width = max(set(lens), key=lens.count)
    notes = []
    bad = sum(1 for k in lens if k != width)
    if bad:
        notes.append(f"строк с другим числом полей: {bad} (дополнены или обрезаны)")
    rows = [(r + [""] * width)[:width] for r in rows]
    hdr = _has_header(rows)
    header = [h.strip() or f"c{j}" for j, h in enumerate(rows[0])] if hdr else [f"c{j}" for j in range(width)]
    if not hdr:
        notes.append("заголовка нет: имена столбцов условные, смысл выведен по значениям")
    return [RawTable(name, header, rows[1:] if hdr else rows, "delimited", source, notes, header_guessed=not hdr)]


def _flatten(d: Any, prefix: str = "") -> Dict[str, Any]:
    if not isinstance(d, dict):
        return {prefix or "value": d}
    out: Dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        else:
            out[key] = json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
    return out


def _from_dicts(dicts: Iterable[Dict[str, Any]], name: str, fmt: str, source: str, **kw: Any) -> RawTable:
    header: List[str] = []
    seen = set()
    items = []
    for d in dicts:
        items.append(d)
        for k in d:
            if k not in seen:
                seen.add(k)
                header.append(k)
        if len(items) >= MAX_ROWS:
            break
    return RawTable(name, header, [[d.get(h) for h in header] for d in items], fmt, source, **kw)


def read_json(text: str, name: str, source: str, lines: bool = False) -> List[RawTable]:
    if lines:
        objs = [json.loads(l) for l in text.splitlines() if l.strip()]
    else:
        obj = json.loads(text)
        if isinstance(obj, dict):
            lists = [v for v in obj.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
            obj = lists[0] if len(lists) == 1 else [obj]
        objs = obj if isinstance(obj, list) else [obj]
    return [_from_dicts((_flatten(o) for o in objs), name, "ndjson" if lines else "json", source)]


def read_geojson(text: str, name: str, source: str) -> List[RawTable]:
    obj = json.loads(text)
    feats = obj.get("features", [obj]) if obj.get("type") == "FeatureCollection" else [obj]
    pts, lines_ = [], []
    for i, f in enumerate(feats):
        g, props = f.get("geometry") or {}, _flatten(f.get("properties") or {})
        if g.get("type") == "Point":
            pts.append({**props, "lon": g["coordinates"][0], "lat": g["coordinates"][1]})
        elif g.get("type") in ("LineString", "MultiPoint"):
            fid = props.get("id") or props.get("name") or f.get("id") or f"feature{i}"
            for k, xy in enumerate(g["coordinates"]):
                lines_.append({"feature": fid, "seq": k, "lon": xy[0], "lat": xy[1]})
    out = []
    roles = {"lat": "lat", "lon": "lon"}
    if pts:
        out.append(_from_dicts(pts, name, "geojson", source, roles=dict(roles)))
    if lines_:
        out.append(_from_dicts(lines_, name + ":lines", "geojson", source, roles={**roles, "feature": "entity"}))
    return out


def _xml_root(text: str):
    if "<!DOCTYPE" in text[:4000].upper() or "<!ENTITY" in text.upper():
        raise ValueError("XML с объявлением DOCTYPE/ENTITY не читается (защита от подстановок)")
    import xml.etree.ElementTree as ET
    return ET.fromstring(text.encode("utf-8"))


def _tag(e: Any) -> str:
    return e.tag.rsplit("}", 1)[-1].lower()


def read_gpx(text: str, name: str, source: str) -> List[RawTable]:
    root = _xml_root(text)
    pts, wpts = [], []
    for k, trk in enumerate(e for e in root.iter() if _tag(e) == "trk"):
        nm = next((c.text for c in trk if _tag(c) == "name" and c.text), f"track{k}")
        for p in (e for e in trk.iter() if _tag(e) == "trkpt"):
            ch = {_tag(c): c.text for c in p}
            pts.append({"track": nm, "time": ch.get("time"), "lat": p.get("lat"), "lon": p.get("lon"),
                        "ele": ch.get("ele")})
    for p in (e for e in root.iter() if _tag(e) == "wpt"):
        ch = {_tag(c): c.text for c in p}
        wpts.append({"name": ch.get("name"), "lat": p.get("lat"), "lon": p.get("lon")})
    out = []
    if pts:
        out.append(_from_dicts(pts, name, "gpx", source,
                               roles={"track": "entity", "time": "time", "lat": "lat", "lon": "lon", "ele": "alt"}))
    if wpts:
        out.append(_from_dicts(wpts, name + ":waypoints", "gpx", source,
                               roles={"name": "key", "lat": "lat", "lon": "lon"}))
    return out


def read_kml(text: str, name: str, source: str) -> List[RawTable]:
    root = _xml_root(text)
    rows = []
    for k, pm in enumerate(e for e in root.iter() if _tag(e) == "placemark"):
        nm = next((c.text for c in pm if _tag(c) == "name" and c.text), f"placemark{k}")
        for co in (e for e in pm.iter() if _tag(e) == "coordinates" and e.text):
            for i, tok in enumerate(co.text.split()):
                xyz = tok.split(",")
                if len(xyz) >= 2:
                    rows.append({"placemark": nm, "seq": i, "lon": xyz[0], "lat": xyz[1],
                                 "alt": xyz[2] if len(xyz) > 2 else None})
    return [_from_dicts(rows, name, "kml", source,
                        roles={"placemark": "entity", "lat": "lat", "lon": "lon", "alt": "alt"})] if rows else []


def _nmea_deg(v: str, hemi: str) -> Optional[float]:
    if not v or "." not in v:
        return None
    k = v.index(".") - 2
    deg = float(v[:k] or 0) + float(v[k:]) / 60.0
    return -deg if hemi in ("S", "W") else deg


def read_nmea(text: str, name: str, source: str) -> List[RawTable]:
    """NMEA 0183: фразы RMC (время, дата, координаты, скорость) и GGA (высота). Контрольная
    сумма проверяется; фразы с неверной суммой считаются и пропускаются."""
    fixes: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    bad, date = 0, None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("$"):
            continue
        body, _, cs = line[1:].partition("*")
        if cs:
            x = 0
            for ch in body:
                x ^= ord(ch)
            if f"{x:02X}" != cs[:2].upper():
                bad += 1
                continue
        p = body.split(",")
        typ = p[0][2:]
        try:
            if typ == "RMC" and len(p) >= 10 and p[2] == "A":
                date = p[9] or date
                rec = {"hms": p[1], "lat": _nmea_deg(p[3], p[4]), "lon": _nmea_deg(p[5], p[6]),
                       "speed_mps": float(p[7]) * 0.514444 if p[7] else None, "date": date}
            elif typ == "GGA" and len(p) >= 10 and p[6] not in ("", "0"):
                rec = {"hms": p[1], "lat": _nmea_deg(p[2], p[3]), "lon": _nmea_deg(p[4], p[5]),
                       "alt": float(p[9]) if p[9] else None, "date": date}
            else:
                continue
        except ValueError:
            bad += 1
            continue
        key = f"{rec.get('date')}|{rec['hms']}"
        if key not in fixes:
            fixes[key] = {}
            order.append(key)
        fixes[key].update({k: v for k, v in rec.items() if v is not None})
    rows = []
    for key in order:
        r = fixes[key]
        hms, d = r.get("hms", ""), r.get("date")
        if len(hms) < 6:
            continue
        sec = int(hms[:2]) * 3600 + int(hms[2:4]) * 60 + float(hms[4:])
        if d and len(d) == 6:
            base = dt.datetime(2000 + int(d[4:]), int(d[2:4]), int(d[:2]), tzinfo=_UTC).timestamp()
            sec += base
        rows.append({"time": sec, "lat": r.get("lat"), "lon": r.get("lon"), "speed_mps": r.get("speed_mps"),
                     "alt": r.get("alt")})
    notes = [f"фраз с неверной контрольной суммой: {bad}"] if bad else []
    t = _from_dicts(rows, name, "nmea", source, notes=notes,
                    roles={"time": "time", "lat": "lat", "lon": "lon", "alt": "alt"})
    return [t] if rows else []


_WORD = re.compile(r"([A-Z])([+-]?\d*\.?\d+)")


def read_gcode(text: str, name: str, source: str) -> List[RawTable]:
    """G-код / журнал станка: модальное состояние X, Y, Z, F, S по строкам. Если меток
    времени нет, время шага ОЦЕНИВАЕТСЯ: путь / подача (G1–G3), путь / ускоренный ход (G0),
    пауза P (G4). Оценка помечена в примечании таблицы."""
    st = {"X": 0.0, "Y": 0.0, "Z": 0.0, "F": 0.0, "S": 0.0}
    rows, t_est, has_ts = [], 0.0, False
    rapid = 5000.0                                         # мм/мин — допущение для G0
    for ln, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s[0] in ";(%":
            continue
        m = _GCODE.match(s)
        if not m:
            continue
        ts, op = m.group(1), m.group(2)
        has_ts = has_ts or bool(ts)
        code = re.sub(r"\(.*?\)|;.*$", "", s[m.start(2):]).upper()
        prev = dict(st)
        words = {a: float(b) for a, b in _WORD.findall(code[len(op):])}
        for k in st:
            if k in words:
                st[k] = words[k]
        dist = math.dist((prev["X"], prev["Y"], prev["Z"]), (st["X"], st["Y"], st["Z"]))
        g = op.upper()
        if g in ("G0", "G00"):
            dur = dist / rapid * 60
        elif g in ("G1", "G01", "G2", "G02", "G3", "G03"):
            dur = dist / st["F"] * 60 if st["F"] > 0 else 0.0
        elif g in ("G4", "G04"):
            dur = words.get("P", 0.0) / (1000.0 if words.get("P", 0) > 50 else 1.0)
        else:
            dur = 0.0
        rows.append({"line": ln, "ts": ts, "op": g, "X": st["X"], "Y": st["Y"], "Z": st["Z"],
                     "F": st["F"], "S": st["S"], "path_mm": round(dist, 4), "t_est_s": round(t_est, 4)})
        t_est += dur
    if not rows:
        return []
    notes, roles = [], {"op": "state"}
    if has_ts:
        roles["ts"] = "time"
    else:
        roles["t_est_s"] = "time"
        notes.append("меток времени нет: время оценено по пути и подаче (ускоренный ход принят 5000 мм/мин)")
    return [_from_dicts(rows, name, "gcode", source, notes=notes, roles=roles)]


def read_logfmt(text: str, name: str, source: str) -> List[RawTable]:
    rows = []
    for line in text.splitlines():
        kv = _KV.findall(line)
        if len(kv) < 2:
            continue
        d: Dict[str, Any] = {}
        m = re.match(r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*)", line.strip())
        if m:
            d["ts"] = m.group(1)
        d.update({k: v.strip('"') for k, v in kv})
        rows.append(d)
    return [_from_dicts(rows, name, "logfmt", source)] if rows else []


def read_sqlite(path: Path, name: str) -> List[RawTable]:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    out = []
    try:
        for (tbl,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            cur = con.execute(f'SELECT * FROM "{tbl}" LIMIT {MAX_ROWS}')
            out.append(RawTable(f"{name}:{tbl}", [d[0] for d in cur.description],
                                [list(r) for r in cur.fetchall()], "sqlite", str(path)))
    finally:
        con.close()
    return out


def _byte_entropy(col: np.ndarray) -> float:
    cnt = np.bincount(col, minlength=256)
    p = cnt[cnt > 0] / len(col)
    return float(-(p * np.log2(p)).sum())


def record_length(data: bytes, lo: int = 4, hi: int = 128) -> Optional[int]:
    """Длина записи двоичного файла: при верной длине байты в одной позиции похожи
    (старшие байты счётчиков почти постоянны), и средняя энтропия позиций падает."""
    a = np.frombuffer(data, np.uint8)
    cand = [L for L in range(lo, min(hi, len(a) // 16) + 1) if len(a) % L == 0]
    if not cand:
        return None
    # Все длины сравниваются на ОДНОМ числе записей: оценка энтропии по малой выборке
    # занижена, и без этого кратные длины (28, 56 вместо 14) выигрывали бы у настоящей.
    R = len(a) // max(cand)
    scores = {}
    for L in cand:
        M = a[:R * L].reshape(R, L)
        scores[L] = float(np.mean([_byte_entropy(M[:, j]) for j in range(L)]))
    best = min(scores.values())
    if best > _byte_entropy(a[:R]) - 0.5:
        return None
    return min(L for L, s in scores.items() if s <= best + 0.15)


def read_binary(path: Path, name: str) -> List[RawTable]:
    data = path.read_bytes()[:MAX_BYTES]
    L = record_length(data)
    if L is None:
        raise ValueError("двоичный файл: постоянная длина записи не найдена")
    M = np.frombuffer(data, np.uint8).reshape(-1, L)
    ent = [_byte_entropy(M[:, j]) for j in range(L)]
    cols: List[Tuple[str, np.ndarray]] = []
    off = 0
    while off < L:
        left = L - off
        view = lambda w, t: np.ascontiguousarray(M[:, off:off + w]).view(t).ravel()
        if left >= 4:
            f = view(4, "<f4")
            a = np.abs(f[f != 0])
            ok = bool(np.all(np.isfinite(f))) and len(a) >= 0.5 * len(f)
            if ok and 1e-3 <= float(np.median(a)) <= 1e7 and float(np.log10(a).std()) < 2.5:
                cols.append((f"f4@{off}", f.astype(float)))
                off += 4
                continue
            if not (ent[off + 1] < 1.5 and ent[off + 2] > ent[off + 1] + 1.5):
                cols.append((f"i4@{off}", view(4, "<i4").astype(float)))
                off += 4
                continue
        if left >= 2:
            cols.append((f"i2@{off}", view(2, "<i2").astype(float)))
            off += 2
        else:
            cols.append((f"u1@{off}", M[:, off].astype(float)))
            off += 1
    n = min(len(M), MAX_ROWS)
    rows = [[int(c[1][i]) if c[0][0] in "iu" else float(c[1][i]) for c in cols] for i in range(n)]
    return [RawTable(name, [c[0] for c in cols], rows, "binary", str(path), header_guessed=True,
                     notes=[f"двоичные записи по {L} байт; раскладка полей — гипотеза по статистике байтов"])]


def read_file(path: Path) -> List[RawTable]:
    """Прочитать файл любым подходящим читателем. Неизвестное отдаётся `iki.приём_любого`."""
    path = Path(path)
    fmt, text = sniff(path)
    name, src = path.stem, str(path)
    if fmt == "empty":
        return []
    if fmt == "sqlite":
        return read_sqlite(path, name)
    if fmt == "binary":
        try:
            return read_binary(path, name)
        except ValueError:
            fmt = "foreign"
    readers = {"gpx": read_gpx, "kml": read_kml, "geojson": read_geojson, "nmea": read_nmea,
               "gcode": read_gcode, "logfmt": read_logfmt, "delimited": read_delimited}
    if fmt in readers:
        return readers[fmt](text, name, src)
    if fmt in ("json", "ndjson"):
        return read_json(text, name, src, lines=fmt == "ndjson")
    try:                                              # DBF, XLSX, ODS, HTML-таблицы, XML выгрузки…
        from .. import приём_любого
    except Exception as e:                            # noqa: BLE001
        raise ValueError(f"формат не опознан, а общий приём недоступен: {e}") from e
    return [_from_dicts(приём_любого.строки(str(path), max_rows=MAX_ROWS), name, "приём_любого", src)]


# ═══════════════════════════════════════════════════════════════════════════
# Роли столбцов
# ═══════════════════════════════════════════════════════════════════════════

def _xy(lat: np.ndarray, lon: np.ndarray, lat0: float, lon0: float) -> Tuple[np.ndarray, np.ndarray]:
    """Местные метры (равнопромежуточная проекция вокруг опорной точки)."""
    return (np.radians(lon - lon0) * EARTH_R * math.cos(math.radians(lat0)),
            np.radians(lat - lat0) * EARTH_R)


def _implied_speed(t: np.ndarray, lat: np.ndarray, lon: np.ndarray, group: Optional[np.ndarray]) -> float:
    """Медианная скорость (м/с), если прочитать пару столбцов как широту и долготу."""
    ok = np.isfinite(t) & np.isfinite(lat) & np.isfinite(lon)
    if ok.sum() < 5:
        return math.inf
    t, lat, lon = t[ok], lat[ok], lon[ok]
    x, y = _xy(lat, lon, float(np.median(lat)), float(np.median(lon)))
    keys = np.zeros(len(t), int) if group is None else np.unique(group[ok].astype(str), return_inverse=True)[1]
    o = np.lexsort((t, keys))
    same = keys[o][1:] == keys[o][:-1]
    d_t = np.diff(t[o])
    use = same & (d_t > 0)
    if use.sum() < 3:
        return math.inf
    return float(np.median(np.hypot(np.diff(x[o]), np.diff(y[o]))[use] / d_t[use]))


def _coord_like(v: np.ndarray) -> bool:
    f = v[np.isfinite(v)]
    return len(f) >= 3 and float(np.abs(f).max()) <= 180 and float(np.mean(np.abs(f * 100 - np.round(f * 100)) > 1e-6)) > 0.5


def _change_rate(group: np.ndarray, state: np.ndarray, t: np.ndarray) -> float:
    g = np.unique(group.astype(str), return_inverse=True)[1]
    o = np.lexsort((t, g))
    same = g[o][1:] == g[o][:-1]
    s = state.astype(str)[o]
    return float((s[1:] != s[:-1])[same].mean()) if same.any() else 0.0


def assign_roles(t: Table, preset: Optional[Dict[str, str]] = None) -> None:
    """Роли столбцов. Порядок: известное из формата → время → объект и координаты (с
    проверкой скоростью) → откуда/куда → числовые роли → ключ → состояние → показатели."""
    cols = list(t.columns.values())
    n = t.n_rows
    for name, role in (preset or {}).items():
        if name in t.columns and t.columns[name].kind != "empty":
            c = t.columns[name]
            c.role, c.evidence, c.confidence = role, "смысл задан форматом файла", 1.0
    hint = lambda c, role: bool(re.search(HINTS[role], c.name.lower()))
    free = lambda c: c.role is None and c.kind != "empty"
    has = lambda role: t.col(role) is not None

    if not has("time"):
        cand = [c for c in cols if free(c) and c.kind == "datetime"]
        if cand:
            max(cand, key=lambda c: (hint(c, "time"), _monotone(c.values))).role = "time"
    tc = t.col("time")

    groupers = [c for c in cols if free(c) and c.kind in ("category", "id", "int")
                and (hint(c, "entity") or 1 < c.unique <= max(2, n // 5))]
    if not has("lat"):
        geo = [c for c in cols if free(c) and c.kind == "float" and _coord_like(c.values)]
        la = next((c for c in geo if hint(c, "lat")), None)
        lo = next((c for c in geo if hint(c, "lon") and c is not la), None)
        conf, ev = 1.0, "по имени столбца и диапазону значений"
        if not (la and lo):
            la = lo = None
            # Пара без имён читается как координаты только в безымянной таблице: там, где
            # столбцы названы словами, координаты называют узнаваемо, а пара дробных
            # показателей датчика иначе слишком легко сошла бы за точку на карте.
            for a, b in (zip(geo, geo[1:]) if t.unnamed else ()):
                ra, rb = float(np.nanmax(np.abs(a.values))), float(np.nanmax(np.abs(b.values)))
                if ra <= 90 and rb <= 90:
                    pair, conf, ev = (a, b), 0.6, "обе величины в диапазоне широт; порядок «широта, долгота» принят по соглашению"
                elif ra <= 90:
                    pair, conf, ev = (a, b), 0.85, "диапазоны значений: первая — широта, вторая — долгота"
                elif rb <= 90:
                    pair, conf, ev = (b, a), 0.85, "диапазоны значений: вторая — широта, первая — долгота"
                else:
                    continue
                if tc is not None:
                    v = min(_implied_speed(tc.values, pair[0].values, pair[1].values, g)
                            for g in [None] + [c.values for c in groupers])
                    if not v <= 120.0:
                        continue                         # как координаты пара дала бы неземную скорость
                    ev += f"; медианная скорость при таком чтении {v:.1f} м/с"
                elif not any(c.key_like for c in cols):
                    continue                             # ни времени, ни ключа — проверить нечем
                else:
                    conf = min(conf, 0.5)
                la, lo = pair
                break
        if la and lo:
            for c, role in ((la, "lat"), (lo, "lon")):
                c.role, c.confidence, c.evidence = role, conf, ev
            alt = next((c for c in cols if free(c) and c.numeric and hint(c, "alt")), None)
            if alt:
                alt.role = "alt"
    la, lo = t.col("lat"), t.col("lon")

    if la and lo and tc is not None and not has("entity"):
        cand = [c for c in groupers if free(c)]
        if cand:
            best = min(cand, key=lambda c: (not hint(c, "entity"),
                                            _implied_speed(tc.values, la.values, lo.values, c.values)))
            best.role, best.evidence = "entity", "при группировке по столбцу движение точек связное"

    if not (la and lo) and not has("src"):
        cats = [c for c in cols if free(c) and c.kind in ("category", "id", "int")]
        s = next((c for c in cats if hint(c, "src")), None)
        d = next((c for c in cats if hint(c, "dst") and c is not s), None)
        ev = "по именам столбцов"
        if not (s and d):
            s = d = None
            strs = [c for c in cats if c.kind in ("category", "id") and c.unique < n]
            for a, b in zip(strs, strs[1:]):
                va, vb = set(map(_norm_key, a.values[a.values != None])), set(map(_norm_key, b.values[b.values != None]))  # noqa: E711
                if len(va & vb) >= 0.3 * len(va | vb) and len(va) >= 2:
                    s, d, ev = a, b, "два столбца с общим набором значений: первый — откуда, второй — куда"
                    break
        if s and d:
            s.role, d.role = "src", "dst"
            s.evidence = d.evidence = ev

    for c in cols:
        if free(c) and c.kind in ("int", "float"):
            for role in ("cost", "capacity", "amount"):
                if hint(c, role) and not has(role):
                    c.role, c.evidence = role, "по имени столбца"
                    break
    if has("src") and not has("amount"):
        rest = [c for c in cols if free(c) and c.kind in ("int", "float")]
        for c, role in zip(rest, [r for r in ("cost", "capacity") if not has(r)]):
            c.role, c.confidence, c.evidence = role, 0.5, "числовой столбец при рёбрах сети; роль принята по порядку"

    if tc is None and not has("key") and not has("src"):
        keys = [c for c in cols if free(c) and c.key_like]
        if keys:
            k = max(keys, key=lambda c: (hint(c, "entity"), c.kind == "id"))
            k.role, k.evidence = "key", "значения не повторяются: ключ объекта"
            names = [c for c in cols if free(c) and c.kind in ("id", "text", "category")]
            if names:
                max(names, key=lambda c: c.unique).role = "name"

    if tc is not None and not (la and lo):
        cats = [c for c in cols if free(c) and c.kind in ("category", "id", "int") and c.unique <= max(2, n // 2)]
        st = t.col("state") or next((c for c in cats if hint(c, "state")), None)
        en = t.col("entity") or next((c for c in cats if hint(c, "entity") and c is not st), None)
        pool = [c for c in cats if c is not st and c is not en and c.kind == "category"]
        if st is None and en is None and len(pool) >= 2:
            a, b = pool[0], pool[1]
            en, st = (a, b) if _change_rate(a.values, b.values, tc.values) >= _change_rate(b.values, a.values, tc.values) else (b, a)
        elif st is None and pool and (en is not None or pool[0].unique <= 30):
            st = min(pool, key=lambda c: c.unique)
        elif en is None and st is not None and pool:
            en = pool[0]
        if st is not None and st.role is None:
            st.role = "state"
        if en is not None and en.role is None:
            en.role = "entity"

    for c in cols:
        if free(c) and c.kind in ("int", "float") and not c.key_like:
            c.role = "measure"
    roles = {c.role for c in cols}
    t.kind = ("track" if {"time", "lat", "lon"} <= roles
              else ("flows" if "amount" in roles and not roles & {"cost", "capacity"} else "network")
              if {"src", "dst"} <= roles
              else "events" if {"time", "state"} <= roles
              else "timeseries" if {"time", "measure"} <= roles
              else "registry" if "key" in roles else "table")


def build_table(raw: RawTable) -> Table:
    width = len(raw.header)
    names: List[str] = []
    for j, h in enumerate(raw.header):
        h = str(h).strip() or f"c{j}"
        names.append(h if h not in names else f"{h}_{j}")
    cols = {nm: infer_column(nm, [r[j] if j < len(r) else None for r in raw.rows]) for j, nm in enumerate(names)}
    t = Table(raw.name, raw.source, raw.fmt, cols, len(raw.rows), notes=list(raw.notes),
              unnamed=raw.header_guessed)
    if len(raw.rows) >= MAX_ROWS:
        t.notes.append(f"прочитаны первые {MAX_ROWS} строк")
    assign_roles(t, {names[raw.header.index(k)]: v for k, v in raw.roles.items() if k in raw.header} if width else None)
    return t


# ═══════════════════════════════════════════════════════════════════════════
# Чистка без удаления
# ═══════════════════════════════════════════════════════════════════════════

def clean(t: Table, z_limit: float = 6.0) -> Dict[str, Any]:
    """Пометить выбросы (робастный z по медиане и MAD), невозможные координаты, дубли строк.
    Ничего не удаляется: маски лежат в ``Column.anomalies``, отчёт — в ответе."""
    rep: Dict[str, Any] = {"rows": t.n_rows, "anomalies": {}, "missing": {}}
    tc = t.col("time")
    order = np.argsort(tc.values, kind="stable") if tc is not None and t.n_rows >= 30 else None
    for c in t.columns.values():
        if c.missing:
            rep["missing"][c.name] = round(c.missing, 4)
        if c.role in ("lat", "lon"):
            c.anomalies = np.abs(c.values) > (90 if c.role == "lat" else 180)
        elif c.role in ("measure", "cost", "capacity", "amount", "alt") and c.kind in ("int", "float"):
            v = c.values
            if order is not None:
                # Ряд во времени: выброс — отрыв от СОСЕДЕЙ (скользящая медиана, фильтр
                # Хампеля), а не от общего уровня; иначе затухающее колебание или тренд
                # целиком уходили бы в «выбросы».
                vo = v[order]
                win = np.lib.stride_tricks.sliding_window_view(np.pad(vo, 5, mode="edge"), 11)
                r = np.empty(len(v))
                r[order] = vo - np.nanmedian(win, axis=1)
                # На гладком участке точка сама и есть медиана окна — отклонения нулевые,
                # и их разброс ничего не говорит о шуме. Поэтому масштаб не меньше разброса
                # шагов ряда (он включает и шум, и обычную скорость изменения).
                dv = np.diff(vo[np.isfinite(vo)])
                floor = 1.4826 * float(np.median(np.abs(dv - np.median(dv)))) / math.sqrt(2) if len(dv) else 0.0
            else:
                r, floor = v - np.nanmedian(v), 0.0
            mad = max(1.4826 * float(np.nanmedian(np.abs(r - np.nanmedian(r)))), floor)
            c.anomalies = (np.abs(r) / mad > z_limit) if mad > 0 else np.zeros(len(v), bool)
        if c.anomalies is not None and c.anomalies.any():
            rep["anomalies"][c.name] = int(c.anomalies.sum())
    keys = Counter(zip(*[map(str, c.values) for c in t.columns.values()])) if t.columns else Counter()
    rep["duplicates"] = int(sum(k - 1 for k in keys.values() if k > 1))
    return rep


# ═══════════════════════════════════════════════════════════════════════════
# Траектории
# ═══════════════════════════════════════════════════════════════════════════

def _rts(t: np.ndarray, z: np.ndarray, r: float, q: float) -> np.ndarray:
    """Одна ось: фильтр Калмана модели «положение + скорость» и сглаживатель РТШ.
    Возвращает [n, 2] — сглаженные положение и скорость."""
    n = len(z)
    x, P = np.zeros((n, 2)), np.zeros((n, 2, 2))
    xp, Pp = np.zeros((n, 2)), np.zeros((n, 2, 2))
    x[0], P[0] = (z[0], 0.0), np.diag([r, 400.0])
    Fs = np.zeros((n, 2, 2))
    for k in range(1, n):
        h = t[k] - t[k - 1]
        F = np.array([[1.0, h], [0.0, 1.0]])
        Fs[k] = F
        xp[k] = F @ x[k - 1]
        Pp[k] = F @ P[k - 1] @ F.T + q * np.array([[h ** 3 / 3, h ** 2 / 2], [h ** 2 / 2, h]])
        K = Pp[k][:, 0] / (Pp[k][0, 0] + r)
        x[k] = xp[k] + K * (z[k] - xp[k][0])
        P[k] = Pp[k] - np.outer(K, Pp[k][0])
    for k in range(n - 2, -1, -1):
        C = P[k] @ Fs[k + 1].T @ np.linalg.inv(Pp[k + 1])
        x[k] = x[k] + C @ (x[k + 1] - xp[k + 1])
    return x


def reconstruct_tracks(t: Table, *, v_max: float = 100.0, stay_radius_m: float = 60.0,
                       stop_min_s: float = 120.0, accel_psd: float = 1.0) -> List[Track]:
    """Траектории объектов из таблицы с ролями время / широта / долгота (/ объект).

    Выброс-«телепорт»: точка далеко и от предыдущей, и от следующей, а они между собой
    близко; либо скорость выше ``v_max``. Стоянка — точки в круге ``stay_radius_m`` не меньше
    ``stop_min_s``. Шум измерений оценивается по вторым разностям самого трека."""
    tc, la, lo, en = t.col("time"), t.col("lat"), t.col("lon"), t.col("entity")
    if not (tc and la and lo):
        return []
    ok = np.isfinite(tc.values) & np.isfinite(la.values) & np.isfinite(lo.values)
    ents = en.values.astype(str) if en is not None else np.full(t.n_rows, "объект")
    out: List[Track] = []
    for e in sorted(set(ents[ok])):
        idx = np.flatnonzero(ok & (ents == e))
        idx = idx[np.argsort(tc.values[idx], kind="stable")]
        tt, lat, lon = tc.values[idx], la.values[idx], lo.values[idx]
        keep = np.concatenate([[True], np.diff(tt) > 0])
        tt, lat, lon = tt[keep], lat[keep], lon[keep]
        raw_n = len(tt)
        if raw_n < 3:
            continue
        lat0, lon0 = float(np.median(lat)), float(np.median(lon))
        x, y = _xy(lat, lon, lat0, lon0)
        bad = np.zeros(raw_n, bool)
        for _ in range(3):                               # несколько проходов: выбросы могут стоять рядом
            g = np.flatnonzero(~bad)
            if len(g) < 3:
                break
            d = np.hypot(np.diff(x[g]), np.diff(y[g]))
            v = d / np.diff(tt[g])
            skip = np.hypot(x[g][2:] - x[g][:-2], y[g][2:] - y[g][:-2])
            thr = max(30.0, 6.0 * float(np.median(d)))
            spike = (d[:-1] > thr) & (d[1:] > thr) & (skip < 0.3 * np.minimum(d[:-1], d[1:]))
            fast = (v[:-1] > v_max) & (v[1:] > v_max)
            new = g[1:-1][spike | fast]
            if not len(new):
                break
            bad[new] = True
        g = ~bad
        tt, lat, lon, x, y = tt[g], lat[g], lon[g], x[g], y[g]
        if len(tt) < 3:
            continue
        dd = np.concatenate([np.diff(x, 2), np.diff(y, 2)]) if len(tt) > 3 else np.zeros(1)
        noise = float(np.clip(1.4826 * np.median(np.abs(dd - np.median(dd))) / math.sqrt(6), 1.0, 50.0))
        sx, sy = _rts(tt, x, noise ** 2, accel_psd), _rts(tt, y, noise ** 2, accel_psd)
        xs, ys = sx[:, 0], sy[:, 0]
        speed = np.hypot(sx[:, 1], sy[:, 1])
        back = lambda px, py: (lat0 + math.degrees(py / EARTH_R),
                               lon0 + math.degrees(px / (EARTH_R * math.cos(math.radians(lat0)))))
        stops, i, n = [], 0, len(tt)
        while i < n - 1:
            j = i + 1
            while j < n and math.hypot(xs[j] - xs[i], ys[j] - ys[i]) <= stay_radius_m:
                j += 1
            if tt[j - 1] - tt[i] >= stop_min_s:
                la_s, lo_s = back(float(xs[i:j].mean()), float(ys[i:j].mean()))
                stops.append({"t0": float(tt[i]), "t1": float(tt[j - 1]), "duration_s": float(tt[j - 1] - tt[i]),
                              "lat": la_s, "lon": lo_s, "i0": i, "i1": j - 1})
                i = j
            else:
                i += 1
        seg = np.hypot(np.diff(xs), np.diff(ys))
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        trips = [{"from_stop": k, "to_stop": k + 1, "t0": a["t1"], "t1": b["t0"],
                  "duration_s": b["t0"] - a["t1"], "distance_m": float(cum[b["i0"]] - cum[a["i1"]])}
                 for k, (a, b) in enumerate(zip(stops, stops[1:]))]
        steps = np.diff(tt)
        gap_thr = max(60.0, 5.0 * float(np.median(steps)))
        gaps = [(float(tt[k]), float(tt[k + 1])) for k in np.flatnonzero(steps > gap_thr)]
        lat_s, lon_s = lat0 + np.degrees(ys / EARTH_R), lon0 + np.degrees(xs / (EARTH_R * math.cos(math.radians(lat0))))
        out.append(Track(e, tt, lat_s, lon_s, speed, raw_n, int(bad.sum()), stops, trips, gaps,
                         float(seg.sum()), noise))
    return out


def stop_hotspots(tracks: Sequence[Track], cell_m: float = 100.0) -> List[Dict[str, Any]]:
    """Места, где объекты стоят: сетка ``cell_m``, по ячейке — заходы, объекты, суммарная
    стоянка. «Узкое место» — много заходов и стоянка вдвое дольше обычной."""
    allst = [(tr.entity, s) for tr in tracks for s in tr.stops]
    if not allst:
        return []
    lat0 = float(np.median([s["lat"] for _, s in allst]))
    lon0 = float(np.median([s["lon"] for _, s in allst]))
    cells: Dict[Tuple[int, int], List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for e, s in allst:
        x, y = _xy(np.array([s["lat"]]), np.array([s["lon"]]), lat0, lon0)
        cells[(int(round(x[0] / cell_m)), int(round(y[0] / cell_m)))].append((e, s))
    med_all = float(np.median([s["duration_s"] for _, s in allst]))
    out = []
    for items in cells.values():
        durs = [s["duration_s"] for _, s in items]
        out.append({"lat": float(np.mean([s["lat"] for _, s in items])),
                    "lon": float(np.mean([s["lon"] for _, s in items])), "visits": len(items),
                    "entities": len({e for e, _ in items}), "dwell_total_s": float(sum(durs)),
                    "dwell_median_s": float(np.median(durs)),
                    "bottleneck": bool(len(items) >= 3 and np.median(durs) >= 2 * med_all)})
    return sorted(out, key=lambda d: -d["dwell_total_s"])


# ═══════════════════════════════════════════════════════════════════════════
# Рабочие циклы
# ═══════════════════════════════════════════════════════════════════════════

def reconstruct_workflow(t: Table) -> Optional[Dict[str, Any]]:
    """Журнал событий → длительности состояний, переходы, узкое место.
    Время состояния — до следующего события того же объекта (как в `iki/процессы`)."""
    tc, sc, en = t.col("time"), t.col("state"), t.col("entity")
    if not (tc and sc):
        return None
    ents = en.values.astype(str) if en is not None else np.full(t.n_rows, "объект")
    st = sc.values.astype(str)
    dur: Dict[str, List[float]] = defaultdict(list)
    by_ent: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    trans: Counter = Counter()
    for e in sorted(set(ents)):
        idx = np.flatnonzero((ents == e) & np.isfinite(tc.values))
        idx = idx[np.argsort(tc.values[idx], kind="stable")]
        tt, ss = tc.values[idx], [str(s) for s in st[idx]]
        for k in range(len(idx) - 1):
            d = float(tt[k + 1] - tt[k])
            dur[ss[k]].append(d)
            by_ent[ss[k]][str(e)].append(d)
            if ss[k] != ss[k + 1]:
                trans[(ss[k], ss[k + 1])] += 1
    total = sum(sum(v) for v in dur.values())
    if total <= 0:
        return None
    states = sorted(({"state": s, "count": len(v), "total_s": round(sum(v), 3), "share": round(sum(v) / total, 4),
                      "median_s": round(float(np.median(v)), 3), "p90_s": round(float(np.quantile(v, 0.9)), 3)}
                     for s, v in dur.items()), key=lambda d: -d["total_s"])
    wide = [s for s in states if s["count"] >= 5 and s["median_s"] > 0]
    unstable = max(wide, key=lambda s: s["p90_s"] / s["median_s"]) if wide else None
    slow = []                                              # объект, у которого шаг втрое дольше, чем у остальных
    for s, per in by_ent.items():
        for e, v in per.items():
            others = [x for e2, v2 in per.items() if e2 != e for x in v2]
            if len(v) >= 3 and len(others) >= 3 and np.median(v) >= 3 * np.median(others) > 0:
                slow.append({"state": s, "entity": e, "median_s": round(float(np.median(v)), 1),
                             "others_median_s": round(float(np.median(others)), 1),
                             "lost_s": round(float(sum(v) - len(v) * np.median(others)), 1)})
    return {"table": t.name, "entities": len(set(ents)), "total_s": round(total, 3), "states": states,
            "transitions": [{"from": a, "to": b, "count": c} for (a, b), c in trans.most_common(20)],
            "dominant": states[0]["state"] if states[0]["share"] >= 0.3 else None,
            "unstable": unstable["state"] if unstable and unstable["p90_s"] >= 3 * unstable["median_s"] else None,
            "slow_entities": sorted(slow, key=lambda d: -d["lost_s"])}


# ═══════════════════════════════════════════════════════════════════════════
# Онтология: типы объектов и связи между источниками
# ═══════════════════════════════════════════════════════════════════════════

def _values(c: Column) -> set:
    v = c.values
    if c.kind in ("int", "float"):
        return {_norm_key(x) for x in v[np.isfinite(v)]}
    return {_norm_key(x) for x in v if x is not None}


def build_ontology(tables: Sequence[Table], tracks: Sequence[Track] = (), *, radius_m: float = 150.0,
                   coverage: float = 0.9) -> Dict[str, Any]:
    """Типы объектов и связи. Ссылка A.c → B.ключ принимается, когда не меньше ``coverage``
    разных значений столбца c найдены среди ключей B (зависимость включения)."""
    types, relations, nodes, edges = [], [], [], []
    keysets: Dict[str, Tuple[Table, Column, set]] = {}
    for t in tables:
        k = t.col("key")
        if k is not None:
            ks = _values(k)
            keysets[t.name] = (t, k, ks)
            geo = t.col("lat") is not None and t.col("lon") is not None
            types.append({"type": t.name, "key": k.name, "objects": len(ks), "geo": geo,
                          "attributes": [c.name for c in t.columns.values() if c is not k]})
            nm = t.col("name")
            for i in range(min(t.n_rows, 2000)):
                node = {"id": f"{t.name}:{_norm_key(k.values[i])}", "type": t.name}
                if nm is not None and nm.values[i] is not None:
                    node["label"] = str(nm.values[i])
                if geo:
                    node["lat"], node["lon"] = float(t.col("lat").values[i]), float(t.col("lon").values[i])
                nodes.append(node)
    linkable = (None, "entity", "src", "dst", "state", "name")
    for t in tables:
        for c in t.columns.values():
            if c.kind not in ("int", "id", "category") or c.role not in linkable or c.unique < 2:
                continue
            vals = _values(c)
            for name, (bt, bk, ks) in keysets.items():
                if bt is t:
                    continue
                hit = len(vals & ks)
                if hit >= 2 and hit >= coverage * len(vals):
                    relations.append({"kind": "ссылка", "from": f"{t.name}.{c.name}", "to": f"{name}.{bk.name}",
                                      "coverage": round(hit / len(vals), 4), "values": len(vals),
                                      "confidence": round(hit / len(vals) * (0.7 if c.kind == "int" else 1.0), 3),
                                      "evidence": f"{hit} из {len(vals)} разных значений есть среди ключей «{name}»"})
    cats = [(t, c, _values(c)) for t in tables for c in t.columns.values()
            if c.kind == "category" and c.role in (None, "state", "entity") and c.unique >= 3]
    for i, (ta, ca, va) in enumerate(cats):
        for tb, cb, vb in cats[i + 1:]:
            if ta is not tb and len(va & vb) >= 3 and len(va & vb) >= 0.5 * len(va | vb):
                relations.append({"kind": "общий словарь", "from": f"{ta.name}.{ca.name}", "to": f"{tb.name}.{cb.name}",
                                  "coverage": round(len(va & vb) / len(va | vb), 4), "confidence": 0.6,
                                  "evidence": f"общих значений {len(va & vb)}"})
    geo_reg = [(t, k) for t, k, _ in keysets.values() if t.col("lat") is not None and t.col("lon") is not None]
    for tr in tracks:
        nodes.append({"id": f"объект:{tr.entity}", "type": "движущийся объект"})
    for t, k in geo_reg:
        la, lo = t.col("lat").values, t.col("lon").values
        visits: Counter = Counter()
        dwell: Dict[Tuple[str, str], float] = defaultdict(float)
        for tr in tracks:
            for s in tr.stops:
                x, y = _xy(la, lo, s["lat"], s["lon"])
                d = np.hypot(x, y)
                j = int(np.nanargmin(d))
                if d[j] <= radius_m:
                    key = (tr.entity, _norm_key(k.values[j]))
                    visits[key] += 1
                    dwell[key] += s["duration_s"]
                    s["place"] = f"{t.name}:{key[1]}"
        for (e, obj), cnt in visits.items():
            edges.append({"from": f"объект:{e}", "to": f"{t.name}:{obj}", "kind": "останавливался у",
                          "visits": cnt, "dwell_s": round(dwell[(e, obj)], 1)})
        if visits:
            relations.append({"kind": "рядом", "from": "движущийся объект", "to": f"{t.name}.{k.name}",
                              "confidence": 0.8, "values": len(visits),
                              "evidence": f"стоянки в пределах {radius_m:g} м от объектов «{t.name}»: {sum(visits.values())}"})
    return {"types": types, "relations": relations, "nodes": nodes, "edges": edges}


# ═══════════════════════════════════════════════════════════════════════════
# Всё вместе
# ═══════════════════════════════════════════════════════════════════════════

def _js(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _js(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_js(v) for v in o]
    if isinstance(o, np.ndarray):
        return _js(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if not math.isfinite(float(o)) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, complex):
        return {"re": o.real, "im": o.imag}
    return o


@dataclass
class IngestResult:
    files: List[Dict[str, Any]]
    tables: List[Table]
    quality: Dict[str, Dict[str, Any]]
    tracks: List[Track]
    hotspots: List[Dict[str, Any]]
    workflows: List[Dict[str, Any]]
    ontology: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return _js({"files": self.files, "tables": [t.describe() for t in self.tables], "quality": self.quality,
                    "tracks": [{"entity": tr.entity, "points": len(tr.t), "raw_points": tr.raw_points,
                                "outliers": tr.outliers, "length_m": round(tr.length_m, 1),
                                "noise_m": round(tr.noise_m, 2), "gaps": tr.gaps,
                                "stops": [{k: v for k, v in s.items() if k not in ("i0", "i1")} for s in tr.stops],
                                "trips": tr.trips} for tr in self.tracks],
                    "hotspots": self.hotspots, "workflows": self.workflows, "ontology": self.ontology})

    def network_view(self) -> Dict[str, Any]:
        """Рёбра сети, заявки на перевозку и координаты узлов — для оптимизатора."""
        arcs, demands, coords = [], [], {}
        canon: Dict[str, str] = {}

        def node(v: Any) -> str:                          # «d1» и «D1 » — один узел; показываем как в данных
            k = _norm_key(v)
            return canon.setdefault(k, k if isinstance(v, (int, float, np.number)) else str(v).strip())

        for t in self.tables:
            if t.kind in ("network", "flows"):
                s, d = t.col("src").values, t.col("dst").values
                num = lambda role: (t.col(role).values if t.col(role) is not None else None)
                cost, cap, amt = num("cost"), num("capacity"), num("amount")
                for i in range(t.n_rows):
                    if s[i] is None or d[i] is None or (isinstance(s[i], float) and math.isnan(s[i])):
                        continue
                    a, b = node(s[i]), node(d[i])
                    if t.kind == "flows":
                        demands.append((a, b, float(amt[i])))
                    else:
                        arcs.append((a, b, float(cost[i]) if cost is not None and np.isfinite(cost[i]) else 1.0,
                                     float(cap[i]) if cap is not None and np.isfinite(cap[i]) else math.inf))
            k = t.col("key")
            if k is not None and t.col("lat") is not None and t.col("lon") is not None:
                for i in range(t.n_rows):
                    coords[node(k.values[i])] = (float(t.col("lat").values[i]), float(t.col("lon").values[i]))
        return {"arcs": arcs, "demands": demands, "coords": coords}

    def summary(self) -> str:
        L = [f"Файлов: {len(self.files)}, таблиц: {len(self.tables)}, треков: {len(self.tracks)}, "
             f"связей: {len(self.ontology['relations'])}."]
        for f in self.files:
            if f.get("error"):
                L.append(f"- {Path(f['file']).name}: НЕ ПРОЧИТАН — {f['error']}")
        for t in self.tables:
            roles = ", ".join(f"{c.name} → {c.role}" + (f" ({c.confidence:.1f})" if c.confidence < 1 else "")
                              for c in t.columns.values() if c.role)
            L.append(f"- {t.name} [{t.fmt}, {t.kind}, строк {t.n_rows}]: {roles or 'роли не определены'}")
        for tr in self.tracks:
            L.append(f"- трек «{tr.entity}»: точек {len(tr.t)}, выбросов {tr.outliers}, путь {tr.length_m / 1000:.2f} км, "
                     f"стоянок {len(tr.stops)}, шум {tr.noise_m:.1f} м")
        for r in self.ontology["relations"]:
            L.append(f"- связь «{r['kind']}»: {r['from']} → {r['to']} ({r['evidence']})")
        for w in self.workflows:
            L.append(f"- цикл «{w['table']}»: дольше всего — {w['states'][0]['state']} ({w['states'][0]['share']:.0%} времени)")
        return "\n".join(L)


def ingest(paths: Any, *, max_files: int = 500) -> IngestResult:
    """Принять файл, список файлов или папку целиком — без подсказок человека."""
    if isinstance(paths, (str, Path)):
        p = Path(paths)
        files = sorted(f for f in p.rglob("*") if f.is_file() and not f.name.startswith(".")) if p.is_dir() else [p]
    else:
        files = [Path(x) for x in paths]
    log, tables, quality = [], [], {}
    for f in files[:max_files]:
        try:
            raws = read_file(f)
            fmt = raws[0].fmt if raws else sniff(f)[0]
            log.append({"file": str(f), "format": fmt, "tables": len(raws)})
            for raw in raws:
                if raw.rows and raw.header:
                    t = build_table(raw)
                    quality[t.name] = clean(t)
                    tables.append(t)
        except Exception as e:                            # noqa: BLE001 — один файл не роняет приём
            log.append({"file": str(f), "error": f"{type(e).__name__}: {e}"})
    tracks = [tr for t in tables if t.kind == "track" for tr in reconstruct_tracks(t)]
    workflows = [w for w in (reconstruct_workflow(t) for t in tables if t.kind == "events") if w]
    onto = build_ontology(tables, tracks)
    return IngestResult(log, tables, quality, tracks, stop_hotspots(tracks), workflows, onto)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="auto_ingest", description="Самостоятельный приём разнородных данных")
    ap.add_argument("path")
    ap.add_argument("--json", help="куда записать полный результат")
    a = ap.parse_args(argv)
    res = ingest(a.path)
    print(res.summary())
    if a.json:
        Path(a.json).write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
