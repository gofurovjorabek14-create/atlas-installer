# -*- coding: utf-8 -*-
"""Эфемерная обработка: сырьё живёт только в RAM, после векторизации обнуляется.

ЗАЧЕМ (ТЗ 12.11.2026, «Volatile Processing & Ephemeral Storage Shredder»). Атласу не нужно
хранить чужие HTML, PDF и выгрузки — нужны векторы и граф связей. Модуль делает три вещи:

* :class:`RawBuffer` — сырой ответ кладётся в ``bytearray`` (изменяемая память), а не в
  неизменяемый ``bytes``. После обработки буфер **обнуляется на месте** (``ctypes.memset``) и
  проверяется: все байты равны нулю.
* :class:`EphemeralPool` — общий бюджет RAM на сырьё. Сверх бюджета ответ отклоняется,
  **на диск ничего не сбрасывается** (вариант с ``/dev/shm`` не нужен: на Windows его нет, а на
  Linux это тоже файл в tmpfs). Пул считает выделено/стёрто/пик и в конце выселяет всё живое.
* :class:`EphemeralPipeline` — сквозной проход: шлюз → буфер → адаптер → обработчик →
  :class:`~iki.feeds.memory.SemanticMemory` → обнуление в ``finally`` (даже при ошибке разбора).

ЧЕСТНАЯ ГРАНИЦА. Обнуляется буфер, в который пришли байты. Python при декодировании создаёт
неизменяемые строки (``str``) — их обнулить штатно нельзя; модуль отпускает ссылки и зовёт
``gc.collect()``, но память под ними освобождает интерпретатор, а не мы. Сетевой стек (httpx,
TLS) тоже держит свои копии. Поэтому обещание звучит так: **сырьё не пишется на диск и не
переживает обработку в наших структурах** — а не «криминалистически невосстановимо из RAM».
Это гигиена хранения, не антикриминалистика.

Запуск::

    python -X utf8 -m iki.feeds.ephemeral_gc --sources sources.json [--out папка] [--budget-mb 64]

``sources.json`` — список каналов (см. :class:`~iki.feeds.adapters.Channel`).
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import gc
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import adapters as A
from .memory import SemanticMemory
from .processor import process


class BudgetExceeded(MemoryError):
    """Сырьё не помещается в бюджет RAM — ответ отклонён, на диск не сброшен."""


class RawBuffer:
    """Изменяемый буфер сырья с обнулением на месте. Используется как контекст-менеджер."""

    __slots__ = ("_buf", "_n", "_pool", "_wiped", "url", "content_type")

    def __init__(self, pool: "EphemeralPool", *, url: str = "", content_type: str = ""):
        self._buf = bytearray()          # ёмкость; занято — первые self._n байт
        self._n = 0
        self._pool = pool
        self._wiped = False
        self.url, self.content_type = url, content_type

    def __len__(self) -> int:
        return self._n

    def reserve(self, capacity: int) -> None:
        """Заранее выделить ёмкость (если сервер назвал Content-Length) — меньше перевыделений."""
        if capacity > len(self._buf):
            self._grow(capacity)

    def _grow(self, need: int) -> None:
        # Ёмкость растёт ЯВНО: новая область выделяется, данные копируются, старая обнуляется.
        # Если бы рос сам bytearray (extend), прежний блок ушёл бы в кучу необнулённым.
        old_cap = len(self._buf)
        new_cap = max(need, old_cap * 2, 4096)
        self._pool._reserve(new_cap - old_cap)
        grown = bytearray(new_cap)
        if self._n:
            grown[: self._n] = memoryview(self._buf)[: self._n]
        _zero(self._buf)
        self._buf = grown

    def reset(self) -> None:
        """Обнулить содержимое, сохранив ёмкость (перед повтором запроса после обрыва)."""
        _zero(self._buf)
        self._n = 0

    def write(self, chunk: bytes) -> None:
        if self._wiped:
            raise ValueError("буфер уже стёрт")
        k = len(chunk)
        if self._n + k > len(self._buf):
            self._grow(self._n + k)
        self._buf[self._n: self._n + k] = chunk
        self._n += k

    def view(self) -> memoryview:
        if self._wiped:
            raise ValueError("буфер уже стёрт")
        return memoryview(self._buf)[: self._n]

    def text(self, encoding: str = "utf-8") -> str:
        """Декодированная копия (неизменяемая строка — см. честную границу в шапке модуля)."""
        return bytes(self.view()).decode(encoding, errors="replace")

    def wipe(self) -> int:
        """Обнулить всю ёмкость на месте, проверить и отпустить. Возвращает число стёртых байт."""
        if self._wiped:
            return 0
        cap = len(self._buf)
        _zero(self._buf)
        if any(self._buf):                                # проверка: должно быть всё нули
            raise RuntimeError("обнуление не удалось")
        self._wiped = True
        self._buf = bytearray()                           # не clear(): на старый блок могут смотреть memoryview
        self._n = 0
        self._pool._release(self, cap)
        return cap

    @property
    def wiped(self) -> bool:
        return self._wiped

    def __enter__(self) -> "RawBuffer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.wipe()


def _zero(buf: bytearray) -> None:
    n = len(buf)
    if n:
        ctypes.memset((ctypes.c_char * n).from_buffer(buf), 0, n)


@dataclass
class PoolStats:
    allocated_bytes: int = 0
    wiped_bytes: int = 0
    live_bytes: int = 0
    peak_bytes: int = 0
    buffers_opened: int = 0
    buffers_wiped: int = 0
    rejected_over_budget: int = 0
    disk_writes: int = 0                                  # инвариант: всегда 0


class EphemeralPool:
    """Бюджет RAM на сырьё и учёт живых буферов."""

    def __init__(self, budget_bytes: int = 64 * 1024 * 1024):
        self.budget = int(budget_bytes)
        self.stats = PoolStats()
        self._live: Dict[int, RawBuffer] = {}

    def open(self, *, url: str = "", content_type: str = "") -> RawBuffer:
        b = RawBuffer(self, url=url, content_type=content_type)
        self._live[id(b)] = b
        self.stats.buffers_opened += 1
        return b

    def _reserve(self, n: int) -> None:
        if self.stats.live_bytes + n > self.budget:
            self.stats.rejected_over_budget += 1
            raise BudgetExceeded(f"сырьё сверх бюджета {self.budget} байт")
        self.stats.live_bytes += n
        self.stats.allocated_bytes += n
        self.stats.peak_bytes = max(self.stats.peak_bytes, self.stats.live_bytes)

    def _release(self, buf: RawBuffer, n: int) -> None:
        self._live.pop(id(buf), None)
        self.stats.live_bytes = max(0, self.stats.live_bytes - n)
        self.stats.wiped_bytes += n
        self.stats.buffers_wiped += 1

    def evict_all(self) -> int:
        """Обнулить все ещё живые буферы (аварийный выход, конец прогона)."""
        total = sum(b.wipe() for b in list(self._live.values()))
        gc.collect()
        return total

    @property
    def live(self) -> int:
        return len(self._live)


# ── сквозной проход ─────────────────────────────────────────────────────────────

@dataclass
class EphemeralReport:
    channels: int = 0
    documents: int = 0
    records: int = 0
    metrics: int = 0
    errors: List[str] = field(default_factory=list)
    gateway: Dict[str, Any] = field(default_factory=dict)
    pool: Dict[str, Any] = field(default_factory=dict)
    memory: Dict[str, Any] = field(default_factory=dict)
    sample_metrics: List[Dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EphemeralPipeline:
    """Шлюз → буфер в RAM → адаптер → сигнал → память → обнуление."""

    def __init__(self, gateway: Any, *, memory: Optional[SemanticMemory] = None,
                 pool: Optional[EphemeralPool] = None, max_follow_total: int = 200):
        self.gw = gateway
        self.memory = memory or SemanticMemory()
        self.pool = pool or EphemeralPool()
        self.max_follow_total = max_follow_total
        self.report = EphemeralReport()

    def _ingest(self, doc: A.Document) -> None:
        body = f"{doc.title}\n{doc.text}".strip()
        if not body:
            return
        sig = process(body, source=doc.source, url=doc.url, published=doc.published, is_html=False)
        if doc.title:
            sig.title = doc.title
        ids = self.memory.remember(sig.text or body, **{**sig.to_memory_kwargs(), "ts": _ts(doc.published)})
        self.report.documents += 1
        self.report.records += len(ids)
        self.report.metrics += len(sig.metrics)
        for m in sig.metrics[:3]:
            if len(self.report.sample_metrics) < 30:
                self.report.sample_metrics.append({"source": doc.source, **asdict(m)})
        del sig, body

    async def _one(self, url: str, ch: A.Channel) -> List[str]:
        """Взять один URL, разобрать, вложить; вернуть ссылки, по которым идти дальше."""
        buf = self.pool.open(url=url)
        try:
            resp = await self.gw.fetch_into(url, buf)
            if resp.error:
                self.report.errors.append(f"{url}: {resp.error}")
                return []
            res = A.adapt(ch, buf.view(), url=url, content_type=resp.content_type)
            for d in res.documents:
                self._ingest(d)
            return res.follow
        except BudgetExceeded as e:
            self.report.errors.append(f"{url}: {e}")
            return []
        except Exception as e:                            # noqa: BLE001 — один сбой не валит прогон
            self.report.errors.append(f"{url}: {type(e).__name__}: {e}")
            return []
        finally:
            buf.wipe()

    async def run(self, channels: Sequence[A.Channel]) -> EphemeralReport:
        t0 = time.perf_counter()
        budget = self.max_follow_total
        try:
            async def channel(ch: A.Channel) -> None:
                nonlocal budget
                follow = await self._one(ch.url, ch)
                take = follow[: max(0, min(ch.max_follow, budget))]
                budget -= len(take)
                sub = A.Channel(name=ch.name, url="", kind=ch.follow_kind, lang=ch.lang)
                await asyncio.gather(*(self._one(u, sub) for u in take))
            await asyncio.gather(*(channel(c) for c in channels))
        finally:
            self.pool.evict_all()
        self.report.channels = len(channels)
        self.report.gateway = dict(self.gw.stats)
        self.report.pool = asdict(self.pool.stats)
        self.report.memory = self.memory.footprint()
        self.report.seconds = round(time.perf_counter() - t0, 3)
        return self.report


def _ts(published: Optional[str]) -> Optional[float]:
    if not published:
        return None
    from email.utils import parsedate_to_datetime
    from datetime import datetime
    for parse in (lambda s: parsedate_to_datetime(s).timestamp(),
                  lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()):
        try:
            return parse(published.strip())
        except Exception:                                 # noqa: BLE001
            continue
    m = re.search(r"(\d\d)\.(\d\d)\.(\d{4})", published)
    if m:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).timestamp()
    return None


def load_channels(path: Any) -> List[A.Channel]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return [A.Channel(**d) for d in data]


def main(argv: Optional[Sequence[str]] = None) -> int:
    from .gateway import AsyncGateway
    ap = argparse.ArgumentParser(description="Эфемерный приём открытых источников Атласа")
    ap.add_argument("--sources", required=True, help="JSON-список каналов")
    ap.add_argument("--out", help="папка для следа памяти (векторы+граф, без сырья)")
    ap.add_argument("--budget-mb", type=float, default=64.0)
    ap.add_argument("--min-interval", type=float, default=1.0, help="секунд между запросами к одному хосту")
    ap.add_argument("--proxy", help="один исходящий прокси (если сеть иначе не выпускает)")
    a = ap.parse_args(argv)

    async def go() -> EphemeralReport:
        async with AsyncGateway(min_interval=a.min_interval, proxy=a.proxy) as gw:
            pipe = EphemeralPipeline(gw, pool=EphemeralPool(int(a.budget_mb * 1024 * 1024)))
            rep = await pipe.run(load_channels(a.sources))
            if a.out:
                pipe.memory.save(a.out)
            return rep

    rep = asyncio.run(go())
    json.dump(rep.as_dict(), sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


__all__ = ["BudgetExceeded", "RawBuffer", "EphemeralPool", "PoolStats", "EphemeralPipeline",
           "EphemeralReport", "load_channels", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
