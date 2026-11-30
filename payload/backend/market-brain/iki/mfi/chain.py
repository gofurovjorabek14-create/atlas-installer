# -*- coding: utf-8 -*-
"""Хеш-цепочка над леджером прогнозов. Закрывает блокер Б5.

``DecisionStore`` пишет NDJSON построчно и append-only — по устройству кода.
Но файл лежит на машине клиента и правится блокнотом. Вся доказательная
конструкция «мы предсказали это заранее» держалась на честном слове.

Здесь над существующим журналом надстраивается цепочка: на каждую запись —
звено с хешем предыдущего. Сам леджер НЕ меняется: цепочка ведётся отдельным
файлом и ссылается на ``prediction_id``. Это принципиально — переписывать
формат журнала значило бы обесценить все прежние записи и всех его читателей.

Что цепочка доказывает и чего не доказывает:

* **доказывает целостность** — правка любого байта обнаруживается одним проходом;
* **не доказывает давность** — владелец машины может перегенерировать цепочку
  целиком. Давность даёт только внешний якорь: корневой хеш, отданный наружу
  (сервер лицензий, канал клиента, любой независимый свидетель). Поэтому
  ``verify`` возвращает ``anchored`` отдельным полем, а не смешивает с
  целостностью.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .. import config

GENESIS = "0" * 64

#: сколько записей может пройти без внешнего якоря, прежде чем это станет
#: замечанием. Не запрет: связи может не быть неделями, и останавливать работу
#: из-за этого нельзя.
ANCHOR_EVERY = 50


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def canonical(payload: Dict[str, Any]) -> str:
    """Каноническая форма записи: порядок ключей фиксирован.

    Без канонизации один и тот же прогноз, сериализованный дважды, даёт разные
    хеши — и цепочка «ломается» без всякого вмешательства.
    """
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


@dataclass(frozen=True)
class Link:
    """Звено цепочки."""

    seq: int
    prev: str
    payload_hash: str
    digest: str
    ts: float
    prediction_id: str = ""
    anchor: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ChainStatus:
    """Итог проверки: целостность и давность — РАЗНЫЕ вещи."""

    intact: bool
    n_links: int
    broken_at: int = -1
    reason: str = ""
    anchored: bool = False
    last_anchor_seq: int = -1
    unanchored_tail: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class LedgerChain:
    """Цепочка над журналом прогнозов конкретной географии."""

    def __init__(self, geo: str, root: Optional[Path] = None):
        self.geo = geo.upper()
        self.root = Path(root) if root else config.decisions_dir()

    def _path(self) -> Path:
        return self.root / ("%s.chain.ndjson" % self.geo)

    # -- чтение -----------------------------------------------------------
    def links(self) -> List[Dict[str, Any]]:
        p = self._path()
        if not p.exists():
            return []
        out: List[Dict[str, Any]] = []
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"__broken__": line})
        return out

    def head(self) -> str:
        ls = [l for l in self.links() if "__broken__" not in l]
        return ls[-1]["digest"] if ls else GENESIS

    # -- запись -----------------------------------------------------------
    def append(self, payload: Dict[str, Any], *, prediction_id: str = "",
               anchor: str = "", now: Optional[float] = None) -> Link:
        """Добавить звено для записи журнала."""
        ls = [l for l in self.links() if "__broken__" not in l]
        prev = ls[-1]["digest"] if ls else GENESIS
        seq = len(ls)
        ts = time.time() if now is None else now
        ph = _sha(canonical(payload))
        digest = _sha("%d|%s|%s|%.3f" % (seq, prev, ph, ts))
        link = Link(seq=seq, prev=prev, payload_hash=ph, digest=digest, ts=ts,
                    prediction_id=prediction_id, anchor=anchor)
        p = self._path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(link.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return link

    def append_forecast(self, record: Any, *, anchor: str = "",
                        now: Optional[float] = None) -> Link:
        """Звено для ``ForecastRecord``: хешируется его же сериализация."""
        payload = record.to_dict() if hasattr(record, "to_dict") else dict(record)
        return self.append(payload,
                           prediction_id=str(payload.get("prediction_id", "")),
                           anchor=anchor, now=now)

    # -- проверка ---------------------------------------------------------
    def verify(self, records: Optional[Sequence[Dict[str, Any]]] = None
               ) -> ChainStatus:
        """Проверить цепочку и, если переданы записи, их соответствие звеньям.

        ``records`` — содержимое журнала прогнозов. Без него проверяется только
        внутренняя связность звеньев: этого достаточно, чтобы поймать правку
        цепочки, но НЕ достаточно, чтобы поймать правку самого журнала. Полная
        проверка требует обоих файлов, и это указано в ``reason``.
        """
        ls = self.links()
        by_pid: Dict[str, Dict[str, Any]] = {}
        if records is not None:
            for r in records:
                pid = str(r.get("prediction_id", ""))
                if pid:
                    by_pid[pid] = r

        prev = GENESIS
        last_anchor = -1
        for i, l in enumerate(ls):
            if "__broken__" in l:
                return ChainStatus(False, len(ls), i, "звено %d нечитаемо" % i)
            if l.get("prev") != prev:
                return ChainStatus(False, len(ls), i,
                                   "звено %d: разрыв связи с предыдущим" % i)
            expect = _sha("%d|%s|%s|%.3f" % (l.get("seq"), l.get("prev"),
                                             l.get("payload_hash"),
                                             float(l.get("ts", 0.0))))
            if expect != l.get("digest"):
                return ChainStatus(False, len(ls), i,
                                   "звено %d: хеш звена не сходится" % i)
            pid = str(l.get("prediction_id", ""))
            if records is not None and pid:
                rec = by_pid.get(pid)
                if rec is None:
                    return ChainStatus(False, len(ls), i,
                                       "звено %d: запись %s исчезла из журнала"
                                       % (i, pid))
                if _sha(canonical(rec)) != l.get("payload_hash"):
                    return ChainStatus(False, len(ls), i,
                                       "звено %d: запись %s изменена после "
                                       "фиксации" % (i, pid))
            if l.get("anchor"):
                last_anchor = i
            prev = l["digest"]

        tail = len(ls) - 1 - last_anchor if ls else 0
        reason = "цепочка целостна"
        if records is None:
            reason += "; журнал не сверялся — проверена только связность звеньев"
        if ls and last_anchor < 0:
            reason += ("; внешнего якоря нет — доказана целостность, но не "
                       "давность записей")
        elif tail >= ANCHOR_EVERY:
            reason += "; без якоря накопилось %d звеньев" % tail
        return ChainStatus(True, len(ls), -1, reason, last_anchor >= 0,
                           last_anchor, max(0, tail))


def protect(store: Any, geo: str, root: Optional[Path] = None
            ) -> ChainStatus:
    """Достроить цепочку по уже существующему журналу и проверить её.

    Записи, появившиеся до включения цепочки, покрываются задним числом — и
    это ЧЕСТНО отмечается: они защищены от последующей правки, но их прошлое
    цепочкой не подтверждается. Делать вид, что подтверждается, было бы хуже,
    чем не иметь цепочки вовсе.
    """
    chain = LedgerChain(geo, root)
    existing = {str(l.get("prediction_id", "")) for l in chain.links()
                if "__broken__" not in l}
    records = [f.to_dict() for f in store.load_forecasts(geo)]
    added = 0
    for r in records:
        pid = str(r.get("prediction_id", ""))
        if pid and pid not in existing:
            chain.append(r, prediction_id=pid, now=float(r.get("created_at", 0.0)))
            added += 1
    st = chain.verify(records)
    if added and st.intact:
        st = ChainStatus(st.intact, st.n_links, st.broken_at,
                         st.reason + ("; %d записей покрыто задним числом — "
                                      "их давность цепочкой не подтверждается"
                                      % added),
                         st.anchored, st.last_anchor_seq, st.unanchored_tail)
    return st


__all__ = ["LedgerChain", "Link", "ChainStatus", "protect", "canonical",
           "GENESIS", "ANCHOR_EVERY"]
