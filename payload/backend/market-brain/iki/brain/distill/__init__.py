"""Build-time дистилляция книг «Мозга» в кандидат-механизмы (ВНЕ runtime-пути).

Недетерминизм Claude заперт здесь; runtime читает только замороженные ассеты.
CLI: ``python -m iki.brain.distill run [--backend auto|claude|offline]``.
"""

from __future__ import annotations

from .extract import extract
from .freeze import freeze, load_frozen, latest_version
from .run_distill import run, populate_corpus, main

__all__ = ["extract", "freeze", "load_frozen", "latest_version", "run",
           "populate_corpus", "main"]
