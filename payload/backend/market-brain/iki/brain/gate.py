"""Гейт эскалации Claude + мемоизация + захват уроков (экономика токенов = архитектура).

Часть 7 брифинга: детерминированный путь (L1–L4 код) идёт ПЕРВЫМ и бесплатно;
Claude — последним, гейтится и кэшируется. Здесь:

* ``route_model`` — роутинг: Haiku на классификацию/маршрутизацию, Opus на трудный
  синтез (выход в 5× дороже входа — держим его крошечным);
* ``BrainGate.memo_*`` — мемоизация по ``scenario_hash``: повтор того же сценария
  обслуживается из кэша, ноль токенов;
* ``BrainGate.escalate`` — эскалация ТОЛЬКО когда детерминированный путь неуверен;
* ``BrainGate.capture`` — захват рабочего вывода Claude как урок-кандидат (L4).

Runtime по умолчанию офлайн (``analyst/offline.py``); гейт — точка, где при
включённом API решается, звать ли Claude. Сам вызов модели здесь не делается.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import config

#: роутинг задач на модели (Часть 7): дёшево — Haiku, трудный синтез — Opus
MODEL_ROUTE = {
    "classify": "claude-haiku-4-5",
    "route": "claude-haiku-4-5",
    "extract": "claude-haiku-4-5",
    "synthesis": "claude-opus-4-8",
    "hypotheses": "claude-opus-4-8",
}

#: порог уверенности детерминированного пути, ниже которого допустима эскалация
ESCALATE_BELOW = 0.55


def route_model(task_kind: str) -> str:
    return MODEL_ROUTE.get(task_kind, config.DEFAULT_CLAUDE_MODEL)


class BrainGate:
    """Кэш рассуждения по scenario_hash + политика эскалации."""

    def __init__(self, root: Optional[Path] = None):
        self.root = (Path(root) if root else config.brain_dir()) / "gate"

    def _memo_path(self, scenario_hash: str) -> Path:
        return self.root / f"{scenario_hash}.json"

    def memo_get(self, scenario_hash: str) -> Optional[Dict[str, Any]]:
        p = self._memo_path(scenario_hash)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return None
        return None

    def memo_put(self, scenario_hash: str, output: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        p = self._memo_path(scenario_hash)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(output, ensure_ascii=False,
                                  separators=(",", ":")), encoding="utf-8")
        import os
        os.replace(tmp, p)

    def escalate(self, deterministic_confidence: float,
                 has_api: Optional[bool] = None,
                 threshold: float = ESCALATE_BELOW) -> bool:
        """Эскалировать ли к ВНЕШНЕЙ модели. Всегда ``False``: её больше нет.

        Метод оставлен точкой решения — по нему видно, что вопрос задавался и
        как на него отвечают. Раньше здесь читался ``ANTHROPIC_API_KEY``, и
        одна переменная окружения включала обращение наружу.

        Args:
            deterministic_confidence: уверенность детерминированного пути.
            has_api: исторический аргумент, не используется.
            threshold: исторический порог, не используется.
        """
        return False

    def capture(self, call_site: str, scenario_hash: str,
                structured_output: Dict[str, Any],
                lenses_used: Optional[List[int]] = None,
                mechanisms_touched: Optional[List[str]] = None) -> str:
        """Захватить вывод Claude как урок-кандидат (делегирует apprentice)."""
        from .apprentice import capture as _capture
        lesson = _capture(call_site, scenario_hash, structured_output,
                          lenses_used, mechanisms_touched)
        return lesson.id


__all__ = ["BrainGate", "route_model", "MODEL_ROUTE", "ESCALATE_BELOW"]
