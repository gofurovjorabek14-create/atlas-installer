"""L0 — RAG-корпус «Мозга» поверх паттерна ``intake/library.py``.

Индексирует книги дисциплин (заголовок, дисциплина, секции, лёгкая сводка);
тяжёлый текст на устройстве пользователя не хранится — только индекс и путь/URL
для догрузки при build-time дистилляции. Два применения:

* **build-time** — ``iter_chunks`` даёт дескрипторы секций для чанкинга при
  дистилляции (сам текст читает шаг дистилляции по ``path``);
* **runtime** — ``ground`` даёт релевантные ссылки-источники для ВНУТРЕННЕГО
  заземления объяснений. **В выдаче пользователю эти ссылки не показываются**
  (жёсткий принцип 1): наружу идёт только вывод, не «по такой-то книге».

Всё детерминировано (стабильный порядок, keyword-overlap ранжирование), stdlib.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import config


@dataclass
class CorpusSource:
    id: str
    discipline: int
    title: str
    path: str = ""                 # локальный путь/URL (тяжёлый контент off-device)
    doc_type: str = ""             # pdf | epub | djvu | txt
    size_mb: float = 0.0
    summary: str = ""
    sections: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CorpusSource":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def _source_id(title: str) -> str:
    return "src_" + hashlib.md5(title.strip().lower().encode("utf-8")).hexdigest()[:12]


_WORD = re.compile(r"[\w']+", re.UNICODE)


def _tokens(text: str) -> List[str]:
    return [t.lower() for t in _WORD.findall(text or "")]


class BrainCorpus:
    """Индекс-заземление книжного корпуса «Мозга» (RAG, только внутренний)."""

    #: наружу источники не показываются — заземление сугубо внутреннее
    user_visible = False

    def __init__(self, root: Optional[Path] = None):
        self.root = (Path(root) if root else config.brain_dir()) / "corpus"

    def _manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def load(self) -> List[CorpusSource]:
        mp = self._manifest_path()
        if not mp.exists():
            return []
        data = json.loads(mp.read_text(encoding="utf-8"))
        return [CorpusSource.from_dict(s) for s in data.get("sources", [])]

    def add_source(self, discipline: int, title: str, path: str = "",
                   doc_type: str = "", size_mb: float = 0.0,
                   summary: str = "", sections: Optional[List[str]] = None
                   ) -> CorpusSource:
        """Зарегистрировать книгу в индексе (идемпотентно по заголовку)."""
        src = CorpusSource(id=_source_id(title), discipline=discipline,
                           title=title, path=path, doc_type=doc_type,
                           size_mb=size_mb, summary=summary,
                           sections=list(sections or []))
        sources = {s.id: s for s in self.load()}
        sources[src.id] = src
        self._write(list(sources.values()))
        return src

    def _write(self, sources: List[CorpusSource]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        ordered = sorted(sources, key=lambda s: (s.discipline, s.title))
        payload = {"sources": [s.to_dict() for s in ordered],
                   "n": len(ordered)}
        self._manifest_path().write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    def ground(self, query: str, discipline: Optional[int] = None,
               k: int = 3) -> List[Dict[str, Any]]:
        """Вернуть k наиболее релевантных источников (ВНУТРЕННЕ; не для выдачи).

        Детерминированный keyword-overlap скор по заголовку/сводке/секциям."""
        q = set(_tokens(query))
        scored: List[tuple] = []
        for s in self.load():
            if discipline is not None and s.discipline != discipline:
                continue
            hay = set(_tokens(s.title + " " + s.summary + " " + " ".join(s.sections)))
            overlap = len(q & hay)
            if overlap > 0:
                scored.append((overlap, s))
        scored.sort(key=lambda t: (-t[0], t[1].title))
        return [{"source_id": s.id, "discipline": s.discipline, "title": s.title,
                 "score": ov} for ov, s in scored[:max(1, k)]]

    def iter_chunks(self, source_id: str) -> List[Dict[str, Any]]:
        """Дескрипторы секций для build-time чанкинга (текст читает шаг дистилляции)."""
        for s in self.load():
            if s.id == source_id:
                return [{"source_id": s.id, "path": s.path, "section": sec,
                         "discipline": s.discipline}
                        for sec in (s.sections or ["<whole>"])]
        return []


__all__ = ["BrainCorpus", "CorpusSource"]
