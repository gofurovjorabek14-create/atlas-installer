# -*- coding: utf-8 -*-
"""Экспорт клиента: забрать всё своё и уйти.

Это инвариант, а не любезность. Lock-in платформы держится на калибровке,
накопленной истории прогноз↔факт и весах, обученных на данных клиента, — и
именно поэтому право забрать всё должно быть безусловным. Удержание данных
заложником не усиливает позицию, а ослабляет её: совет директоров клиента
видит зависимость и торгуется жёстче, а юрист требует пункт об экспорте в
договор всё равно.

Экспортируется всё, что накоплено ДЛЯ клиента:

* леджер прогнозов и фактов + хеш-цепочка целостности;
* веса и биннинги скоринговой карты (в открытом виде, не в pickle);
* убеждения о конкурентах и журнал оценённых ходов;
* наблюдения ground truth с их источниками;
* политики мандата, журнал обходов, триггеры и их события;
* дизайны экспериментов;
* манифест: что, когда, сколько и с какой контрольной суммой.

ЧЕГО В ЭКСПОРТЕ НЕТ: соли псевдонимизации. Она хранится отдельно и в дамп не
попадает — иначе экспортированный архив становится способом восстановить ПИНФЛ
по хешам, и его утечка равносильна утечке базы заёмщиков.

ФОРМАТ: NDJSON и JSON, ZIP-контейнер. Никакого pickle: формат, который читается
только этой версией этой библиотеки, экспортом не является.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import config

#: версия формата экспорта. Меняется при несовместимом изменении раскладки.
EXPORT_FORMAT = "1.0"

#: файлы, которые НИКОГДА не попадают в экспорт
NEVER_EXPORT = ("totp_secret", "salt", "*.key", "*.pem", "credentials")


@dataclass
class ExportManifest:
    """Опись выгрузки: что вошло, сколько записей, контрольные суммы."""

    format: str = EXPORT_FORMAT
    created_at: float = 0.0
    geo: str = "UZ"
    parts: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    excluded: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def add(self, name: str, payload: str, n_records: int) -> None:
        self.parts[name] = {
            "records": n_records,
            "bytes": len(payload.encode("utf-8")),
            "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        }

    def to_dict(self) -> Dict[str, Any]:
        return {"format": self.format, "created_at": self.created_at,
                "geo": self.geo,
                "parts": {k: self.parts[k] for k in sorted(self.parts)},
                "excluded": list(self.excluded),
                "warnings": list(self.warnings),
                "note": ("соль псевдонимизации в экспорт НЕ включена: с нею "
                         "архив позволял бы восстановить персональные данные "
                         "по хешам")}


def _ndjson(rows: Sequence[Dict[str, Any]]) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":"))
                     for r in rows) + ("\n" if rows else "")


def _read_ndjson(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def collect(geo: str = "UZ", *, root: Optional[Path] = None,
            scorecard: Any = None,
            include: Optional[Sequence[str]] = None
            ) -> Tuple[Dict[str, str], ExportManifest]:
    """Собрать содержимое экспорта в память. Возвращает ``(файлы, опись)``.

    Отсутствующая часть не создаёт пустого файла и не роняет сбор: она
    отмечается в ``warnings``. Пустой файл в архиве неотличим от «данных не
    было», а это разные вещи для того, кто будет разбирать архив через год.
    """
    base = Path(root) if root else config.data_dir()
    man = ExportManifest(created_at=time.time(), geo=geo.upper())
    files: Dict[str, str] = {}
    want = set(include) if include else None

    def part(name: str, rows: Sequence[Dict[str, Any]], fname: str) -> None:
        if want is not None and name not in want:
            return
        if not rows:
            man.warnings.append("часть «%s» пуста — не выгружалась" % name)
            return
        payload = _ndjson(rows)
        files[fname] = payload
        man.add(name, payload, len(rows))

    g = geo.upper()
    dec = base / "decisions"
    part("forecasts", _read_ndjson(dec / ("%s.forecasts.ndjson" % g)),
         "ledger/forecasts.ndjson")
    part("outcomes", _read_ndjson(dec / ("%s.outcomes.ndjson" % g)),
         "ledger/outcomes.ndjson")
    part("decisions", _read_ndjson(dec / ("%s.decisions.ndjson" % g)),
         "ledger/decisions.ndjson")
    part("chain", _read_ndjson(dec / ("%s.chain.ndjson" % g)),
         "ledger/chain.ndjson")

    part("observations",
         _read_ndjson(base / "groundtruth" / "observations.ndjson"),
         "groundtruth/observations.ndjson")
    part("beliefs", _read_ndjson(base / "wargame" / "beliefs.ndjson"),
         "wargame/beliefs.ndjson")
    part("moves", _read_ndjson(base / "wargame" / "moves.ndjson"),
         "wargame/moves.ndjson")
    part("overrides", _read_ndjson(base / "mandate" / "overrides.ndjson"),
         "mandate/overrides.ndjson")
    part("trigger_events",
         _read_ndjson(base / "mandate" / "trigger_events.ndjson"),
         "mandate/trigger_events.ndjson")
    part("experiments", _read_ndjson(base / "experiments" / "designs.ndjson"),
         "experiments/designs.ndjson")
    part("reg_rules", _read_ndjson(base / "ffc" / "regrules.ndjson"),
         "ffc/regrules.ndjson")

    if scorecard is not None and (want is None or "scorecard" in want):
        payload = json.dumps(
            {"card": scorecard.to_dict(),
             "binnings": {k: v.to_dict()
                          for k, v in getattr(scorecard, "binnings", {}).items()}},
            ensure_ascii=False, indent=2, sort_keys=True)
        files["models/scorecard.json"] = payload
        man.add("scorecard", payload, 1)

    man.excluded = list(NEVER_EXPORT)
    return files, man


def export_zip(path: str, geo: str = "UZ", *, root: Optional[Path] = None,
               scorecard: Any = None,
               include: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Собрать ZIP-архив экспорта. Возвращает опись.

    Архив самоописателен: ``MANIFEST.json`` содержит контрольные суммы каждой
    части, ``README.txt`` — что это и как читать. Через год разбирать архив
    будет человек, у которого не будет ни этой платформы, ни этой переписки.
    """
    files, man = collect(geo, root=root, scorecard=scorecard, include=include)
    manifest = json.dumps(man.to_dict(), ensure_ascii=False, indent=2,
                          sort_keys=True)
    readme = _readme(man)

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for name, payload in sorted(files.items()):
            z.writestr(name, payload)
        z.writestr("MANIFEST.json", manifest)
        z.writestr("README.txt", readme)
    out = man.to_dict()
    out["path"] = str(p)
    out["size_bytes"] = p.stat().st_size
    return out


def _readme(man: ExportManifest) -> str:
    lines = [
        "ЭКСПОРТ ДАННЫХ КЛИЕНТА — платформа Атлас",
        "формат %s, собран %s UTC" % (
            man.format, time.strftime("%Y-%m-%d %H:%M",
                                      time.gmtime(man.created_at))),
        "",
        "Все файлы — открытые форматы (NDJSON: одна запись на строку, JSON).",
        "Никаких проприетарных или бинарных форматов: архив читается любым",
        "инструментом, а не только этой платформой.",
        "",
        "СОСТАВ:",
    ]
    labels = {
        "ledger/forecasts.ndjson": "прогнозы: что и когда было предсказано",
        "ledger/outcomes.ndjson": "факты: что произошло на самом деле",
        "ledger/decisions.ndjson": "решения, привязанные к прогнозам",
        "ledger/chain.ndjson": "хеш-цепочка: доказательство целостности леджера",
        "groundtruth/observations.ndjson": "наблюдения о рынке со ссылками на источники",
        "wargame/beliefs.ndjson": "накопленные оценки конкурентов",
        "wargame/moves.ndjson": "журнал оценённых ходов",
        "mandate/overrides.ndjson": "журнал обходов мандата (хеш-цепочка)",
        "mandate/trigger_events.ndjson": "срабатывания триггеров риска",
        "experiments/designs.ndjson": "дизайны экспериментов с отпечатками",
        "ffc/regrules.ndjson": "замеченные регуляторные нормы",
        "models/scorecard.json": "скоринговая карта: биннинги и веса",
    }
    for name in sorted(labels):
        lines.append("  %-36s %s" % (name, labels[name]))
    lines += [
        "",
        "ПРОВЕРКА ЦЕЛОСТНОСТИ:",
        "  MANIFEST.json содержит SHA-256 каждой части. Пересчитайте и сравните.",
        "  ledger/chain.ndjson связывает записи прогнозов хеш-цепочкой:",
        "  каждое звено несёт хеш предыдущего, правка любой записи ломает цепь.",
        "",
        "ЧЕГО ЗДЕСЬ НЕТ:",
        "  Соли псевдонимизации. Идентификаторы заёмщиков в выгрузке —",
        "  необратимые хеши; без соли восстановить персональные данные нельзя.",
        "  Соль хранится у вас отдельно и в архив не включается намеренно.",
    ]
    if man.warnings:
        lines += ["", "ПУСТЫЕ ЧАСТИ (данных не накоплено):"]
        lines += ["  " + w for w in man.warnings]
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class VerifyResult:
    """Проверка архива: читается ли и сходятся ли контрольные суммы."""

    ok: bool
    parts_checked: int
    mismatched: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "parts_checked": self.parts_checked,
                "mismatched": list(self.mismatched),
                "missing": list(self.missing), "reason": self.reason}


#: соответствие имени части имени файла в архиве
_PART_FILES = {
    "forecasts": "ledger/forecasts.ndjson",
    "outcomes": "ledger/outcomes.ndjson",
    "decisions": "ledger/decisions.ndjson",
    "chain": "ledger/chain.ndjson",
    "observations": "groundtruth/observations.ndjson",
    "beliefs": "wargame/beliefs.ndjson",
    "moves": "wargame/moves.ndjson",
    "overrides": "mandate/overrides.ndjson",
    "trigger_events": "mandate/trigger_events.ndjson",
    "experiments": "experiments/designs.ndjson",
    "reg_rules": "ffc/regrules.ndjson",
    "scorecard": "models/scorecard.json",
}


def verify_zip(path: str) -> VerifyResult:
    """Проверить архив по его собственной описи.

    Это не формальность: экспорт, который нельзя проверить, ничем не лучше
    отсутствия экспорта — принимающая сторона не отличит полный дамп от
    обрезанного на середине.
    """
    p = Path(path)
    if not p.exists():
        return VerifyResult(False, 0, reason="архив не найден")
    try:
        with zipfile.ZipFile(p, "r") as z:
            names = set(z.namelist())
            if "MANIFEST.json" not in names:
                return VerifyResult(False, 0, reason="в архиве нет описи")
            man = json.loads(z.read("MANIFEST.json").decode("utf-8"))
            mismatched: List[str] = []
            missing: List[str] = []
            checked = 0
            for part, meta in (man.get("parts") or {}).items():
                fname = _PART_FILES.get(part)
                if fname is None or fname not in names:
                    missing.append(part)
                    continue
                payload = z.read(fname).decode("utf-8")
                checked += 1
                if hashlib.sha256(payload.encode("utf-8")).hexdigest() != \
                        meta.get("sha256"):
                    mismatched.append(part)
    except (zipfile.BadZipFile, json.JSONDecodeError, KeyError) as e:
        return VerifyResult(False, 0, reason="архив повреждён: %s"
                                             % type(e).__name__)
    ok = not mismatched and not missing
    return VerifyResult(ok, checked, mismatched, missing,
                        "все части сошлись" if ok
                        else "части не сошлись — архив неполон или изменён")


def restore(path: str, target_root: str) -> Dict[str, Any]:
    """Развернуть архив в каталог данных чистой установки.

    Проверка идёт ПЕРЕД распаковкой: разворачивать архив, который не сходится
    с собственной описью, значит переносить повреждение дальше.
    """
    v = verify_zip(path)
    if not v.ok:
        return {"restored": False, "reason": v.reason,
                "verify": v.to_dict()}
    root = Path(target_root)
    root.mkdir(parents=True, exist_ok=True)
    layout = {
        "ledger/forecasts.ndjson": "decisions/{GEO}.forecasts.ndjson",
        "ledger/outcomes.ndjson": "decisions/{GEO}.outcomes.ndjson",
        "ledger/decisions.ndjson": "decisions/{GEO}.decisions.ndjson",
        "ledger/chain.ndjson": "decisions/{GEO}.chain.ndjson",
        "groundtruth/observations.ndjson": "groundtruth/observations.ndjson",
        "wargame/beliefs.ndjson": "wargame/beliefs.ndjson",
        "wargame/moves.ndjson": "wargame/moves.ndjson",
        "mandate/overrides.ndjson": "mandate/overrides.ndjson",
        "mandate/trigger_events.ndjson": "mandate/trigger_events.ndjson",
        "experiments/designs.ndjson": "experiments/designs.ndjson",
        "ffc/regrules.ndjson": "ffc/regrules.ndjson",
    }
    written: List[str] = []
    with zipfile.ZipFile(path, "r") as z:
        man = json.loads(z.read("MANIFEST.json").decode("utf-8"))
        geo = str(man.get("geo", "UZ")).upper()
        for src, dst in layout.items():
            if src not in z.namelist():
                continue
            out = root / dst.replace("{GEO}", geo)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(src))
            written.append(str(out.relative_to(root)))
    return {"restored": True, "files": sorted(written), "geo": geo,
            "note": "соль псевдонимизации нужно перенести отдельно — без неё "
                    "новые данные не сойдутся со старыми хешами"}


__all__ = ["ExportManifest", "collect", "export_zip", "verify_zip", "restore",
           "VerifyResult", "EXPORT_FORMAT", "NEVER_EXPORT"]
