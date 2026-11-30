# -*- coding: utf-8 -*-
"""Адаптеры каналов: байты ответа → документы (заголовок, текст, дата, метаданные) + ссылки дальше.

ТЗ 12.11.2026, «Multi-Channel Public Adapters». Сеть здесь не нужна: адаптеру дают байты,
которые уже лежат в эфемерном буфере (:mod:`~iki.feeds.ephemeral_gc`), — поэтому всё
проверяется тестами без интернета.

Каналы (``Channel.kind``):

* ``rss`` — RSS 2.0 / Atom (новостные ленты, пресс-службы ведомств);
* ``sitemap`` — карта сайта: документов не даёт, даёт ссылки для обхода;
* ``api`` — публичный JSON API (``json_path`` указывает на список записей);
* ``html`` — одна публичная страница: очистка от меню/рекламы + метаданные (OpenGraph,
  ``article:published_time``, ``<time datetime>``, язык, канонический адрес, автор);
* ``registry`` — страница-реестр (лента законов, пресс-релизов): сама страница + ссылки на
  документы по шаблону ``follow_pattern`` (по умолчанию — только свой хост);
* ``pdf`` — PDF (документы, постановления): текст страниц и метаданные через PyMuPDF;
* ``auto`` — формат определяется по заголовку ответа и первым байтам.

Чего здесь нет: обхода логинов, капч и платного доступа. Канал — это то, что сайт отдаёт всем.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Union

from .fetch import extract_links, parse_feed, parse_json_records, parse_sitemap
from .processor import sanitize_html

Bytes = Union[bytes, bytearray, memoryview]


@dataclass
class Channel:
    name: str
    url: str
    kind: str = "auto"                 # rss | sitemap | api | html | registry | pdf | auto
    lang: str = ""
    json_path: Optional[str] = None
    text_fields: List[str] = field(default_factory=lambda: ["title", "text", "description", "body", "content",
                                                              "summary"])
    follow_items: bool = False         # rss: идти по ссылкам записей за полным текстом
    follow_pattern: Optional[str] = None
    same_host: bool = True             # registry/sitemap: только ссылки своего хоста
    max_follow: int = 20
    follow_kind: str = "auto"
    max_pdf_pages: int = 200


@dataclass
class Document:
    source: str
    url: str
    kind: str
    title: str
    text: str
    published: Optional[str] = None
    lang: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AdaptResult:
    documents: List[Document] = field(default_factory=list)
    follow: List[str] = field(default_factory=list)
    kind: str = ""


# ── определение формата и кодировки ─────────────────────────────────────────────

def sniff_kind(data: Bytes, content_type: str = "") -> str:
    ct = (content_type or "").lower()
    head = bytes(data[:512]).lstrip()
    if head.startswith(b"%PDF") or "pdf" in ct:
        return "pdf"
    if "json" in ct or head[:1] in (b"{", b"["):
        return "api"
    low = head.lower()
    if b"<urlset" in low or b"<sitemapindex" in low:
        return "sitemap"
    if b"<rss" in low or b"<feed" in low or b"<rdf:rdf" in low or "rss" in ct or "atom" in ct:
        return "rss"
    return "html"


_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)


def decode(data: Bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    enc = m.group(1) if m else None
    if not enc:
        m2 = _CHARSET.search(bytes(data[:4096]))
        enc = m2.group(1).decode("ascii", "ignore") if m2 else "utf-8"
    try:
        return bytes(data).decode(enc, errors="replace")
    except LookupError:
        return bytes(data).decode("utf-8", errors="replace")


# ── метаданные HTML ──────────────────────────────────────────────────────────────

class _Meta(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: Dict[str, str] = {}
        self.lang = ""
        self.canonical = ""
        self.times: List[str] = []
        self._in_title = False
        self.title = ""

    def handle_starttag(self, tag: str, attrs_list: List[Any]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs_list}
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"].split("-")[0].lower()
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "link" and "canonical" in a.get("rel", "").lower():
            self.canonical = a.get("href", "")
        elif tag == "time" and a.get("datetime"):
            self.times.append(a["datetime"])
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


_DATE_KEYS = ("article:published_time", "og:published_time", "datepublished", "pubdate", "publishdate",
              "dc.date", "dc.date.issued", "date", "article:modified_time")


def page_metadata(html: str, base_url: str = "") -> Dict[str, Any]:
    p = _Meta()
    try:
        p.feed(html)
        p.close()
    except Exception:                                     # noqa: BLE001 — битый HTML не валит разбор
        pass
    m = p.meta
    published = next((m[k] for k in _DATE_KEYS if m.get(k)), None) or (p.times[0] if p.times else None)
    return {
        "title": (m.get("og:title") or m.get("twitter:title") or p.title or "").strip(),
        "description": m.get("og:description") or m.get("description") or "",
        "published": published,
        "author": m.get("author") or m.get("article:author") or "",
        "site_name": m.get("og:site_name") or "",
        "lang": p.lang or (m.get("og:locale", "")[:2].lower()),
        "canonical": urllib.parse.urljoin(base_url, p.canonical) if p.canonical else "",
        "keywords": m.get("keywords") or m.get("news_keywords") or "",
    }


# ── PDF ─────────────────────────────────────────────────────────────────────────

def pdf_document(data: Bytes, *, source: str, url: str, max_pages: int = 200) -> Document:
    """Текст и метаданные PDF. Нужен PyMuPDF (``fitz``); без него — пустой документ с пометкой.
    Отсканированные PDF без текстового слоя дают пустой текст (OCR — отдельное решение)."""
    try:
        import fitz  # type: ignore
    except ImportError:
        return Document(source, url, "pdf", "", "", meta={"error": "PyMuPDF не установлен"})
    with fitz.open(stream=bytes(data), filetype="pdf") as pdf:
        pages = [pdf[i].get_text("text") for i in range(min(len(pdf), max_pages))]
        md = pdf.metadata or {}
        n = len(pdf)
    text = re.sub(r"[ \t]+", " ", "\n".join(pages)).strip()
    title = (md.get("title") or "").strip() or next((ln.strip() for ln in text.splitlines() if len(ln.strip()) > 8), "")
    pub = md.get("creationDate") or None
    if pub and pub.startswith("D:") and len(pub) >= 10:
        pub = f"{pub[2:6]}-{pub[6:8]}-{pub[8:10]}"
    return Document(source, url, "pdf", title[:300], text, pub,
                    meta={"pages": n, "pages_read": len(pages), "author": md.get("author", ""),
                          "producer": md.get("producer", ""), "no_text_layer": not text})


# ── ссылки ──────────────────────────────────────────────────────────────────────

def _filter_links(links: List[str], ch: Channel, base_url: str) -> List[str]:
    host = urllib.parse.urlparse(base_url or ch.url).netloc.lower()
    pat = re.compile(ch.follow_pattern) if ch.follow_pattern else None
    out, seen = [], set()
    for u in links:
        u = u.split("#", 1)[0]
        if u in seen or u == base_url:
            continue
        if ch.same_host and host and urllib.parse.urlparse(u).netloc.lower() != host:
            continue
        if pat and not pat.search(u):
            continue
        seen.add(u)
        out.append(u)
    return out


# ── главный вход ─────────────────────────────────────────────────────────────────

def adapt(ch: Channel, data: Bytes, *, url: str = "", content_type: str = "") -> AdaptResult:
    """Разобрать один ответ канала. ``data`` — байты из эфемерного буфера (не копируются
    без нужды; декодированные строки — см. честную границу в :mod:`ephemeral_gc`)."""
    url = url or ch.url
    kind = ch.kind if ch.kind != "auto" else sniff_kind(data, content_type)
    res = AdaptResult(kind=kind)

    if kind == "pdf":
        d = pdf_document(data, source=ch.name, url=url, max_pages=ch.max_pdf_pages)
        d.lang = ch.lang
        res.documents.append(d)
        return res

    text = decode(data, content_type)

    if kind == "rss":
        items = parse_feed(text, source=ch.name)
        for it in items:
            res.documents.append(Document(ch.name, it.link or url, "rss", it.title, it.summary, it.published, ch.lang))
        if ch.follow_items:
            res.follow = _filter_links([it.link for it in items if it.link], ch, url)
        return res

    if kind == "sitemap":
        res.follow = _filter_links(parse_sitemap(text), ch, url)
        return res

    if kind == "api":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return res
        for r in parse_json_records(obj, ch.json_path):
            title = str(r.get("title") or r.get("name") or r.get("headline") or "")
            body = " ".join(str(r[f]) for f in ch.text_fields if f in r and f != "title" and r[f])
            link = str(r.get("url") or r.get("link") or url)
            pub = r.get("published") or r.get("date") or r.get("pubDate") or r.get("created_at")
            res.documents.append(Document(ch.name, link, "api", title, body, str(pub) if pub else None, ch.lang,
                                          meta={k: v for k, v in r.items() if isinstance(v, (int, float))}))
        return res

    # html | registry
    md = page_metadata(text, url)
    clean = sanitize_html(text)
    body = clean.text or md["description"]
    res.documents.append(Document(ch.name, md["canonical"] or url, kind, md["title"] or clean.title, body,
                                  md["published"], ch.lang or md["lang"],
                                  meta={k: v for k, v in md.items() if v and k not in ("title", "published")}))
    if kind == "registry":
        res.follow = _filter_links(extract_links(text, url), ch, url)
    return res


__all__ = ["Channel", "Document", "AdaptResult", "sniff_kind", "decode", "page_metadata", "pdf_document",
           "adapt"]
