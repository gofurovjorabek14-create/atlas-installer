# -*- coding: utf-8 -*-
"""Асинхронный шлюз приёма открытых данных Атласа (httpx).

ТЗ 12.11.2026, «Distributed Public Ingestion Gateway». Что сделано:

* **async** — много источников параллельно (``concurrency`` на весь шлюз), без потоков;
* **тайм-ауты** — на соединение и чтение; лимит размера ответа (``max_bytes``) при потоковом
  чтении — большой ответ обрывается, а не грузится целиком;
* **повторы с экспоненциальной выдержкой** при 429/502/503/504 и сетевых сбоях, с уважением к
  ``Retry-After`` и небольшим разбросом (jitter), чтобы повторы не били в одну секунду;
* **темп на хост** — не чаще ``min_interval`` (и не чаще ``Crawl-delay`` из robots.txt), по
  одному запросу к хосту одновременно: «пропускная способность» достигается широтой по
  многим источникам, а не давлением на один;
* **robots.txt** — читается один раз на хост, закрытые пути не берутся;
* **ответ пишется прямо в эфемерный буфер** (:class:`~iki.feeds.ephemeral_gc.RawBuffer`) —
  сырьё не попадает на диск.

Чего здесь нет — НАМЕРЕННО (как и в :mod:`~iki.feeds.fetch`, решение 11.11.2026):

* **ротации User-Agent** — шлюз всегда называет себя Атласом и не выдаёт себя за браузер;
* **пула ротируемых прокси** — смена IP, чтобы сайт не видел, что запросы от одного
  клиента, — это обход ограничений сайта, а не балансировка. Поддержан ОДИН исходящий
  прокси (корпоративный шлюз, если сеть иначе не выпускает), плюс обычные HTTPS_PROXY;
* **обхода отказа** — на 401/403 шлюз не пробует «по-другому»: после ``block_after`` отказов
  хост выключается до конца прогона и попадает в отчёт. Нужен доступ — его просят у владельца
  данных (API-ключ, договор), ключ передаётся честно через ``headers`` шлюза.

Узкое место «localized network bottleneck» решается так: параллелизм по хостам, HTTP keep-alive,
потоковое чтение и, если надо больше, — несколько экземпляров шлюза на разных машинах Iki
со своими честными адресами, каждый со своим списком источников.
"""

from __future__ import annotations

import asyncio
import email.utils
import random
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .fetch import USER_AGENT, Robots

MAX_BYTES = 16 * 1024 * 1024
RETRY_STATUS = {429, 502, 503, 504}
DENY_STATUS = {401, 403}


@dataclass
class GatewayResponse:
    url: str
    status: int = 0
    content_type: str = ""
    bytes_len: int = 0
    attempts: int = 0
    error: Optional[str] = None
    final_url: str = ""


@dataclass
class _Host:
    sem: asyncio.Semaphore
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last: float = -1e9
    fails: int = 0
    denials: int = 0
    blocked: bool = False


class AsyncGateway:
    """Асинхронный вежливый загрузчик. Использовать как ``async with AsyncGateway() as gw``."""

    def __init__(self, *, agent: str = USER_AGENT, min_interval: float = 1.0, concurrency: int = 8,
                 per_host: int = 1, timeout: float = 20.0, connect_timeout: float = 10.0, max_retries: int = 3,
                 backoff_base: float = 1.0, max_backoff: float = 120.0, max_bytes: int = MAX_BYTES,
                 proxy: Optional[str] = None, respect_robots: bool = True, block_after: int = 2,
                 headers: Optional[Dict[str, str]] = None, transport: Any = None,
                 sleep: Callable[[float], Any] = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                 rng: Optional[random.Random] = None):
        self.agent = agent
        self.min_interval = min_interval
        self.per_host = max(1, per_host)
        self.timeout, self.connect_timeout = timeout, connect_timeout
        self.max_retries = max(1, max_retries)
        self.backoff_base, self.max_backoff = backoff_base, max_backoff
        self.max_bytes = max_bytes
        self.proxy = proxy
        self.respect_robots = respect_robots
        self.block_after = block_after
        self.extra_headers = dict(headers or {})
        self._transport = transport
        self._sleep, self._clock = sleep, clock
        self._rng = rng or random.Random()
        self._global = asyncio.Semaphore(max(1, concurrency))
        self._hosts: Dict[str, _Host] = {}
        self._robots = Robots(None, agent)
        self._robots_lock: Dict[str, asyncio.Lock] = {}
        self._client: Any = None
        self.stats: Dict[str, Any] = {"requests": 0, "ok": 0, "retries": 0, "errors": 0, "bytes": 0,
                                      "blocked_by_robots": 0, "denied": 0, "hosts_disabled": [],
                                      "slept_seconds": 0.0}

    # — жизненный цикл —
    async def __aenter__(self) -> "AsyncGateway":
        import httpx
        kw: Dict[str, Any] = dict(
            headers={"User-Agent": self.agent,
                     "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml,"
                               "application/atom+xml,application/json,application/pdf;q=0.9,*/*;q=0.5",
                     **self.extra_headers},
            timeout=httpx.Timeout(self.timeout, connect=self.connect_timeout),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
        )
        if self._transport is not None:
            kw["transport"] = self._transport
        elif self.proxy:                                  # один прокси ради достижимости, не ротация
            kw["proxy"] = self.proxy
        self._client = httpx.AsyncClient(**kw)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # — служебное —
    def _host(self, origin: str) -> _Host:
        h = self._hosts.get(origin)
        if h is None:
            h = self._hosts[origin] = _Host(asyncio.Semaphore(self.per_host))
        return h

    async def _nap(self, sec: float) -> None:
        if sec > 0:
            self.stats["slept_seconds"] += sec
            await self._sleep(sec)

    async def _pace(self, h: _Host, extra: float) -> None:
        async with h.lock:
            need = max(self.min_interval, extra)
            gap = self._clock() - h.last
            if gap < need:
                await self._nap(need - gap)
            h.last = self._clock()

    def _backoff(self, h: _Host, retry_after: Optional[str]) -> float:
        h.fails += 1
        if retry_after:
            ra = retry_after.strip()
            try:
                return min(self.max_backoff, max(0.0, float(ra)))
            except ValueError:
                try:
                    dt = email.utils.parsedate_to_datetime(ra)
                    return min(self.max_backoff, max(0.0, dt.timestamp() - time.time()))
                except (TypeError, ValueError):
                    pass
        base = min(self.max_backoff, self.backoff_base * (2 ** (h.fails - 1)))
        return base + self._rng.uniform(0, 0.25 * base)

    async def _robots_ok(self, url: str) -> tuple:
        """(можно ли брать, Crawl-delay). robots.txt читается один раз на хост."""
        if not self.respect_robots:
            return True, 0.0
        p = urllib.parse.urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        lock = self._robots_lock.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._robots._cache:
                text = None
                try:
                    r = await self._client.get(origin + "/robots.txt")
                    self.stats["requests"] += 1
                    if r.status_code == 200 and len(r.content) < 512 * 1024:
                        text = r.text
                except Exception:                         # noqa: BLE001 — нет robots → хост не ограничивает
                    text = None
                if text is None:
                    self._robots._cache[origin] = None
                else:
                    self._robots.feed(origin, text)
        return self._robots.allowed(url), self._robots.delay(url)

    # — главное —
    async def fetch_into(self, url: str, buf: Any) -> GatewayResponse:
        """Скачать ``url`` прямо в эфемерный буфер ``buf`` (у него ``write``/``reset``/``reserve``)."""
        if self._client is None:
            raise RuntimeError("шлюз не открыт: используйте async with AsyncGateway()")
        resp = GatewayResponse(url)
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc:
            resp.error = "схема не http(s)"
            return resp
        origin = f"{p.scheme}://{p.netloc}".lower()
        h = self._host(origin)
        if h.blocked:
            resp.error = "хост выключен после отказов доступа"
            return resp
        allowed, crawl_delay = await self._robots_ok(url)
        if not allowed:
            self.stats["blocked_by_robots"] += 1
            resp.error = "закрыто robots.txt"
            return resp

        async with self._global, h.sem:
            for attempt in range(1, self.max_retries + 1):
                resp.attempts = attempt
                await self._pace(h, crawl_delay)
                self.stats["requests"] += 1
                try:
                    async with self._client.stream("GET", url) as r:
                        resp.status = r.status_code
                        resp.content_type = r.headers.get("content-type", "")
                        resp.final_url = str(r.url)
                        if r.status_code in RETRY_STATUS:
                            if attempt < self.max_retries:
                                self.stats["retries"] += 1
                                await self._nap(self._backoff(h, r.headers.get("retry-after")))
                                continue
                            resp.error = f"HTTP {r.status_code}"
                            break
                        if r.status_code in DENY_STATUS:
                            h.denials += 1
                            self.stats["denied"] += 1
                            if h.denials >= self.block_after:
                                h.blocked = True
                                self.stats["hosts_disabled"].append(origin)
                            resp.error = f"HTTP {r.status_code}: доступ не дан — не обходим"
                            break
                        if r.status_code >= 400:
                            resp.error = f"HTTP {r.status_code}"
                            break
                        cl = r.headers.get("content-length")
                        if cl and cl.isdigit():
                            if int(cl) > self.max_bytes:
                                resp.error = f"ответ {cl} байт больше лимита {self.max_bytes}"
                                break
                            buf.reserve(int(cl))
                        n = 0
                        async for chunk in r.aiter_bytes():
                            n += len(chunk)
                            if n > self.max_bytes:
                                resp.error = f"ответ больше лимита {self.max_bytes}"
                                break
                            buf.write(chunk)
                        if resp.error:
                            buf.reset()
                            break
                        resp.bytes_len = n
                        h.fails = 0
                        self.stats["ok"] += 1
                        self.stats["bytes"] += n
                        return resp
                except MemoryError:                       # бюджет RAM исчерпан — без повторов
                    buf.reset()
                    raise
                except Exception as e:                    # noqa: BLE001 — сеть: обрыв, тайм-аут
                    buf.reset()
                    resp.error = f"{type(e).__name__}: {e}"
                    if attempt < self.max_retries:
                        self.stats["retries"] += 1
                        await self._nap(self._backoff(h, None))
                        continue
                    break
        self.stats["errors"] += 1
        return resp

    def host_report(self) -> List[Dict[str, Any]]:
        return [{"host": k, "fails": v.fails, "denials": v.denials, "disabled": v.blocked}
                for k, v in sorted(self._hosts.items())]


__all__ = ["AsyncGateway", "GatewayResponse", "MAX_BYTES"]
