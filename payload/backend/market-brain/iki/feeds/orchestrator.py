# -*- coding: utf-8 -*-
"""Сквозной прогон: источники → очистка → сущности → эфемерная память → корреляция.

ЗАЧЕМ (ТЗ владельца 11.11.2026, «ingestion_orchestrator»). Один runner связывает живой
поток открытых данных (и авторизованных баз) с ядром Атласа: он читает источники вежливо,
чистит и размечает, кладёт в память только сжатый след, стирает сырьё и обновляет
сигнальную матрицу.

ЖИЗНЕННЫЙ ЦИКЛ. Сырьё (HTML/JSON/тексты) живёт только в оперативной памяти процесса на
время обработки; на диск по умолчанию не пишется, а если площадка нужна — стирается.
Остаются векторы, граф и сигнальная матрица.

Запуск::

    python -m iki.feeds.orchestrator --offline <папка с сырьём>   # без сети, из файлов
    python -m iki.feeds.orchestrator --sources sources.json       # вежливый сбор из сети
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import fetch as F
from . import processor as proc
from .correlator import Correlator
from .memory import SemanticMemory


@dataclass
class RunReport:
    sources: int = 0
    items: int = 0
    signals: int = 0
    records: int = 0
    skipped: int = 0
    errors: List[Dict[str, str]] = field(default_factory=list)
    seconds: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {"sources": self.sources, "items": self.items, "signals": self.signals,
                "records": self.records, "skipped": self.skipped, "errors": self.errors,
                "seconds": round(self.seconds, 2)}


class Orchestrator:
    """Связывает загрузчик, обработчик, память и корреляцию. Сеть — только через ``fetcher``;
    без него (офлайн) работает с уже готовым сырьём."""

    def __init__(self, *, memory: Optional[SemanticMemory] = None, fetcher: Optional[F.PoliteFetcher] = None,
                 correlator: Optional[Correlator] = None):
        self.memory = memory or SemanticMemory()
        self.fetcher = fetcher
        self.correlator = correlator or Correlator()
        self.report = RunReport()

    # — один сырой документ → память + корреляция —
    def handle(self, raw: str, *, source: str, url: str = "", published: Optional[str] = None,
               ts: Optional[float] = None, is_html: bool = True) -> int:
        try:
            sig = proc.process(raw, source=source, url=url, published=published, ts=ts, is_html=is_html)
        except Exception as e:                            # noqa: BLE001 — один документ не роняет прогон
            self.report.errors.append({"url": url or source, "error": f"{type(e).__name__}: {e}"})
            return 0
        self.report.signals += 1
        self.correlator.ingest_signal(sig)
        n = len(self.memory.remember(sig.text or sig.title, **sig.to_memory_kwargs()))
        self.report.records += n
        return n

    # — источник из сети (вежливо) —
    def _ts(self, published: Optional[str]) -> float:
        return time.time()

    def run_source(self, src: F.Source) -> None:
        if self.fetcher is None:
            raise RuntimeError("для сбора из сети нужен fetcher; для офлайна — run_offline")
        self.report.sources += 1
        top = self.fetcher.fetch(src.url)
        if top.error or not top.text:
            self.report.errors.append({"url": src.url, "error": top.error or "пусто"})
            return
        if src.kind in ("rss", "sitemap"):
            items = (F.parse_feed(top.text, src.name) if src.kind == "rss"
                     else [F.FeedItem("", u, None, "", src.name) for u in F.parse_sitemap(top.text)])
            for it in items:
                self.report.items += 1
                if src.kind == "rss" and (it.summary or it.title):
                    self.handle(f"{it.title}\n{it.summary}", source=src.name, url=it.link,
                                published=it.published, ts=self._ts(it.published), is_html=False)
                elif it.link:
                    page = self.fetcher.fetch(it.link)
                    if page.text:
                        self.handle(page.text, source=src.name, url=it.link, is_html=True)
                    else:
                        self.report.skipped += 1
        elif src.kind == "api":
            for rec in F.parse_json_records(json.loads(top.text), src.json_path):
                self.report.items += 1
                text = " ".join(str(rec[k]) for k in src.text_fields if rec.get(k))
                self.handle(text or json.dumps(rec, ensure_ascii=False), source=src.name,
                            url=str(rec.get("url") or rec.get("link") or src.url), is_html=False)
        else:                                             # html
            self.report.items += 1
            self.handle(top.text, source=src.name, url=src.url, is_html=True)

    def run(self, sources: Sequence[F.Source]) -> RunReport:
        t0 = time.time()
        for src in sources:
            try:
                self.run_source(src)
            except Exception as e:                        # noqa: BLE001
                self.report.errors.append({"url": src.url, "error": f"{type(e).__name__}: {e}"})
        self.report.seconds = time.time() - t0
        return self.report

    # — офлайн: сырьё из папки (без сети), эфемерно —
    def run_offline(self, folder: Any, *, purge_after: bool = False) -> RunReport:
        """Прочитать готовые файлы сырья (.html/.xml/.rss/.json/.txt) и обработать. При
        ``purge_after`` исходные файлы надёжно стираются (демонстрация эфемерности)."""
        t0 = time.time()
        files = sorted(p for p in Path(folder).rglob("*") if p.is_file() and not p.name.startswith("."))
        for p in files:
            self.report.sources += 1
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace")   # utf-8-sig снимает BOM
            except OSError as e:
                self.report.errors.append({"url": str(p), "error": str(e)})
                continue
            ext = p.suffix.lower()
            if ext in (".rss", ".atom") or (ext == ".xml" and "<rss" in text[:200].lower() or "<feed" in text[:200].lower()):
                for it in F.parse_feed(text, p.stem):
                    self.report.items += 1
                    self.handle(f"{it.title}\n{it.summary}", source=p.stem, url=it.link,
                                published=it.published, ts=time.time(), is_html=False)
            elif ext == ".json":
                for rec in F.parse_json_records(json.loads(text)):
                    self.report.items += 1
                    self.handle(" ".join(str(v) for v in rec.values() if isinstance(v, str)),
                                source=p.stem, url=str(rec.get("url", p.name)), is_html=False)
            else:
                self.report.items += 1
                self.handle(text, source=p.stem, url=p.name, is_html=ext in (".html", ".htm", ""))
        if purge_after:
            self.memory.purge_files(files)
        self.report.seconds = time.time() - t0
        return self.report

    def snapshot(self) -> Dict[str, Any]:
        return {"run": self.report.as_dict(), "footprint": self.memory.footprint(),
                "correlation": self.correlator.report(), "graph": self.memory.graph_snapshot()}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator", description="Сквозной приём живых данных (эфемерно)")
    ap.add_argument("--offline", help="папка с готовым сырьём (без сети)")
    ap.add_argument("--sources", help="JSON-список источников [{name,url,kind,...}]")
    ap.add_argument("--out", help="куда записать снимок результата")
    ap.add_argument("--purge", action="store_true", help="стереть исходные файлы после обработки (офлайн)")
    a = ap.parse_args(argv)
    orch = Orchestrator()
    if a.offline:
        orch.run_offline(a.offline, purge_after=a.purge)
    elif a.sources:
        src = [F.Source(**s) for s in json.loads(Path(a.sources).read_text(encoding="utf-8"))]
        orch.fetcher = F.PoliteFetcher()
        orch.run(src)
    else:
        ap.error("нужен --offline <папка> или --sources <файл>")
    snap = orch.snapshot()
    print(json.dumps(snap["run"], ensure_ascii=False, indent=1))
    print(json.dumps(snap["footprint"], ensure_ascii=False, indent=1))
    for sp in snap["correlation"]["summary"]["spikes"][:10]:
        print(f"всплеск: {sp['country_name']} / {sp['event']} — z={sp['z']}")
    if a.out:
        Path(a.out).write_text(json.dumps(snap, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
