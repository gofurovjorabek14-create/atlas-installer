# -*- coding: utf-8 -*-
"""Живой приём (iki/feeds): эфемерная память, вежливый загрузчик, очистка/сущности/события,
корреляция, сквозной прогон. Без сети — адаптеры разбирают текст, загрузчик с подставным opener."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from iki.feeds import correlator as co
from iki.feeds import fetch as F
from iki.feeds import memory as mem
from iki.feeds import processor as proc
from iki.feeds.orchestrator import Orchestrator

DAY = 86400.0


# ── память и вложение ────────────────────────────────────────────────────────

def test_fold_and_embedding_cross_lingual():
    assert mem.fold("Тошкент") == mem.fold("Toshkent") == mem.fold("Toşkent") == "toshkent"
    assert mem.fold("O‘zbekiston") == mem.fold("Oʻzbekiston") == "ozbekiston"
    e = mem.Embedder(256)
    v = e.embed(["Тошкент", "Toshkent", "совсем другой текст про погоду"])
    assert v[0] @ v[1] == pytest.approx(1.0, abs=1e-6), "одно имя на двух письмах — один вектор"
    assert v[0] @ v[2] < 0.3
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0)


def test_chunking():
    assert mem.chunk("короткий") == ["короткий"]
    long = " ".join(f"Предложение номер {i} с некоторым содержанием." for i in range(80))
    ch = mem.chunk(long, size=300)
    assert len(ch) > 3 and all(len(c) <= 360 for c in ch)


def test_memory_dedup_graph_and_footprint():
    m = mem.SemanticMemory(dim=256)
    a = m.remember("Узбекистан и Казахстан подписали соглашение.", source="s1", url="u1",
                   entities=["UZB", "KAZ", "ОПЕК"], events=["экономика"], ts=1.0)
    assert len(a) == 1
    assert m.remember("Узбекистан и Казахстан подписали соглашение.", source="s1", url="u1",
                      entities=["UZB"], ts=1.0) == [], "дубль содержимого не удваивается"
    m.remember("Другая новость про Россию и Газпром.", source="s2", url="u2",
               entities=["RUS", "Газпром"], events=["экономика"], ts=2.0)
    assert ("KAZ", "UZB") in m.edges and m.edges[("KAZ", "UZB")]["weight"] == 1
    assert {n["id"] for n in m.graph_snapshot()["nodes"]} >= {"UZB", "KAZ", "RUS", "Газпром", "ОПЕК"}
    fp = m.footprint()
    assert fp["records"] == 2 and fp["raw_retained"] is False and fp["total_bytes"] > 0
    hit = m.search("соглашение Узбекистан Казахстан", k=1)
    assert hit and hit[0]["entities"] == ["KAZ", "UZB", "ОПЕК"] and hit[0]["score"] > 0.3


def test_memory_gc_ttl_and_cap():
    m = mem.SemanticMemory(dim=128, ttl_days=10, max_items=5)
    now = 1_000 * DAY
    for i in range(8):
        m.remember(f"новость {i} про Узбекистан", source="s", url=f"u{i}", entities=["UZB"], ts=now - i * DAY)
    assert m.footprint()["records"] == 5 and m.evicted == 3, "сверх предела вытеснены старые"
    assert len(m._vecs) == len(m.records) == 5
    m.remember("совсем старая", source="s", url="old", entities=["UZB"], ts=now - 40 * DAY)
    assert all(now - r.ts <= 10 * DAY for r in m.records), "просроченное по TTL не оседает"


def test_memory_purge_files_and_roundtrip(tmp_path):
    m = mem.SemanticMemory(dim=128)
    raw = tmp_path / "dump.html"
    raw.write_bytes(b"<html>sensitive raw payload</html>" * 100)
    n = m.purge_files([raw])
    assert n > 0 and not raw.exists(), "сырьё перезаписано и удалено"
    m.remember("Ташкент новость", source="s", url="u", entities=["UZB"], events=["настроение"], ts=5.0)
    m.save(tmp_path / "mem")
    assert not (tmp_path / "mem" / "records.jsonl").read_text(encoding="utf-8").count("payload")
    m2 = mem.SemanticMemory.load(tmp_path / "mem", dim=128)
    assert m2.footprint()["records"] == 1 and "UZB" in m2.nodes


# ── обработчик ───────────────────────────────────────────────────────────────

ARTICLE = """<html><head><title>Инфляция в Узбекистане — Новости</title></head><body>
<nav class="menu"><a href="/">Главная</a><a href="/sport">Спорт</a></nav>
<div class="ad-banner">Реклама: купите сейчас</div>
<article><h1>Центробанк сохранил ставку</h1>
<p>Центробанк Узбекистана сохранил ставку на фоне роста цен. Инфляция ускорилась.</p>
<p>Минфин заявил о поддержке бюджета и экспорта газа.</p></article>
<div class="comments"><div class="comment">Отличное решение 11.11.2026 08:30</div>
<div class="comment">Цены всё равно растут</div></div>
<script>tracker()</script><footer>© 2026</footer></body></html>"""


def test_sanitize_strips_boilerplate_keeps_article_and_comments():
    c = proc.sanitize_html(ARTICLE)
    assert "Центробанк" in c.text and "Минфин" in c.text
    assert "Реклама" not in c.text and "Спорт" not in c.text and "tracker" not in c.text
    assert len(c.comments) == 2 and c.comments[0]["time"] == "11.11.2026 08:30"
    assert "Центробанк сохранил ставку" in c.title or "Инфляция" in c.title


def test_language_entities_events_sentiment():
    assert proc.detect_lang("Центробанк сохранил ставку на фоне роста цен") == "ru"
    assert proc.detect_lang("The central bank kept the rate amid rising prices") == "en"
    assert proc.detect_lang("Markaziy bank stavkani saqlab qoldi va narxlar haqida") == "uz"
    e = proc.tag_entities("Узбекистан и Россия обсудили газопровод; участвовал Газпром и регион Самарканд.")
    assert "UZB" in e.countries and "RUS" in e.countries
    assert "Газпром" in e.orgs and "Самарканд" in e.regions and "газопровод" in e.infrastructure
    # то же по-английски находит те же страны
    assert set(proc.tag_entities("Uzbekistan and Russia discussed the pipeline").countries) >= {"UZB", "RUS"}
    assert proc.tag_events("Принят закон, вызвавший протест и обвал цен") == ["закон", "настроение", "экономика"]
    assert proc.sentiment("рост и успех и развитие") > 0 > proc.sentiment("кризис и обвал и санкции")


def test_process_end_to_end():
    s = proc.process(ARTICLE, source="gazeta", url="http://x/1", ts=100.0)
    assert s.lang == "ru" and "UZB" in s.entities.countries and "экономика" in s.events
    assert s.title and len(s.comments) == 2
    km = s.to_memory_kwargs()
    assert "UZB" in km["entities"] and km["source"] == "gazeta"


# ── загрузчик (без сети) ──────────────────────────────────────────────────────

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Лента</title>
<item><title>Новость один</title><link>http://site/1</link><pubDate>Tue, 11 Nov 2026 08:00:00 +0500</pubDate>
<description>Текст &lt;b&gt;первой&lt;/b&gt; новости про Узбекистан</description></item>
<item><title>Новость два</title><link>http://site/2</link><description>Вторая</description></item>
</channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Atom запись</title><link href="http://site/a"/><updated>2026-11-11T08:00:00Z</updated>
<summary>Краткое содержание</summary></entry></feed>"""


def test_feed_sitemap_json_link_parsers():
    items = F.parse_feed(RSS, "лента")
    assert [i.title for i in items] == ["Новость один", "Новость два"]
    assert items[0].link == "http://site/1" and "первой" in items[0].summary and "<b>" not in items[0].summary
    a = F.parse_feed(ATOM)
    assert a[0].link == "http://site/a" and a[0].published == "2026-11-11T08:00:00Z"
    sm = F.parse_sitemap("<urlset><url><loc>http://s/a</loc></url><url><loc>http://s/b</loc></url></urlset>")
    assert sm == ["http://s/a", "http://s/b"]
    recs = F.parse_json_records({"data": {"items": [{"id": 1, "t": "x"}, {"id": 2}]}}, "data.items")
    assert len(recs) == 2 and F.parse_json_records({"rows": [{"a": 1}]}) == [{"a": 1}]
    assert F.extract_links('<a href="/p?x=1">p</a><a href="http://o/z">z</a>', "http://h/") == \
        ["http://h/p?x=1", "http://o/z"]


def test_robots_blocks_disallowed_paths():
    r = F.Robots()
    r.feed("http://example.com", "User-agent: *\nDisallow: /private\nCrawl-delay: 2")
    assert r.allowed("http://example.com/public/a")
    assert not r.allowed("http://example.com/private/secret")
    assert r.delay("http://example.com/x") == 2.0


def test_rate_limiter_spaces_requests_and_backs_off():
    t = [0.0]
    slept = []
    rl = F.RateLimiter(min_interval=1.0, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    rl.wait("h")
    rl.wait("h")                                          # второй запрос ждёт интервал
    assert slept and abs(slept[-1] - 1.0) < 1e-9
    assert rl.penalty("h") == 2.0 and rl.penalty("h") == 4.0
    rl.ok("h")
    assert rl.penalty("h") == 2.0


def test_polite_fetcher_offline_retry_and_robots():
    t = [0.0]
    calls = {"n": 0}

    def opener(req, timeout):
        calls["n"] += 1
        if "robots" in req.full_url:
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, 404, "no robots", {}, None)
        if calls["n"] == 2:
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, None)
        return 200, "text/html", "<html><p>Ok про Казахстан</p></html>".encode("utf-8")

    f = F.PoliteFetcher(opener=opener, min_interval=0.0, clock=lambda: t[0],
                        sleep=lambda s: t.__setitem__(0, t[0] + s))
    got = f.fetch("http://site/page")
    assert got.status == 200 and "Казахстан" in got.text and f.stats["requests"] >= 2
    f.robots.feed("http://site", "User-agent: *\nDisallow: /secret")
    blocked = f.fetch("http://site/secret/x")
    assert blocked.error == "закрыто robots.txt" and f.stats["blocked_by_robots"] == 1


# ── корреляция ────────────────────────────────────────────────────────────────

def test_signal_matrix_detects_spike_and_features():
    sm = co.SignalMatrix()
    base = 1000 * DAY
    for d in range(45):                                   # ровный фон инцидентов в РФ
        if d % 3 == 0:
            sm.add(entities=["RUS"], events=["инцидент"], ts=base + d * DAY, sentiment=-0.2)
    for d in range(45, 48):                               # всплеск в последние дни
        for _ in range(6):
            sm.add(entities=["RUS"], events=["инцидент"], ts=base + d * DAY, sentiment=-0.5)
    a = sm.anomaly("RUS", "инцидент", recent=3, baseline=45)
    assert a["spike"] and a["z"] > 3
    quiet = sm.anomaly("RUS", "экономика", recent=3, baseline=45)
    assert not quiet["spike"]
    sp = sm.spikes()
    assert sp and sp[0]["country"] == "RUS" and sp[0]["event"] == "инцидент"
    feats = sm.features("RUS")
    assert feats["инцидент"]["intensity"] > 0 and feats["инцидент"]["tone"] < 0


def test_correlator_from_memory():
    m = mem.SemanticMemory(dim=128)
    for i in range(4):
        m.remember(f"инцидент {i} в России", source="s", url=f"u{i}", entities=["RUS"],
                   events=["инцидент"], ts=1000 * DAY + i * 3600)
    c = co.Correlator().from_memory(m)
    assert c.matrix.countries() == ["RUS"] and c.matrix.summary()["cells"] >= 1


# ── сквозной прогон ───────────────────────────────────────────────────────────

def test_orchestrator_offline_is_ephemeral(tmp_path):
    (tmp_path / "a.html").write_text(ARTICLE, encoding="utf-8")
    (tmp_path / "b.rss").write_text(RSS, encoding="utf-8")
    (tmp_path / "c.json").write_text(json.dumps([{"title": "Казахстан поднял ставку", "url": "http://k/1"},
                                                 {"title": "Россия и газопровод", "url": "http://r/1"}]),
                                     encoding="utf-8")
    orch = Orchestrator(memory=mem.SemanticMemory(dim=256))
    rep = orch.run_offline(tmp_path, purge_after=True)
    assert rep.sources == 3 and rep.records > 0 and not rep.errors
    assert not any(p.exists() for p in tmp_path.iterdir()), "сырьё стёрто после обработки"
    snap = orch.snapshot()
    assert snap["footprint"]["raw_retained"] is False and snap["footprint"]["records"] == rep.records
    ids = {n["id"] for n in snap["graph"]["nodes"]}
    assert "UZB" in ids and "KAZ" in ids
    hit = orch.memory.search("ставка инфляция", k=1)
    assert hit and hit[0]["score"] > 0.2
