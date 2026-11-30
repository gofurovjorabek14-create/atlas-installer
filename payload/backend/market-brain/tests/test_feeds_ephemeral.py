# -*- coding: utf-8 -*-
"""Тесты ТЗ 12.11.2026: асинхронный шлюз, адаптеры, показатели, эфемерные буферы. Без сети."""

import asyncio
import time

import pytest

httpx = pytest.importorskip("httpx")

from iki.feeds import adapters as A
from iki.feeds.ephemeral_gc import BudgetExceeded, EphemeralPipeline, EphemeralPool
from iki.feeds.fetch import USER_AGENT
from iki.feeds.gateway import AsyncGateway
from iki.feeds.processor import extract_metrics

ARTICLE = """<html lang="ru"><head><title>t</title>
<meta property="og:title" content="Инфляция в Узбекистане замедлилась">
<meta property="article:published_time" content="2026-11-10T09:00:00+05:00">
<meta name="description" content="Кратко">
<link rel="canonical" href="/a1"></head><body><nav>Меню Главная</nav>
<article><p>Годовая инфляция в Узбекистане замедлилась до 9,8% в октябре 2026 года.</p>
<p>Экспорт золота составил $2,4 млрд, Центробанк сохранил ставку 13,5 процента.</p></article>
<footer>© сайт</footer></body></html>"""

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>N</title>
<item><title>Инфляция замедлилась</title><link>https://news.example/a1</link>
<pubDate>Tue, 10 Nov 2026 09:00:00 +0500</pubDate><description>ЦБ: инфляция 9,8%</description></item>
<item><title>Закрытая</title><link>https://news.example/private/x</link><description>-</description></item>
</channel></rss>"""

REGISTRY = """<html><body><h1>Постановления</h1>
<a href="/doc/1.pdf">Постановление №1</a> <a href="https://other.example/x">чужой</a>
<a href="/about">О нас</a></body></html>"""


def _pdf_bytes() -> bytes:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Resolution No. 1 on budget", fontsize=12)
    page.insert_text((72, 100), "GDP growth reached 6.5 percent, exports 1.2 billion USD.", fontsize=11)
    doc.set_metadata({"title": "Resolution No. 1", "creationDate": "D:20261105120000"})
    data = doc.tobytes()
    doc.close()
    return data


def _handler(seen: dict):
    pdf = _pdf_bytes()
    counters = {"slow": 0}

    def h(req: "httpx.Request") -> "httpx.Response":
        seen.setdefault("ua", set()).add(req.headers.get("user-agent"))
        seen.setdefault("times", {}).setdefault(req.url.host, []).append(time.monotonic())
        u = str(req.url)
        if u == "https://news.example/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        if u.endswith("/robots.txt"):
            return httpx.Response(404)
        if u == "https://news.example/rss":
            return httpx.Response(200, text=RSS, headers={"content-type": "application/rss+xml"})
        if u == "https://news.example/a1":
            return httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html; charset=utf-8"})
        if u == "https://gov.example/laws":
            return httpx.Response(200, text=REGISTRY, headers={"content-type": "text/html"})
        if u == "https://gov.example/doc/1.pdf":
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        if u == "https://slow.example/x":
            counters["slow"] += 1
            if counters["slow"] == 1:
                return httpx.Response(429, headers={"retry-after": "0"})
            return httpx.Response(200, text="<html><body><p>ok после паузы</p></body></html>")
        if u.startswith("https://deny.example/"):
            return httpx.Response(403)
        if u == "https://big.example/x":
            return httpx.Response(200, content=b"x" * 5000)
        return httpx.Response(404)
    return h


def _gw(seen, **kw):
    return AsyncGateway(transport=httpx.MockTransport(_handler(seen)), min_interval=kw.pop("min_interval", 0.0),
                        backoff_base=0.0, **kw)


# ── показатели ──────────────────────────────────────────────────────────────────

def test_metrics_ru_en_uz():
    ms = extract_metrics("Годовая инфляция замедлилась до 9,8%. Экспорт золота составил $2,4 млрд. В 2026 году.")
    d = {(m.indicator, m.unit): m.value for m in ms}
    assert d[("инфляция", "%")] == pytest.approx(9.8)
    assert d[("экспорт", "USD")] == pytest.approx(2.4e9)
    assert all(m.value != 2026 for m in ms)                        # голый год не показатель
    en = extract_metrics("GDP grew 6.5 percent; remittances reached 1,250 million dollars")
    assert ("ВВП", "%", 6.5) in [(m.indicator, m.unit, m.value) for m in en]
    assert any(m.indicator == "переводы" and m.value == pytest.approx(1.25e9) for m in en)
    uz = extract_metrics("Inflyatsiya 9,8 foiz, eksport 3 mlrd dollar")
    assert {(m.indicator, m.unit) for m in uz} >= {("инфляция", "%"), ("экспорт", "USD")}


# ── адаптеры ────────────────────────────────────────────────────────────────────

def test_page_metadata_and_sniff():
    md = A.page_metadata(ARTICLE, "https://news.example/a1?utm=1")
    assert md["title"].startswith("Инфляция") and md["published"].startswith("2026-11-10")
    assert md["lang"] == "ru" and md["canonical"] == "https://news.example/a1"
    assert A.sniff_kind(RSS.encode()) == "rss"
    assert A.sniff_kind(b"%PDF-1.7 ...") == "pdf"
    assert A.sniff_kind(b'{"items": []}') == "api"
    res = A.adapt(A.Channel("n", "https://news.example/a1"), ARTICLE.encode())
    doc = res.documents[0]
    assert "Меню" not in doc.text and "9,8%" in doc.text


def test_registry_follow_and_pdf():
    ch = A.Channel("gov", "https://gov.example/laws", kind="registry", follow_pattern=r"\.pdf$")
    res = A.adapt(ch, REGISTRY.encode(), url=ch.url)
    assert res.follow == ["https://gov.example/doc/1.pdf"]            # чужой хост и /about отсеяны
    pdf = A.adapt(A.Channel("gov", ""), _pdf_bytes(), url="https://gov.example/doc/1.pdf")
    d = pdf.documents[0]
    assert pdf.kind == "pdf" and d.title == "Resolution No. 1" and d.published == "2026-11-05"
    assert "6.5 percent" in d.text


def test_api_records():
    ch = A.Channel("api", "https://x", kind="api", json_path="data.items")
    raw = b'{"data":{"items":[{"title":"A","text":"budget deficit 3.1%","date":"2026-11-01","n":5}]}}'
    d = A.adapt(ch, raw).documents[0]
    assert d.title == "A" and "3.1%" in d.text and d.meta["n"] == 5


# ── эфемерные буферы ────────────────────────────────────────────────────────────

def test_rawbuffer_zeroes_in_place_and_on_growth():
    pool = EphemeralPool(1 << 20)
    b = pool.open()
    b.write(b"SECRET" * 1000)                                     # 6000 байт → ёмкость 6000
    old = b._buf                                                  # прежний блок до роста
    b.write(b"Z" * 10000)                                         # рост: старый блок обязан обнулиться
    assert not any(old)
    current = b._buf
    assert bytes(b.view()[:6]) == b"SECRET"
    n = b.wipe()
    assert n == len(current) and not any(current)                 # обнулено на месте и проверено
    assert pool.live == 0 and pool.stats.live_bytes == 0
    assert pool.stats.wiped_bytes == pool.stats.allocated_bytes
    with pytest.raises(ValueError):
        b.view()


def test_pool_budget_rejects_without_disk():
    pool = EphemeralPool(4096)
    b = pool.open()
    with pytest.raises(BudgetExceeded):
        b.write(b"x" * 5000)
    assert pool.stats.rejected_over_budget == 1 and pool.stats.disk_writes == 0
    assert pool.evict_all() >= 0 and pool.live == 0


# ── шлюз ────────────────────────────────────────────────────────────────────────

def test_gateway_robots_ua_retry_deny_limit():
    seen: dict = {}

    async def go():
        pool = EphemeralPool()
        async with _gw(seen, max_bytes=4000, block_after=2) as gw:
            out = {}
            for u in ["https://news.example/private/x", "https://slow.example/x", "https://deny.example/1",
                      "https://deny.example/2", "https://deny.example/3", "https://big.example/x", "ftp://x/y"]:
                with pool.open() as b:
                    out[u] = await gw.fetch_into(u, b)
            return gw, out, pool

    gw, out, pool = asyncio.run(go())
    assert out["https://news.example/private/x"].error == "закрыто robots.txt"
    slow = out["https://slow.example/x"]
    assert slow.error is None and slow.status == 200 and slow.attempts == 2
    assert "не обходим" in out["https://deny.example/2"].error
    assert out["https://deny.example/3"].error.startswith("хост выключен")   # третий раз даже не просим
    assert "лимит" in out["https://big.example/x"].error
    assert out["ftp://x/y"].error.startswith("схема")
    assert seen["ua"] == {USER_AGENT}                              # одно честное имя, без ротации
    assert "https://deny.example" in gw.stats["hosts_disabled"]
    assert len(seen["times"]["deny.example"]) == 3                 # robots + два отказа, не больше
    assert pool.live == 0


def test_gateway_paces_one_host():
    seen: dict = {}

    async def go():
        pool = EphemeralPool()
        async with _gw(seen, min_interval=0.05, concurrency=8) as gw:
            async def one(u):
                with pool.open() as b:
                    return await gw.fetch_into(u, b)
            await asyncio.gather(*(one("https://news.example/a1") for _ in range(4)))

    asyncio.run(go())
    t = seen["times"]["news.example"][1:]                          # без robots.txt
    gaps = [b - a for a, b in zip(t, t[1:])]
    assert len(t) == 4 and min(gaps) >= 0.045


# ── сквозной проход ─────────────────────────────────────────────────────────────

def test_pipeline_end_to_end_leaves_no_raw():
    seen: dict = {}
    channels = [
        A.Channel("news", "https://news.example/rss", kind="rss", follow_items=True),
        A.Channel("gov", "https://gov.example/laws", kind="registry", follow_pattern=r"\.pdf$"),
        A.Channel("deny", "https://deny.example/", kind="html"),
    ]

    async def go():
        async with _gw(seen) as gw:
            pipe = EphemeralPipeline(gw, pool=EphemeralPool(8 << 20))
            return pipe, await pipe.run(channels)

    pipe, rep = asyncio.run(go())
    assert rep.documents >= 4 and rep.records >= 4                   # 2 из RSS + статья + реестр + PDF
    assert rep.metrics >= 3
    inds = {m["indicator"] for m in rep.sample_metrics}
    assert {"инфляция", "ВВП"} <= inds
    assert rep.gateway["blocked_by_robots"] == 1                     # /private/x из RSS не взят
    assert any("deny.example" in e for e in rep.errors)
    p = rep.pool
    assert p["live_bytes"] == 0 and p["wiped_bytes"] == p["allocated_bytes"] > 0 and p["disk_writes"] == 0
    assert pipe.pool.live == 0
    assert rep.memory["raw_retained"] is False
    hits = pipe.memory.search("инфляция Узбекистан", k=3)
    assert hits and any("UZB" in h["entities"] for h in hits)      # статья с Узбекистаном — среди найденных
