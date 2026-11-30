"""Хранилище баз материалов Алгоритма 4 — «главный сервер».

Тяжёлые материалы (аналитические отчёты, книги, датасеты) не должны занимать
место на устройстве пользователя: сюда складывается индекс базы под каждый
запрос и лёгкий контент (сводки/выдержки), а тяжёлое содержимое догружается
по URL при необходимости. При развёртывании каталог ``config.library_dir()``
монтируется на серверное хранилище — интерфейс класса при этом не меняется.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import List, Optional

from .. import config
from .models import MaterialRecord, SourcedFact


def query_id(geo: str, decision_text: str) -> str:
    """Стабильный идентификатор запроса (гео + текст решения)."""
    h = hashlib.md5(f"{geo.upper()}|{decision_text.strip()}".encode("utf-8"))
    return h.hexdigest()[:12]


class MaterialStore:
    """Файловое хранилище базы материалов одного запроса."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.library_dir()

    def dir_for(self, qid: str) -> Path:
        return self.root / qid

    def save(self, qid: str, materials: List[MaterialRecord],
             facts: List[SourcedFact]) -> str:
        """Сохранить индекс базы и лёгкий контент; вернуть путь каталога.

        У материалов заполняются ``stored``/``storage_path`` — на устройстве
        пользователя остаётся только этот индекс, не сами документы.
        """
        target = self.dir_for(qid)
        target.mkdir(parents=True, exist_ok=True)

        # лёгкий контент (сводки) — по файлу на материал
        content_dir = target / "content"
        content_dir.mkdir(exist_ok=True)
        for m in materials:
            fname = m.id.replace("/", "_").replace("#", "_") + ".txt"
            path = content_dir / fname
            path.write_text(
                f"{m.title}\n{m.url}\n{m.doc_type}, ~{m.size_mb} МБ, "
                f"{m.published}\n\n{m.summary}\n",
                encoding="utf-8",
            )
            m.stored = True
            m.storage_path = str(path)

        index = {
            "query_id": qid,
            "materials": [m.to_dict() for m in materials],
            "facts": [f.to_dict() for f in facts],
            "totals": {
                "materials": len(materials),
                "sources": len({m.source for m in materials}
                               | {f.source for f in facts if f.source}),
                "size_mb": round(sum(m.size_mb for m in materials), 1),
            },
        }
        (target / "index.json").write_text(
            json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
        return str(target)

    def load_index(self, qid: str) -> Optional[dict]:
        path = self.dir_for(qid) / "index.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
