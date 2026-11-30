"""Архив прогонов — append-only леджер регулярности (К1, зеркало quant/audit.py).

Хранит КАЖДЫЙ прогон, включая неудачный: пропуск месяца и провал месяца выглядят
в архиве по-разному, и это различие — половина ценности регулярной отчётности
(инвариант 3 концепции). Записи не переписываются и не удаляются; повторный прогон
того же периода добавляет новую строку, актуальной считается последняя.

Время фиксируется, но в ``run_id`` не входит — архив остаётся детерминированным.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import atlas_dir
from .cycle.run import Run, RunStatus


class RunLedger:
    """Append-only ndjson-архив прогонов (durable, воспроизводимый)."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self._root = Path(root) if root is not None else atlas_dir()
        self._path = self._root / "runs.ndjson"

    @property
    def path(self) -> Path:
        return self._path

    # ------------------------------------------------------------------ запись
    def append(self, run: Run) -> Run:
        """Дописать прогон в архив. Существующие строки не трогаются никогда."""
        self._root.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(run.to_dict(), ensure_ascii=False,
                                separators=(",", ":")) + "\n")
        return run

    # ------------------------------------------------------------------ чтение
    def all(self) -> List[Dict[str, Any]]:
        """Все записи архива в порядке добавления."""
        if not self._path.exists():
            return []
        out: List[Dict[str, Any]] = []
        with self._path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def for_regulation(self, slug: str) -> List[Dict[str, Any]]:
        """История прогонов одного отчёта по его стабильной личности (``slug``).

        Намеренно по ``slug``, а не по версии: история должна пережить смену
        редакции регламента, иначе теряется сравнение периодов между собой."""
        return [r for r in self.all() if r.get("regulation_slug") == slug]

    def latest(self, slug: str, period_key: str) -> Optional[Dict[str, Any]]:
        """Последняя по времени записи попытка отчитаться за период."""
        found = [r for r in self.for_regulation(slug)
                 if r.get("period_key") == period_key]
        return found[-1] if found else None

    def succeeded_periods(self, slug: str) -> set:
        """Ключи периодов, за которые отчёт УСПЕШНО выпущен на текущий момент.

        Учитывается последняя попытка: период, проваленный после успеха, считается
        незакрытым и вернётся в очередь ``Cycle.due``."""
        state: Dict[str, str] = {}
        for r in self.for_regulation(slug):
            key = r.get("period_key", "")
            if key:
                state[key] = r.get("status", "")
        return {k for k, st in state.items() if st == RunStatus.SUCCEEDED.value}

    def __len__(self) -> int:
        return len(self.all())


__all__ = ["RunLedger"]
