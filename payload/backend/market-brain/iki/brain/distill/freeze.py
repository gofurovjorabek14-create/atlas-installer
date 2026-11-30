"""Заморозка результата дистилляции в статический версионированный ассет.

Ключ к детерминизму runtime при недетерминированном build-time: выход Claude
ЗАМОРАЖИВАЕТСЯ в ``data/brain/dist/<version>/`` с контент-адресной версией и
manifest. Повторная дистилляция создаёт НОВУЮ версию, не перезаписывает; runtime
пинит версию (как ``LearnedStore``). Указатель ``dist/LATEST`` — атомарно.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from ... import config
from ..schema import Mechanism


def _dist_root(root: Optional[Path]) -> Path:
    return (Path(root) if root else config.brain_dir()) / "dist"


def freeze(mechanisms: List[Mechanism], extractor: str = "",
           coverage: Optional[Dict[str, Any]] = None,
           created_at: float = 0.0, root: Optional[Path] = None) -> Dict[str, Any]:
    """Заморозить механизмы в новую версию. Версия — контент-адрес (без времени)."""
    dist = _dist_root(root)
    items = sorted((m.to_dict() for m in mechanisms), key=lambda d: d["id"])
    payload = json.dumps(items, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    version = "dist" + str(len(items)) + "-" + \
        hashlib.md5(payload.encode("utf-8")).hexdigest()[:8]
    vdir = dist / version
    vdir.mkdir(parents=True, exist_ok=True)
    with (vdir / "mechanisms.ndjson").open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = {"version": version, "n": len(items), "extractor": extractor,
                "coverage": coverage or {}, "created_at": created_at}
    (vdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    _set_latest(dist, version)
    return {"version": version, "dir": str(vdir), "n": len(items)}


def _set_latest(dist: Path, version: str) -> None:
    dist.mkdir(parents=True, exist_ok=True)
    ptr = dist / "LATEST"
    tmp = ptr.with_suffix(".LATEST.tmp")
    tmp.write_text(version, encoding="utf-8")
    os.replace(tmp, ptr)


def latest_version(root: Optional[Path] = None) -> Optional[str]:
    ptr = _dist_root(root) / "LATEST"
    if ptr.exists():
        return ptr.read_text(encoding="utf-8").strip()
    return None


def load_frozen(version: Optional[str] = None,
                root: Optional[Path] = None) -> List[Mechanism]:
    """Прочитать замороженную версию (по умолчанию LATEST) детерминированно."""
    version = version or latest_version(root)
    if not version:
        return []
    path = _dist_root(root) / version / "mechanisms.ndjson"
    if not path.exists():
        return []
    out: List[Mechanism] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(Mechanism.from_dict(json.loads(line)))
    return out


__all__ = ["freeze", "load_frozen", "latest_version"]
