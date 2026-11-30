# -*- coding: utf-8 -*-
"""Локальная очередь обучающих записей «прогноз↔факт↔причина» на экспорт.

Append-only NDJSON — тот же стиль, что у остальных хранилищ платформы
(``decision/store.py``, ``events.py``). Идемпотентно по ``prediction_id``:
повторный проход по тому же леджеру прогноз↔факт не дублирует уже
поставленные в очередь записи.

Честная граница (см. ``config.telemetry_default``): это ТОЛЬКО сборка и
локальная очередь. Передачи на сервер компании здесь нет — серверной стороны
физически не существует, транспорт (сеть, аутентификация по ключу
развёртывания) — отдельный следующий шаг, когда появится куда отправлять.
До тех пор очередь только растёт локально и доступна для просмотра
(``GET /api/telemetry/pending`` — стеклянный ящик: клиент видит, что БЫЛО БЫ
отправлено, ещё до того, как появится сама отправка)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import config
from .decision.store import DecisionStore
from .telemetry import build_training_record


class TelemetryExportStore:
    """Очередь обучающих записей на экспорт, по одному NDJSON-файлу на весь флот."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.telemetry_dir()
        self._path = self.root / "export_queue.ndjson"
        #: журнал подтверждённой доставки. Отдельный файл, а не мутация очереди:
        #: очередь остаётся append-only (стеклянный ящик /api/telemetry/pending
        #: показывает ВСЁ, что собиралось), а доставка — независимый слой поверх.
        self._sent_path = self.root / "sent_ids.ndjson"

    @property
    def path(self) -> Path:
        return self._path

    def _queued_ids(self) -> Set[str]:
        if not self._path.exists():
            return set()
        ids: Set[str] = set()
        with self._path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                pid = d.get("prediction_id")
                if pid:
                    ids.add(pid)
        return ids

    def _append(self, record: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def sync_from_decisions(self, decision_store: DecisionStore, geo: str) -> int:
        """Собрать НОВЫЕ (ещё не в очереди) пары прогноз↔факт этой географии в
        обучающие записи. Возвращает число реально добавленных записей —
        честный ноль, если новых закрытых пар с прошлого прохода не появилось."""
        existing = self._queued_ids()
        added = 0
        for fc, oc in decision_store.load_pairs(geo):
            if fc.prediction_id in existing:
                continue
            self._append(build_training_record(fc, oc))
            existing.add(fc.prediction_id)
            added += 1
        return added

    def pending(self) -> List[Dict[str, Any]]:
        """Всё, что сейчас в очереди — то, что БЫЛО БЫ отправлено (см. модульный докстринг)."""
        if not self._path.exists():
            return []
        out: List[Dict[str, Any]] = []
        with self._path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    # -- слой подтверждённой доставки поверх очереди ------------------------

    def sent_ids(self) -> Set[str]:
        """prediction_id, уже подтверждённые приёмником. Отдельный журнал —
        очередь при этом остаётся нетронутой (стеклянный ящик показывает всё)."""
        if not self._sent_path.exists():
            return set()
        ids: Set[str] = set()
        with self._sent_path.open("r", encoding="utf-8") as f:
            for line in f:
                pid = line.strip()
                if pid:
                    ids.add(pid)
        return ids

    def unsent(self) -> List[Dict[str, Any]]:
        """Записи очереди, ещё НЕ подтверждённые приёмником — то, что осталось
        доставить."""
        done = self.sent_ids()
        return [r for r in self.pending()
                if r.get("prediction_id") and r["prediction_id"] not in done]

    def mark_sent(self, ids) -> int:
        """Отметить prediction_id как подтверждённые. Идемпотентно: повторная
        отметка того же id дубля не создаёт. Возвращает число новых отметок."""
        already = self.sent_ids()
        fresh = [str(pid) for pid in ids if pid and str(pid) not in already]
        if not fresh:
            return 0
        self.root.mkdir(parents=True, exist_ok=True)
        with self._sent_path.open("a", encoding="utf-8") as f:
            for pid in fresh:
                f.write(pid + "\n")
        return len(fresh)


__all__ = ["TelemetryExportStore"]
