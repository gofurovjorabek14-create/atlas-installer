# -*- coding: utf-8 -*-
"""Вежливый загрузчик открытых источников и адаптеры форматов.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Атласу нужны открытые данные: ленты новостей (RSS/Atom),
карты сайтов, публичные API, законодательные реестры, публичные превью. Этот модуль их
читает — ВЕЖЛИВО.

ЧЕГО ЗДЕСЬ НЕТ НАМЕРЕННО (я отказался это писать, 11.11.2026). Нет ротации прокси и подмены
TLS-отпечатков и User-Agent ради обхода блокировок; нет обхода капч; нет headless-кластера
для сайтов, которые намеренно закрываются от ботов. Это уклонение от защиты, а не приём
открытых данных. Здесь — обратное:

* **robots.txt соблюдается.** :class:`Robots` читает правила хоста; закрытый путь не берётся.
* **Честное имя.** User-Agent называет Атласа и не выдаёт себя за браузер. Личные данные
  владельца в запрос не кладутся (правило платформы).
* **Темп ограничен.** На хост — минимальный интервал между запросами и экспоненциальная
  выдержка при 429/503; это забота о чужом сервере, а не способ его обойти.
* **Прокси — только для достижимости** (один адрес из настроек/окружения), не ротация.

Разбор форматов (``parse_*``) отделён от сети: ему дают текст, сеть не нужна — на этом же
держатся тесты (без сети). Headless-рендеринг JS-страниц потребовал бы тяжёлой зависимости
(Playwright) — это отдельное решение владельца; по умолчанию модуль читает то, что отдаётся
без JS: RSS, API, карты сайта, статический HTML.

Только стандартная библиотека.
"""

from __future__ import annotations

import gzip
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

USER_AGENT = "AtlasIkiBot/1.0 (+https://iki.local/bot; open-data research)"
MAX_BYTES = 8 * 1024 * 1024


def host_of(url: str) -> str:
    return urllib.parse.urlparse(url).netloc.lower()


def _strip_xml(text: str) -> str:
    return re.sub(r"<\?xml[^>]*\?>", "", text, count=1).strip()


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


# ── robots.txt ────────────────────────────────────────────────────────────────

class Robots:
    """Кэш правил robots.txt по хосту. ``allowed(url)`` — можно ли брать; ``delay(url)`` —
    требуемая задержка (Crawl-delay), если хост её задал."""

    def __init__(self, fetch_text: Optional[Callable[[str], Optional[str]]] = None, agent: str = USER_AGENT):
        self.agent = agent
        self._fetch = fetch_text
        self._cache: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}

    def _parser(self, url: str) -> Optional[urllib.robotparser.RobotFileParser]:
        parts = urllib.parse.urlparse(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._cache:
            rp = urllib.robotparser.RobotFileParser()
            try:
                text = self._fetch(host + "/robots.txt") if self._fetch else None
                if text is None:                          # сети нет или файла нет → хост не ограничивает
                    self._cache[host] = None
                else:
                    rp.parse(text.splitlines())
                    self._cache[host] = rp
            except Exception:                             # noqa: BLE001
                self._cache[host] = None
        return self._cache[host]

    def allowed(self, url: str) -> bool:
        rp = self._parser(url)
        return True if rp is None else rp.can_fetch(self.agent, url)

    def delay(self, url: str) -> float:
        rp = self._parser(url)
        if rp is None:
            return 0.0
        d = rp.crawl_delay(self.agent)
        return float(d) if d else 0.0

    def feed(self, host: str, robots_text: str) -> None:
        """Явно задать robots.txt хоста (для тестов и предзагрузки)."""
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(robots_text.splitlines())
        self._cache[host.rstrip("/")] = rp


# ── темп ──────────────────────────────────────────────────────────────────────

class RateLimiter:
    """Минимальный интервал между запросами к одному хосту и экспоненциальная выдержка."""

    def __init__(self, min_interval: float = 1.0, backoff_base: float = 2.0, max_backoff: float = 120.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.min_interval = min_interval
        self.backoff_base, self.max_backoff = backoff_base, max_backoff
        self._last: Dict[str, float] = {}
        self._fail: Dict[str, int] = {}
        self.clock, self.sleep = clock, sleep

    def wait(self, host: str, extra: float = 0.0) -> float:
        need = max(self.min_interval, extra)
        gap = self.clock() - self._last.get(host, -1e9)
        slept = 0.0
        if gap < need:
            slept = need - gap
            self.sleep(slept)
        self._last[host] = self.clock()
        return slept

    def penalty(self, host: str) -> float:
        n = self._fail.get(host, 0) + 1
        self._fail[host] = n
        return min(self.max_backoff, self.backoff_base ** n)

    def ok(self, host: str) -> None:
        self._fail.pop(host, None)


# ── загрузчик ───────────────────────────────────────────────────────────────

@dataclass
class Fetched:
    url: str
    status: int
    content_type: str
    text: Optional[str]
    bytes_len: int
    error: Optional[str] = None
    from_cache: bool = False


class PoliteFetcher:
    """Загружает URL, соблюдая robots.txt и темп. Сеть изолирована в :meth:`_open`
    (в тестах подменяется)."""

    def __init__(self, *, agent: str = USER_AGENT, min_interval: float = 1.0, timeout: float = 20.0,
                 proxy: Optional[str] = None, max_retries: int = 3,
                 opener: Optional[Callable[[urllib.request.Request, float], Any]] = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.agent = agent
        self.timeout = timeout
        self.max_retries = max_retries
        self.robots = Robots(self._get_text, agent)
        self.limiter = RateLimiter(min_interval, clock=clock, sleep=sleep)
        self._opener = opener
        if proxy:                                         # один прокси ради достижимости, не ротация
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            self._url_opener = urllib.request.build_opener(handler)
        else:
            self._url_opener = urllib.request.build_opener()
        self.stats = {"requests": 0, "blocked_by_robots": 0, "errors": 0, "bytes": 0}

    def _open(self, req: urllib.request.Request) -> Tuple[int, str, bytes]:
        if self._opener is not None:
            return self._opener(req, self.timeout)
        with self._url_opener.open(req, timeout=self.timeout) as r:   # noqa: S310 — только http/https из настроек
            raw = r.read(MAX_BYTES + 1)
            if req.full_url.endswith(".gz") or r.headers.get("Content-Encoding") == "gzip":
                try:
                    raw = gzip.decompress(raw)
                except OSError:
                    pass
            return r.status, r.headers.get("Content-Type", ""), raw

    def _get_text(self, url: str) -> Optional[str]:
        f = self.fetch(url, check_robots=False)
        return f.text

    def fetch(self, url: str, *, check_robots: bool = True) -> Fetched:
        if urllib.parse.urlparse(url).scheme not in ("http", "https"):
            return Fetched(url, 0, "", None, 0, error="схема не http(s)")
        if check_robots and not self.robots.allowed(url):
            self.stats["blocked_by_robots"] += 1
            return Fetched(url, 0, "", None, 0, error="закрыто robots.txt")
        host = host_of(url)
        last_err = ""
        for attempt in range(self.max_retries):
            self.limiter.wait(host, extra=self.robots.delay(url) if check_robots else 0.0)
            self.stats["requests"] += 1
            req = urllib.request.Request(url, headers={"User-Agent": self.agent,
                                                       "Accept": "text/html,application/xhtml+xml,"
                                                                 "application/xml,application/json;q=0.9,*/*;q=0.8"})
            try:
                status, ctype, raw = self._open(req)
            except urllib.error.HTTPError as e:
                status, last_err = e.code, f"HTTP {e.code}"
                if status in (429, 503) and attempt < self.max_retries - 1:
                    self.limiter.sleep(self.limiter.penalty(host))
                    continue
                self.stats["errors"] += 1
                return Fetched(url, status, "", None, 0, error=last_err)
            except Exception as e:                        # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
                if attempt < self.max_retries - 1:
                    self.limiter.sleep(self.limiter.penalty(host))
                    continue
                self.stats["errors"] += 1
                return Fetched(url, 0, "", None, 0, error=last_err)
            self.limiter.ok(host)
            if len(raw) > MAX_BYTES:
                return Fetched(url, status, ctype, None, len(raw), error="слишком большой ответ")
            self.stats["bytes"] += len(raw)
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else raw
            return Fetched(url, status, ctype, text, len(raw))
        self.stats["errors"] += 1
        return Fetched(url, 0, "", None, 0, error=last_err or "не удалось")


# ── адаптеры форматов (без сети) ──────────────────────────────────────────────

@dataclass
class FeedItem:
    title: str
    link: str
    published: Optional[str]
    summary: str = ""
    source: str = ""


def parse_feed(text: str, source: str = "") -> List[FeedItem]:
    """RSS 2.0 или Atom → список записей. Устойчив к пространствам имён."""
    try:
        root = ET.fromstring(_strip_xml(text))
    except ET.ParseError:
        return []
    items: List[FeedItem] = []
    nodes = [e for e in root.iter() if _localname(e.tag) in ("item", "entry")]
    for n in nodes:
        ch = {_localname(c.tag): c for c in n}
        title = (ch.get("title").text if ch.get("title") is not None else "") or ""
        link = ""
        if ch.get("link") is not None:
            link = ch["link"].get("href") or (ch["link"].text or "")
        link = link or (ch.get("id").text if ch.get("id") is not None else "") or ""
        pub = next((ch[k].text for k in ("pubdate", "published", "updated", "date") if ch.get(k) is not None), None)
        summ = next((ch[k].text for k in ("description", "summary", "content") if ch.get(k) is not None), "") or ""
        summ = re.sub(r"<[^>]+>", " ", summ)
        items.append(FeedItem(title.strip(), link.strip(), pub, re.sub(r"\s+", " ", summ).strip(), source))
    return items


def parse_sitemap(text: str) -> List[str]:
    """sitemap.xml или индекс карт сайта → список URL."""
    try:
        root = ET.fromstring(_strip_xml(text))
    except ET.ParseError:
        return []
    return [e.text.strip() for e in root.iter() if _localname(e.tag) == "loc" and e.text]


def parse_json_records(obj: Any, path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Публичный JSON API → список записей. ``path`` (``"data.items"``) указывает на список;
    без него берётся первый список словарей в ответе."""
    if path:
        for key in path.split("."):
            obj = obj.get(key, {}) if isinstance(obj, dict) else {}
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
        return [obj]
    return []


def extract_links(html_text: str, base_url: str = "") -> List[str]:
    """Ссылки <a href> из HTML, приведённые к абсолютным."""
    out, seen = [], set()
    for href in re.findall(r'<a\b[^>]*\bhref=["\']([^"\'#]+)', html_text, re.I):
        u = urllib.parse.urljoin(base_url, href.strip())
        if urllib.parse.urlparse(u).scheme in ("http", "https") and u not in seen:
            seen.add(u)
            out.append(u)
    return out


@dataclass
class Source:
    """Описание источника для оркестратора."""
    name: str
    url: str
    kind: str = "rss"                  # rss | sitemap | api | html
    lang: str = ""
    json_path: Optional[str] = None
    text_fields: List[str] = field(default_factory=lambda: ["title", "text", "description", "body", "content"])


__all__ = ["USER_AGENT", "host_of", "Robots", "RateLimiter", "Fetched", "PoliteFetcher", "FeedItem",
           "parse_feed", "parse_sitemap", "parse_json_records", "extract_links", "Source"]
