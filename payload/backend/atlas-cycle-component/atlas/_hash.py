"""Контент-адресация для АТЛАСА (детерминизм, provenance).

ВРЕМЕННОЕ зеркало ``iki.wde.model.content_hash`` — тот же алгоритм (md5 канонного
JSON без времени), что в ``quant/_hash.py``, чтобы id артефактов Атласа совпадали
со схемой WDE байт-в-байт. Когда общая спина IKI будет вынесена в shared-core
(ADR-1), модуль заменится импортом из него — сигнатуру и алгоритм менять нельзя
(id уже лежат в леджере прогонов).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def content_hash(*parts: Any) -> str:
    """Детерминированный md5 канонизированного содержимого (без времени)."""
    blob = json.dumps(list(parts), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


__all__ = ["content_hash"]
