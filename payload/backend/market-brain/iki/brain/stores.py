"""Хранилища «Мозга» — иммутабельные версии графа механизмов и журнал уроков.

Точная копия дисциплины :class:`iki.causal.discovery.CandidateStore` и
:class:`iki.decision.learned.LearnedStore`:

* журнал ``*.ndjson`` (append-only, версии иммутабельны — откат возможен);
* указатель ``*.ACTIVE`` (атомарная замена ``tmp`` + ``os.replace``);
* **тренер пишет, инференс читает**; инференс пинит версию на весь прогон →
  детерминизм цел (та же версия + тот же вход = тот же выход);
* пустое активное множество = поведение байт-в-байт прежнее (ничего не влияет).

Всё чистый stdlib, без сети — офлайн-инвариант сохранён.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import config
from .schema import Mechanism, Lesson


# ==========================================================================
# Граф механизмов — версионированный, иммутабельный
# ==========================================================================
class MechanismStore:
    """Хранит версии графа механизмов/приоров. Публикует тренер (build/distill/
    discovery/apprentice); инференс пинит активную версию на прогон."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.brain_dir()

    def _journal(self) -> Path:
        return self.root / "mechanisms.ndjson"

    def _active(self) -> Path:
        return self.root / "mechanisms.ACTIVE"

    def publish(self, mechanisms: List[Mechanism]) -> str:
        """Опубликовать НОВУЮ иммутабельную версию графа и сделать её активной.

        Версия детерминирована: число рёбер + хэш содержимого (сортировка по id,
        порядок рёбер не влияет). Повторная публикация того же множества даёт ту
        же версию (идемпотентно)."""
        items = sorted((m.to_dict() for m in mechanisms), key=lambda d: d["id"])
        payload = json.dumps(items, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"))
        version = "mg" + str(len(items)) + "-" + \
            hashlib.md5(payload.encode("utf-8")).hexdigest()[:8]
        self.root.mkdir(parents=True, exist_ok=True)
        record = {"model_version": version, "n": len(items), "mechanisms": items}
        with self._journal().open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False,
                               separators=(",", ":")) + "\n")
        self._set_active(version)
        return version

    def _set_active(self, version: str) -> None:
        ptr = self._active()
        ptr.parent.mkdir(parents=True, exist_ok=True)
        tmp = ptr.with_suffix(".ACTIVE.tmp")
        tmp.write_text(version, encoding="utf-8")
        os.replace(tmp, ptr)              # атомарная публикация указателя

    def active_version(self) -> str:
        ptr = self._active()
        if ptr.exists():
            return ptr.read_text(encoding="utf-8").strip()
        return "neutral"

    def load_version(self, version: str) -> List[Mechanism]:
        jp = self._journal()
        if not jp.exists():
            return []
        for line in jp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("model_version") == version:
                return [Mechanism.from_dict(m) for m in rec.get("mechanisms", [])]
        return []

    def load_active(self) -> List[Mechanism]:
        """Активная версия графа (или пусто, если ничего не опубликовано).

        Именно её инференс пинит на весь прогон."""
        v = self.active_version()
        if v and v != "neutral":
            return self.load_version(v)
        return []


# ==========================================================================
# Журнал уроков — захват рабочих выходов Claude (петля ученичества)
# ==========================================================================
class LessonStore:
    """Append-only журнал уроков (идемпотентно по ``id``).

    Урок — событие захвата: вход + структурный выход Claude + какие линзы/
    механизмы применены. Всегда стартует уровнем ``candidate``. Сама промоция
    касается ПРОИЗВОДНОГО механизма (через :class:`MechanismStore`), не урока."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.brain_dir()

    def _journal(self) -> Path:
        return self.root / "lessons.ndjson"

    def _read(self) -> List[Dict[str, Any]]:
        jp = self._journal()
        if not jp.exists():
            return []
        out: List[Dict[str, Any]] = []
        for line in jp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def has(self, lesson_id: str) -> bool:
        return any(r.get("id") == lesson_id for r in self._read())

    def append(self, lesson: Lesson) -> str:
        """Записать урок (идемпотентно по id). Вернуть id."""
        if not self.has(lesson.id):
            self.root.mkdir(parents=True, exist_ok=True)
            with self._journal().open("a", encoding="utf-8") as f:
                f.write(json.dumps(lesson.to_dict(), ensure_ascii=False,
                                   separators=(",", ":")) + "\n")
        return lesson.id

    def load_all(self) -> List[Lesson]:
        return [Lesson.from_dict(r) for r in self._read()]

    def find(self, lesson_id: str) -> Optional[Lesson]:
        for r in self._read():
            if r.get("id") == lesson_id:
                return Lesson.from_dict(r)
        return None


__all__ = ["MechanismStore", "LessonStore"]
