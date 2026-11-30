# -*- coding: utf-8 -*-
"""Хранилище убеждений о конкурентах и журнал оценённых ходов.

По образцу :mod:`iki.decision.store`: append-only NDJSON, долговечно (вне TTL
отчётов), stdlib без сети. Убеждение — не снимок «как сейчас», а ЖУРНАЛ его
изменений: чтобы через полгода можно было ответить, на каком основании система
считала конкурента ограниченным в ликвидности, и что это было за наблюдение.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .. import config
from .state import RivalBelief


class WargameStore:
    """Журналы варргейминга: убеждения и оценённые ходы."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.wargame_dir()

    # -- пути -------------------------------------------------------------
    def _beliefs_path(self) -> Path:
        return self.root / "beliefs.ndjson"

    def _moves_path(self) -> Path:
        return self.root / "moves.ndjson"

    # -- запись -----------------------------------------------------------
    def _append(self, path: Path, obj: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    @staticmethod
    def _read(path: Path) -> List[Dict[str, Any]]:
        if not path.exists():
            return []
        out: List[Dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue          # битую строку пропускаем, журнал не рушим
        return out

    # -- убеждения --------------------------------------------------------
    def append_belief(self, belief: RivalBelief) -> None:
        self._append(self._beliefs_path(), belief.to_dict())

    def history(self, rival_id: str) -> List[RivalBelief]:
        return [RivalBelief.from_dict(r) for r in self._read(self._beliefs_path())
                if r.get("rival_id") == rival_id]

    def current(self, rival_id: str) -> RivalBelief:
        """Последнее убеждение. Нет записей — честное стартовое незнание."""
        hist = self.history(rival_id)
        return hist[-1] if hist else RivalBelief.unknown(rival_id)

    def rivals(self) -> List[str]:
        return sorted({str(r.get("rival_id")) for r in self._read(self._beliefs_path())
                       if r.get("rival_id")})

    # -- ходы -------------------------------------------------------------
    def append_evaluation(self, ev: Any, *, decided: str = "",
                          forecast_id: str = "") -> None:
        """Записать оценку хода.

        ``forecast_id`` связывает ход с записью в леджере прогнозов
        (:mod:`iki.decision.store`): без него ход через квартал невозможно
        сверить с фактом, и вся оценка остаётся мнением.
        """
        rec = ev.to_dict() if hasattr(ev, "to_dict") else dict(ev)
        rec["decided"] = decided
        rec["forecast_id"] = forecast_id
        self._append(self._moves_path(), rec)

    def moves(self, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self._read(self._moves_path())
        return rows[-max(1, limit):]


__all__ = ["WargameStore"]
