# -*- coding: utf-8 -*-
"""Петля обучения крутится сама: факт → сверка → уровень механизма.

До этого модуля петля была разомкнута в двух местах, и оба требовали человека:

1. факт «что вышло на самом деле» попадал в леджер только через
   ``POST /api/outcome``, то есть кто-то должен был заносить исходы руками;
2. ``apprentice.promote_by_attribution`` — единственный способ поднять механизм
   до ``promoted`` или снять опровергнутый — не вызывался НИГДЕ в рантайме.

Итог: сколько бы платформа ни работала, ни один механизм не менял уровень
никогда. Здесь оба разрыва закрыты: факт снимается из подключённых данных
клиента (``iki.outcomes_auto``), и сразу после этого прогоняется сверка вклада
механизмов с исходами.

Что это НЕ отменяет. Промоция по-прежнему требует 20 закрытых пар и
корреляции вклада с фактом; механизм, толкавший против реальности, по-прежнему
уходит в ``retired``. Автоматизирован ЗАПУСК, а не смягчены условия — иначе
получилась бы платформа, которая сама себе выдаёт подтверждения.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import config

#: как часто крутить петлю. Раз в 6 часов: факты снимаются по окну в 30 дней,
#: чаще проверять нечего, а лишние проходы читают весь леджер приёма.
DEFAULT_INTERVAL = 6 * 3600.0


@dataclass
class LearningCycle:
    """Что произошло за проход — с причинами, а не «ок»."""
    outcomes: List[Dict[str, Any]] = field(default_factory=list)
    promotions: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""

    @property
    def recorded(self) -> int:
        return sum(len(o.get("recorded", [])) for o in self.outcomes)

    def to_dict(self) -> Dict[str, Any]:
        return {"outcomes": list(self.outcomes), "promotions": list(self.promotions),
                "recorded": self.recorded, "note": self.note}


class LearningDaemon:
    """Автоматическое закрытие петли «прогноз → факт → уровень механизма»."""

    def __init__(self, *, decision_store: Any = None, mechanism_store: Any = None,
                 records_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 window_days: Optional[int] = None,
                 clock: Callable[[], float] = time.time):
        self.decision_store = decision_store
        self.mechanism_store = mechanism_store
        self.records_fn = records_fn
        self.window_days = window_days
        self._clock = clock
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()

    def _store(self):
        if self.decision_store is None:
            from .decision.store import DecisionStore
            self.decision_store = DecisionStore()
        return self.decision_store

    def _records(self) -> List[Dict[str, Any]]:
        if self.records_fn is not None:
            return list(self.records_fn())
        from .integrations.store import IntegrationStore
        return IntegrationStore().ingest_log()

    def _geos_with_forecasts(self) -> List[str]:
        store = self._store()
        root = getattr(store, "root", None)
        if root is None:
            return []
        return sorted({p.name.split(".")[0]
                       for p in root.glob("*.forecasts.ndjson")})

    def run_once(self) -> LearningCycle:
        from .outcomes_auto import OBSERVATION_WINDOW_DAYS, record_outcomes
        cycle = LearningCycle()
        store = self._store()
        geos = self._geos_with_forecasts()
        if not geos:
            cycle.note = "прогнозов ещё нет — снимать факты не по чему"
            return cycle

        try:
            records = self._records()
        except Exception as e:
            cycle.note = f"леджер приёма недоступен: {type(e).__name__}: {e}"
            return cycle

        now = self._clock()
        window = self.window_days or OBSERVATION_WINDOW_DAYS
        for geo in geos:
            try:
                rep = record_outcomes(geo, decision_store=store, records=records,
                                      now=now, window_days=window)
                cycle.outcomes.append(rep.to_dict())
            except Exception as e:
                cycle.outcomes.append({"geo": geo,
                                       "note": f"{type(e).__name__}: {e}"})

        if not cycle.recorded:
            return cycle          # новых фактов нет — сверять нечего

        # факты появились → сразу двигаем лестницу уверенности
        if config.brain_default():
            cycle.promotions = self._promote(geos)
        return cycle

    def _promote(self, geos: List[str]) -> List[Dict[str, Any]]:
        """Сверить вклад механизмов с фактами по каждой паре гео+продукт.

        Продукты берутся ИЗ ЛЕДЖЕРА, а не из каталога: сверять по продукту, на
        который клиент не делал прогнозов, бессмысленно и только съедало бы
        проходы по всему графу.
        """
        from .brain.apprentice import promote_by_attribution
        store = self._store()
        out: List[Dict[str, Any]] = []
        for geo in geos:
            products = sorted({fc.product_ref for fc in store.load_forecasts(geo)
                               if fc.product_ref})
            for product_ref in products:
                try:
                    res = promote_by_attribution(
                        geo, product_ref, mechanism_store=self.mechanism_store,
                        decision_store=store)
                except Exception as e:
                    out.append({"geo": geo, "product_ref": product_ref,
                                "status": f"{type(e).__name__}: {e}"})
                    continue
                # молчим о том, где просто не хватило исходов: это норма, а не
                # событие, и в логе оно только мешало бы видеть реальные сдвиги
                if res.get("promoted") or res.get("retired"):
                    out.append(res)
        return out

    # -- поток --------------------------------------------------------------
    def start(self, wake_interval: float = DEFAULT_INTERVAL) -> None:
        if self._thread is not None:
            return
        self._stop_flag.clear()

        def loop():
            while not self._stop_flag.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass      # один сбойный проход не убивает обучение навсегда
                self._stop_flag.wait(wake_interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_flag.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


__all__ = ["LearningDaemon", "LearningCycle", "DEFAULT_INTERVAL"]
