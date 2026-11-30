# -*- coding: utf-8 -*-
"""Цепочки «прогноз — факт — причина» на закрытии макро-прогнозов.

Единственное место продуктового цикла, где у платформы на руках одновременно
прогноз, факт и контекст расхождения, — это закрытие окна макро-прогноза
(:func:`iki.macro.loop.settle_due`). Раньше исход уходил в причинный граф
числом (направление, величина), а СЛОВАМИ причину не формулировал никто:
разбор расхождения (``variance``) лежал в NDJSON и наружу не показывался.

Здесь каждая закрытая пара превращается в цепочку FFC и дописывается в
``macro/ffc.ndjson`` — локальный журнал, откуда её читают отчёты и кабинет:

* формулировку причины даёт локальная модель через типизированный контур
  :mod:`atlas.core.llm` (pydantic-схемы, самоисправление формата);
* нет модели или нет pydantic — работает детерминированная ветка: причина
  собирается из разбора расхождения движком, и в записи прямо стоит, кто её
  сформулировал. Узел без модели не теряет журнал — он теряет только слова.

Числа в цепочке — ВСЕГДА числа движка. Модель их не трогает: контур сверяет
их с поданными и отвергает ответ, где они «поправлены».
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: сколько пар разбирать моделью за один проход демона. Проход идёт фоном,
#: но на процессоре каждая пара стоит секунды — хвост доразберут следующие
#: проходы, детерминированная запись при этом есть у ВСЕХ пар сразу.
MAX_MODEL_PAIRS = 6

_FILE = "ffc.ndjson"

#: оркестратор контура модели — один на процесс. Демон ходит по кругу каждые
#: минуты, а создание движка заново означало бы повторную попытку поднять
#: модель с диска на каждом круге; память «уже пробовали и не смогли» живёт в
#: экземпляре, и терять её вместе с экземпляром — платить секундами за круг.
_ORCH: Any = None
_ORCH_FAILED = False


def _dir() -> Path:
    from .. import config
    return config.macro_dir()


def _expected_value(p: Any) -> float:
    """Прогнозное значение из полосы ожидания: середина полосы по направлению."""
    base = float(getattr(p, "baseline_value", 0.0) or 0.0)
    lo = float(getattr(p, "expected_low", 0.0) or 0.0)
    hi = float(getattr(p, "expected_high", 0.0) or 0.0)
    direction = int(getattr(p, "expected_direction", 0) or 0)
    return base * (1.0 + direction * (lo + hi) / 2.0)


def _deterministic_cause(p: Any, o: Any) -> Tuple[str, str]:
    """Причина без модели: из разбора расхождения движком. Возвращает (текст, механизм)."""
    variance = getattr(o, "variance", None) or {}
    culprit = str(variance.get("culprit") or "none")
    notes = str(variance.get("notes") or "").strip()
    verdict = str(getattr(o, "verdict", "") or "")
    names = {
        "subject": "движение случилось не в том разрезе, на который указывал прогноз",
        "magnitude": "направление угадано, но величина сдвига вне ожидаемой полосы",
        "temporal": "сдвиг пришёл не в то окно времени",
        "spatial": "сдвиг пришёл не в той географии",
        "none": "расхождение в пределах разобранного",
    }
    head = {
        "hit": "прогноз подтвердился",
        "partial": "прогноз подтвердился частично",
        "miss": "прогноз не подтвердился",
        "no_move": "заметного движения не случилось",
        "no_data": "проверить было нечем: данных за окно нет",
    }.get(verdict, "исход зафиксирован")
    text = head + ": " + names.get(culprit, names["none"])
    if notes:
        text += f" ({notes})"
    mechanism = "внешний_удар" if verdict in ("hit", "partial") else "ошибка_модели"
    if verdict in ("no_move", "no_data"):
        mechanism = "неизвестно"
    return text, mechanism


def _base_record(p: Any, o: Any) -> Dict[str, Any]:
    verdict = str(getattr(o, "verdict", ""))
    forecast = _expected_value(p)
    rec = {
        "prediction_id": str(getattr(p, "prediction_id", "")),
        "channel": str(getattr(p, "channel", "")),
        "metric": str(getattr(p, "metric_field", "")),
        "scope": str(getattr(p, "metric_scope", "") or "вся метрика"),
        "forecast": round(forecast, 6),
        "fact": None,
        "deviation": None,
        "verdict": verdict,
        "step": 0,
        "ts": time.time(),
    }
    # У «проверить было нечем» ФАКТА НЕТ. Наблюдение actual_value=0 в этом
    # вердикте — не ноль показателя, а отсутствие данных; посчитать по нему
    # отклонение значило бы записать в журнал выдуманные «−100%», а модель
    # потом уверенно объяснила бы, почему показатель обвалился. Null честнее.
    if verdict != "no_data":
        fact = float(getattr(o, "actual_value", 0.0) or 0.0)
        scale = abs(forecast) if abs(forecast) > 1e-9 else 1.0
        rec["fact"] = round(fact, 6)
        rec["deviation"] = round((fact - forecast) / scale, 6)
    return rec


def _try_model(pairs: Sequence[Tuple[Any, Any]]) -> Dict[str, Dict[str, Any]]:
    """Разобрать причины моделью через типизированный контур. По prediction_id.

    Любой отказ — pydantic не установлен, модели нет, схема не сошлась —
    возвращает столько, сколько успелось; остальным остаётся детерминированная
    формулировка. Отказ контура не имеет права тронуть журнал.
    """
    global _ORCH, _ORCH_FAILED
    out: Dict[str, Dict[str, Any]] = {}
    if not pairs or _ORCH_FAILED:
        return out
    try:
        import asyncio
        from atlas.core.llm.orchestrator import SimulationOrchestrator
        from atlas.core.llm.schemas import AgentState, SimulationStep
    except Exception:
        _ORCH_FAILED = True               # нет pydantic/контура — не поломка
        return out
    try:
        if _ORCH is None:
            _ORCH = SimulationOrchestrator()
        orch = _ORCH
        if type(orch.engine).__name__ == "DeterministicFallback":
            return out                    # модели нет — слова возьмёт движок
        steps: List[Tuple[str, Any]] = []
        for p, o in list(pairs)[:MAX_MODEL_PAIRS]:
            rec = _base_record(p, o)
            if rec["fact"] is None:
                # факта нет — модели нечего объяснять; выдуманная причина к
                # выдуманному нулю была бы худшей записью журнала
                continue
            step = SimulationStep(
                agent=AgentState(
                    agent_id=rec["prediction_id"] or "mp",
                    kind=f"макро-канал {rec['channel']}" or "макро-канал",
                    step=0,
                    labels={"метрика": rec["metric"][:60],
                            "разрез": rec["scope"][:60]}),
                forecast={"показатель": rec["forecast"]},
                fact={"показатель": rec["fact"]},
                horizon=f"{getattr(p, 'horizon_days', 0)} дн.")
            steps.append((rec["prediction_id"], step))

        async def run() -> None:
            for pid, step in steps:
                chains = await orch.on_step(step)
                if chains:
                    c = chains[0]
                    out[pid] = {"cause": c.cause, "mechanism": c.mechanism,
                                "confidence": c.confidence,
                                "by": "локальная языковая модель"}
        asyncio.run(run())
    except Exception:
        pass
    return out


def record_chains(settled: Sequence[Tuple[Any, Any]], *,
                  use_model: bool = True) -> Dict[str, Any]:
    """Записать цепочки FFC по закрытым парам. Возвращает сводку для цикла.

    Args:
        settled: пары (прогноз, исход) из :func:`settle_due`.
        use_model: ``False`` — только детерминированные формулировки (тесты и
            пути, где секунды модели неуместны).

    Returns:
        Сводка ``{"chains": N, "by_model": M, "file": путь}``; пустой словарь,
        когда записывать нечего.
    """
    pairs = [x for x in (settled or []) if x and len(x) == 2]
    if not pairs:
        return {}
    modeled = _try_model(pairs) if use_model else {}

    root = _dir()
    root.mkdir(parents=True, exist_ok=True)
    path = root / _FILE
    n = by_model = 0
    with path.open("a", encoding="utf-8") as f:
        for p, o in pairs:
            rec = _base_record(p, o)
            got = modeled.get(rec["prediction_id"])
            if got is not None:
                rec.update(got)
                by_model += 1
            else:
                cause, mechanism = _deterministic_cause(p, o)
                rec.update({"cause": cause, "mechanism": mechanism,
                            "confidence": 0.0,
                            "by": "движок (разбор расхождения)"})
            f.write(json.dumps(rec, ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            n += 1
        f.flush()
        os.fsync(f.fileno())
    return {"chains": n, "by_model": by_model, "file": str(path)}


def recent(limit: int = 12) -> List[Dict[str, Any]]:
    """Последние цепочки — для кабинета и отчётов. Пусто — журнала ещё нет."""
    path = _dir() / _FILE
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-max(1, limit):]


__all__ = ["record_chains", "recent", "MAX_MODEL_PAIRS"]
