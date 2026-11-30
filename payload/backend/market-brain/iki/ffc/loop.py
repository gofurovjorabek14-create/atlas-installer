# -*- coding: utf-8 -*-
"""Замыкание петли: прогноз → факт → причина → ПЕРЕСЧЁТ ВЕСОВ.

Первые три звена в платформе уже есть: ``macro.loop.settle_due`` закрывает
пары, ``macro.ffc.record_chains`` формулирует причину и пишет журнал. Четвёртого
звена не было — причина ложилась в NDJSON и на модель не влияла. Здесь оно
добавляется, не трогая первые три.

Ключевая дисциплина унаследована от ``macro/ffc.py``: вердикт ``no_data``
означает «проверить было нечем», а не «показатель равен нулю». Такая пара НЕ
участвует в обучении. Обучение на выдуманном нуле — самый дорогой тихий отказ
всей конструкции: модель уверенно выучивает обвал, которого не было.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .weights import MIN_PAIRS_FOR_STRUCTURE, TwoSpeedUpdater

#: вердикты, которые НЕ несут факта и потому не учат модель
NO_FACT_VERDICTS = frozenset({"no_data"})

#: механизм расхождения, накопление которого запускает пересмотр структуры
MODEL_ERROR = "ошибка_модели"

#: сколько подтверждений одного механизма нужно, чтобы тронуть структуру.
#: То же число, что в macro/loop.py: меньше — не свидетельство, а анекдот.
MIN_OUTCOMES_FOR_LESSON = 3


@dataclass(frozen=True)
class FFCResult:
    """Итог одного оборота петли."""

    n_pairs: int
    n_learned: int
    n_skipped_no_data: int
    fast_rmse: Optional[float]
    regime_breaks: int
    structure: Dict[str, Any] = field(default_factory=dict)
    mechanisms: Dict[str, int] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"n_pairs": self.n_pairs, "n_learned": self.n_learned,
                "n_skipped_no_data": self.n_skipped_no_data,
                "fast_rmse": (None if self.fast_rmse is None
                              else round(self.fast_rmse, 6)),
                "regime_breaks": self.regime_breaks,
                "structure": self.structure,
                "mechanisms": dict(sorted(self.mechanisms.items())),
                "note": self.note}


def _verdict(o: Any) -> str:
    return str(getattr(o, "verdict", "") or (o.get("verdict", "")
                                             if isinstance(o, dict) else ""))


def _mechanism(rec: Any) -> str:
    if isinstance(rec, dict):
        return str(rec.get("mechanism", "") or "")
    return str(getattr(rec, "mechanism", "") or "")


def close_the_loop(settled: Sequence[Tuple[Any, Any]], *, geo: str,
                   product_ref: str,
                   features_fn: Callable[[Any], Sequence[float]],
                   actual_fn: Callable[[Any], float],
                   keys: Sequence[str],
                   chains: Optional[Sequence[Any]] = None,
                   root: Optional[Any] = None,
                   allow_structure: bool = True) -> FFCResult:
    """Полный оборот петли по закрытым парам.

    Args:
        settled: пары ``(прогноз, исход)`` — ровно то, что возвращает
            ``macro.loop.settle_due``.
        features_fn / actual_fn: как достать признаки из прогноза и факт из
            исхода. Вынесены наружу, чтобы модуль не знал схем макро-слоя и
            оставался припаянным, а не вросшим.
        chains: записи FFC-журнала (``macro.ffc.record_chains``) — из них
            берётся механизм расхождения. Нет журнала — структура не трогается.

    Returns:
        Сводка оборота. Веса сохраняются на диск, если ``root`` задан или
        доступен каталог по умолчанию.
    """
    upd = TwoSpeedUpdater.load(geo, product_ref, keys, root)
    learned = skipped = 0
    for p, o in settled:
        if _verdict(o) in NO_FACT_VERDICTS:
            skipped += 1
            continue
        try:
            x = list(features_fn(p))
            y = float(actual_fn(o))
        except Exception:
            skipped += 1
            continue
        if len(x) != len(upd.w):
            skipped += 1
            continue
        upd.fast_update(x, y)
        learned += 1

    mech: Dict[str, int] = {}
    for rec in (chains or []):
        m = _mechanism(rec)
        if m:
            mech[m] = mech.get(m, 0) + 1

    structure: Dict[str, Any] = {"applied": False, "reason": "не запрашивалось"}
    if allow_structure and mech.get(MODEL_ERROR, 0) >= MIN_OUTCOMES_FOR_LESSON:
        structure = upd.slow_update(geo, product_ref, learned)
    elif allow_structure:
        structure = {"applied": False,
                     "reason": "механизм «%s» подтверждён %d раз < %d"
                               % (MODEL_ERROR, mech.get(MODEL_ERROR, 0),
                                  MIN_OUTCOMES_FOR_LESSON)}

    try:
        upd.save(geo, product_ref, root)
    except OSError:
        pass

    return FFCResult(n_pairs=len(settled), n_learned=learned,
                     n_skipped_no_data=skipped, fast_rmse=upd.rmse(),
                     regime_breaks=upd.regime_breaks, structure=structure,
                     mechanisms=mech,
                     note="веса пересчитаны быстрым контуром; структура — "
                          "только через каузальный слой с контролем FDR")


__all__ = ["FFCResult", "close_the_loop", "NO_FACT_VERDICTS", "MODEL_ERROR",
           "MIN_OUTCOMES_FOR_LESSON"]
