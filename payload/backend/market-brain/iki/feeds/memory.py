# -*- coding: utf-8 -*-
"""Эфемерная семантическая память: сырьё → вектор и связи → сырьё стёрто.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Чтобы хранилище не пухло, Атлас не держит сырые HTML,
тяжёлые JSON и полные тексты. Пришедший текст разбивается на куски, каждый кусок
превращается в плотный вектор и узлы графа, и после этого сырьё удаляется. Остаётся
только лёгкий сжатый след «состояния мира».

ЧТО ЗДЕСЬ ЕСТЬ.

* :class:`Embedder` — локальное детерминированное вложение текста в общее пространство
  (сворачивает кириллицу, латиницу и узбекские буквы к общему виду; слова и символьные
  3-граммы хэшируются в фиксированный вектор). ЧЕСТНО: это ЛЕКСИЧЕСКОЕ вложение, а не
  обученная семантика; оно ловит общие слова и формы, но не синонимы на разных языках.
  Настоящая многоязычная модель и векторная база (FAISS/Qdrant) — отдельная зависимость,
  её ставит владелец (см. аудит, этап 4). Интерфейс один: ``embed(texts) -> матрица``.
* :class:`SemanticMemory` — склад векторов и графа с ПОЛИТИКОЙ НУЛЕВОГО СЫРЬЯ:
  * :meth:`remember` вкладывает текст, кладёт вектор, узлы сущностей и рёбра; сырьё НЕ
    хранится (по умолчанию держится только короткий заголовок для читаемости — длину
    можно свести к нулю);
  * дубликаты по хэшу содержимого не удваиваются;
  * сборка мусора: записи старше ``ttl_days`` и всё сверх ``max_items`` вытесняются
    (сначала самые старые) — это и есть «агрессивная очистка» и сжатый след;
  * :meth:`search` — косинусный поиск; :meth:`footprint` — сколько памяти занято;
  * :meth:`purge_files` — надёжно (перезапись + удаление) стирает временные файлы сырья.
* Граф: узлы — сущности, рёбра — совстречаемость и «сигнал → сущность», только счётчики.

Только numpy и стандартная библиотека.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

Array = np.ndarray

# Свёртка узбекской латиницы (закон 21.10.2026: Ö Ğ Ş Ç) и частых диграфов к базовым буквам,
# плюс кириллица → латиница — чтобы «Тошкент», «Toshkent» и «Toşkent» попадали в один вектор.
_FOLD = {"ö": "o", "ğ": "g", "ş": "sh", "ç": "ch",
         "ʻ": "", "ʼ": "", "'": "", "`": "", "‘": "", "’": "", "‛": "",
         "′": "", "´": "", "ʻ": "", "ʼ": ""}
_CYR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
        "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
        "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya", "ў": "o", "қ": "q", "ғ": "g",
        "ҳ": "h", "ё": "e"}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def fold(text: str) -> str:
    """Единый вид слова: нижний регистр, диакритика снята, кириллица и узбекские буквы
    переведены в латиницу. Так разноязычные написания одного имени сближаются."""
    s = unicodedata.normalize("NFKC", (text or "")).casefold()
    out = []
    for ch in s:
        if ch in _FOLD:
            out.append(_FOLD[ch])
        elif ch in _CYR:
            out.append(_CYR[ch])
        else:
            out.append(ch)
    s = "".join(out)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return s


def _h(token: str, dim: int) -> int:
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=6).digest(), "little") % dim


class Embedder:
    """Локальное лексическое вложение в общее для языков пространство (хэширование слов и
    символьных 3-грамм свёрнутого текста). Детерминировано, без внешних моделей."""

    def __init__(self, dim: int = 512, char_n: int = 3):
        self.dim, self.char_n = dim, char_n

    def embed(self, texts: Sequence[str]) -> Array:
        M = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            f = fold(t)
            for w in _WORD.findall(f):
                M[i, _h("w:" + w, self.dim)] += 1.0
                g = f"#{w}#"
                for j in range(len(g) - self.char_n + 1):
                    M[i, _h("c:" + g[j:j + self.char_n], self.dim)] += 0.3
        M = np.log1p(M)
        n = np.linalg.norm(M, axis=1, keepdims=True)
        return M / np.where(n == 0, 1.0, n)

    def one(self, text: str) -> Array:
        return self.embed([text])[0]


def chunk(text: str, size: int = 600, overlap: int = 80) -> List[str]:
    """Разбить длинный текст на куски по границам предложений, не длиннее ``size`` символов."""
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= size:
        return [text] if text else []
    parts = re.split(r"(?<=[.!?…])\s+", text)
    out, cur = [], ""
    for p in parts:
        if len(cur) + len(p) + 1 > size and cur:
            out.append(cur.strip())
            cur = cur[-overlap:] + " " + p if overlap else p
        else:
            cur = (cur + " " + p).strip()
    if cur.strip():
        out.append(cur.strip())
    return out


@dataclass
class Record:
    """Сжатый след одного куска: вектор хранится отдельно, сырья нет."""
    id: str
    source: str
    url_hash: str
    ts: float
    lang: str
    snippet: str                      # короткий заголовок для читаемости (может быть пустым)
    entities: List[str] = field(default_factory=list)
    events: List[str] = field(default_factory=list)
    sentiment: float = 0.0
    content_hash: str = ""

    def meta(self) -> Dict[str, Any]:
        return asdict(self)


class SemanticMemory:
    """Склад векторов и графа связей с политикой нулевого сырья и сборкой мусора."""

    def __init__(self, dim: int = 512, *, embedder: Optional[Embedder] = None, max_items: int = 100_000,
                 ttl_days: float = 30.0, snippet_chars: int = 140):
        self.embedder = embedder or Embedder(dim)
        self.dim = self.embedder.dim
        self.max_items = max_items
        self.ttl = ttl_days * 86400.0
        self.snippet_chars = snippet_chars
        self._vecs = np.zeros((0, self.dim), dtype=np.float32)
        self.records: List[Record] = []
        self._seen: Dict[str, int] = {}
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.edges: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.purged_bytes = 0
        self.evicted = 0

    # — запись —
    def remember(self, text: str, *, source: str = "", url: str = "", ts: Optional[float] = None,
                 lang: str = "", entities: Sequence[str] = (), events: Sequence[str] = (),
                 sentiment: float = 0.0, title: str = "") -> List[str]:
        """Вложить текст (разбив на куски), положить векторы, узлы и рёбра. Сырьё НЕ хранится.
        Возвращает id созданных записей (пустой список — если всё было дублем)."""
        ts = time.time() if ts is None else float(ts)
        uh = hashlib.blake2b((url or source).encode("utf-8"), digest_size=8).hexdigest()
        ents = sorted({e for e in entities if e})
        evs = sorted({e for e in events if e})
        chunks = chunk(text) or ([title] if title else [])
        if not chunks:
            return []
        vecs = self.embedder.embed(chunks)
        new_ids, new_rows = [], []
        for ch, v in zip(chunks, vecs):
            chash = hashlib.blake2b(fold(ch).encode("utf-8"), digest_size=16).hexdigest()
            if chash in self._seen:
                continue
            rid = hashlib.blake2b(f"{uh}|{chash}".encode(), digest_size=10).hexdigest()
            snip = (title or ch)[: self.snippet_chars]
            rec = Record(rid, source, uh, ts, lang, snip, ents, evs, float(sentiment), chash)
            self._seen[chash] = len(self.records)
            self.records.append(rec)
            new_rows.append(v)
            new_ids.append(rid)
        if new_rows:
            self._vecs = np.vstack([self._vecs, np.array(new_rows, dtype=np.float32)])
        self._link(ents, evs, source)
        self._gc(now=ts)
        return new_ids

    def _link(self, entities: Sequence[str], events: Sequence[str], source: str) -> None:
        for e in entities:
            nd = self.nodes.setdefault(e, {"id": e, "kind": "entity", "count": 0, "events": {}})
            nd["count"] += 1
            for ev in events:
                nd["events"][ev] = nd["events"].get(ev, 0) + 1
        for i, a in enumerate(entities):                  # совстречаемость сущностей в одном сигнале
            for b in entities[i + 1:]:
                key = (a, b) if a < b else (b, a)
                ed = self.edges.setdefault(key, {"a": key[0], "b": key[1], "weight": 0, "sources": set()})
                ed["weight"] += 1
                ed["sources"].add(source)

    # — сборка мусора —
    def _gc(self, now: float) -> None:
        keep = np.ones(len(self.records), dtype=bool)
        if self.ttl > 0:
            for i, r in enumerate(self.records):
                if now - r.ts > self.ttl:
                    keep[i] = False
        alive = int(keep.sum())
        if alive > self.max_items:                        # сверх предела — самые старые
            order = np.argsort([r.ts for r in self.records])
            drop = [i for i in order if keep[i]][: alive - self.max_items]
            keep[drop] = False
        if keep.all():
            return
        self.evicted += int((~keep).sum())
        self._vecs = self._vecs[keep]
        self.records = [r for r, k in zip(self.records, keep) if k]
        self._seen = {r.content_hash: i for i, r in enumerate(self.records)}

    # — чтение —
    def search(self, query: str, k: int = 10, *, event: Optional[str] = None,
               entity: Optional[str] = None) -> List[Dict[str, Any]]:
        if not len(self._vecs):
            return []
        q = self.embedder.one(query)
        sim = self._vecs @ q
        idx = np.argsort(-sim)
        out = []
        for i in idx:
            r = self.records[i]
            if (event and event not in r.events) or (entity and entity not in r.entities):
                continue
            out.append({**r.meta(), "score": round(float(sim[i]), 4)})
            if len(out) >= k:
                break
        return out

    def neighbors(self, entity: str, k: int = 10) -> List[Dict[str, Any]]:
        out = [{"entity": e["b"] if e["a"] == entity else e["a"], "weight": e["weight"]}
               for e in self.edges.values() if entity in (e["a"], e["b"])]
        return sorted(out, key=lambda d: -d["weight"])[:k]

    def graph_snapshot(self) -> Dict[str, Any]:
        return {"nodes": [{"id": n["id"], "count": n["count"], "events": n["events"]}
                          for n in sorted(self.nodes.values(), key=lambda n: -n["count"])],
                "edges": [{"a": e["a"], "b": e["b"], "weight": e["weight"], "sources": sorted(e["sources"])}
                          for e in sorted(self.edges.values(), key=lambda e: -e["weight"])]}

    def footprint(self) -> Dict[str, Any]:
        vec = int(self._vecs.nbytes)
        meta = sum(len(json.dumps(r.meta(), ensure_ascii=False)) for r in self.records)
        graph = len(self.nodes) * 40 + len(self.edges) * 48
        return {"records": len(self.records), "vectors_bytes": vec, "meta_bytes": meta,
                "graph_bytes": graph, "total_bytes": vec + meta + graph, "nodes": len(self.nodes),
                "edges": len(self.edges), "evicted": self.evicted, "purged_raw_bytes": self.purged_bytes,
                "raw_retained": False}

    # — надёжное удаление сырья —
    def purge_files(self, paths: Iterable[os.PathLike], *, passes: int = 1) -> int:
        """Перезаписать и удалить временные файлы сырья. Возвращает число стёртых байт.
        Это НЕ криминалистическое уничтожение (на SSD и журналируемых ФС гарантий нет) —
        это гигиена: не оставлять сырьё на диске дольше обработки."""
        total = 0
        for p in paths:
            p = Path(p)
            try:
                sz = p.stat().st_size
                with open(p, "r+b", buffering=0) as f:
                    for _ in range(max(1, passes)):
                        f.seek(0)
                        f.write(os.urandom(sz))
                        f.flush()
                        os.fsync(f.fileno())
                os.remove(p)
                total += sz
            except OSError:
                continue
        self.purged_bytes += total
        return total

    # — компактная персистентность (только след, без сырья) —
    def save(self, path: os.PathLike) -> None:
        d = Path(path)
        d.mkdir(parents=True, exist_ok=True)
        np.save(d / "vectors.npy", self._vecs)
        (d / "records.jsonl").write_text(
            "\n".join(json.dumps(r.meta(), ensure_ascii=False) for r in self.records), encoding="utf-8")
        (d / "graph.json").write_text(json.dumps(self.graph_snapshot(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: os.PathLike, **kw: Any) -> "SemanticMemory":
        d = Path(path)
        m = cls(**kw)
        m._vecs = np.load(d / "vectors.npy")
        for line in (d / "records.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = Record(**json.loads(line))
                m._seen[r.content_hash] = len(m.records)
                m.records.append(r)
        if m._vecs.shape[0] != len(m.records):
            raise ValueError("векторы и записи рассинхронизированы")
        for r in m.records:
            m._link(r.entities, r.events, r.source)
        return m


__all__ = ["fold", "chunk", "Embedder", "Record", "SemanticMemory"]
