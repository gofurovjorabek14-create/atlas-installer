"""Оркестратор дистилляции (build-time CLI) — ВНЕ runtime-пути.

    python -m iki.brain.distill run [--backend auto|claude|offline] [--no-publish]

Шаги: наполнить RAG-корпус из каталога → извлечь кандидат-механизмы (Claude или
offline-seed) → заморозить в статический версионированный ассет → (опц.)
опубликовать активный граф механизмов (код-теория как reference + дистиллят как
candidate). Runtime это НЕ запускает — только читает замороженный ассет.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..corpus import BrainCorpus
from ..stores import MechanismStore
from ..seed import code_theory_mechanisms
from .extract import extract as _extract_fn
from .freeze import freeze as _freeze_fn
from .catalog import BOOK_CATALOG


def populate_corpus(root: Optional[Path] = None,
                    books_dir: Optional[str] = None) -> int:
    """Наполнить RAG-корпус из детерминированного каталога книг архива «Мозг»."""
    corpus = BrainCorpus(root)
    for b in BOOK_CATALOG:
        path = ""
        if books_dir:
            path = str(Path(books_dir) / b["title"])
        corpus.add_source(discipline=b["discipline"], title=b["title"],
                          path=path, doc_type=b["doc_type"],
                          size_mb=b["size_mb"])
    return len(BOOK_CATALOG)


def run(backend: str = "auto", publish: bool = True,
        books_dir: Optional[str] = None, root: Optional[Path] = None
        ) -> Dict[str, Any]:
    """Полный проход дистилляции. Возвращает сводку (версия, счётчики, бэкенд)."""
    n_books = populate_corpus(root, books_dir)
    corpus = BrainCorpus(root)
    mechs = _extract_fn(corpus=corpus, backend=backend)
    used_backend = (mechs[0].provenance.extractor if mechs else "none")
    frozen = _freeze_fn(mechs, extractor=used_backend,
                            coverage={"books": n_books,
                                      "disciplines": sorted({b["discipline"]
                                                             for b in BOOK_CATALOG})},
                            root=root)
    published_version = None
    if publish:
        graph = code_theory_mechanisms() + mechs
        published_version = MechanismStore(root).publish(graph)
    return {"backend_requested": backend, "extractor": used_backend,
            "books_indexed": n_books, "distilled_candidates": len(mechs),
            "frozen_version": frozen["version"], "frozen_dir": frozen["dir"],
            "published_version": published_version}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="iki.brain.distill",
                                 description="Дистилляция книжного корпуса в кандидат-механизмы (build-time).")
    sub = ap.add_subparsers(dest="cmd")
    rp = sub.add_parser("run", help="прогнать дистилляцию")
    rp.add_argument("--backend", default="auto",
                    choices=["auto", "claude", "offline"])
    rp.add_argument("--no-publish", action="store_true",
                    help="не публиковать активный граф механизмов")
    rp.add_argument("--books-dir", default=None,
                    help="каталог с книгами архива (для build-time чтения текста)")
    args = ap.parse_args(argv)
    if args.cmd != "run":
        ap.print_help()
        return 0
    summary = run(backend=args.backend, publish=not args.no_publish,
                  books_dir=args.books_dir)
    for k, v in summary.items():
        print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
