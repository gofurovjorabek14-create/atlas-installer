# -*- coding: utf-8 -*-
"""Фоновый контур стратегического слоя: работает сам, до вопроса руководителя.

Один проход (:meth:`StrategicDaemon.run_once`) делает всю цепочку:

    сбор наблюдений о конкурентах → индекс сжатия → обновление убеждения
        → метрики портфеля → триггеры риска → закрытие созревших прогнозов

Проактивность здесь и есть смысл: сжатие конкурента проявляется в открытых
следах за недели до того, как это заметят на рынке, а руководитель не будет
каждое утро спрашивать «не закрылась ли у них точка в Фергане».

Устройство скопировано с ``macro_daemon`` намеренно: ``run_once()`` — чистая
функция от инъецированных ``fetch_fn``/``clock``, без сна и без потока;
``start()``/``stop()`` — тонкая обёртка потоком поверх неё. Демон, который
нельзя прогнать в тесте одним вызовом, не тестируется вовсе.

ДВА ОТКАЗА, ВШИТЫХ В КОНТУР:

* **Сеть недоступна — наблюдений нет.** Не ноль наблюдений, а их отсутствие:
  пустой заход не двигает индекс сжатия и не порождает событий. Иначе
  собственная слепота выглядела бы как обвал активности конкурента.
* **Прогноз без факта не закрывается.** Созревший прогноз, для которого нечем
  измерить исход, остаётся открытым, а не закрывается нулём.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from .. import config

#: каденция сбора по каналам. Реклама меняется ежедневно, состав отделений —
#: месяцами; опрашивать их одинаково часто значит платить за шум.
DEFAULT_INTERVALS: Dict[str, float] = {
    "ad_frequency": 24 * 3600.0,
    "promo_share": 24 * 3600.0,
    "hiring": 3 * 24 * 3600.0,
    "branch_count": 7 * 24 * 3600.0,
    "rate_aggression": 12 * 3600.0,
    "_default": 24 * 3600.0,
}

#: минимальный интервал между проходами демона
MIN_TICK = 300.0


@dataclass
class StrategicCycle:
    """Итог одного прохода. Пустой проход — нормальное состояние, не ошибка."""

    ts: float = 0.0
    observations_added: int = 0
    subjects_seen: List[str] = field(default_factory=list)
    distress: Dict[str, Any] = field(default_factory=dict)
    triggers_fired: List[Dict[str, Any]] = field(default_factory=list)
    outcomes_settled: int = 0
    outcomes_skipped: int = 0
    errors: List[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"ts": self.ts, "observations_added": self.observations_added,
                "subjects_seen": list(self.subjects_seen),
                "distress": self.distress,
                "triggers_fired": list(self.triggers_fired),
                "outcomes_settled": self.outcomes_settled,
                "outcomes_skipped": self.outcomes_skipped,
                "errors": list(self.errors), "note": self.note}


class StrategicDaemon:
    """Фоновый контур. Все зависимости инъецируются — для тестов и офлайна."""

    def __init__(self, *, targets: Optional[Sequence[Dict[str, str]]] = None,
                 fetch_fn: Optional[Callable[[str], str]] = None,
                 metrics_fn: Optional[Callable[[], Dict[str, float]]] = None,
                 outcome_fn: Optional[Callable[[str], Optional[float]]] = None,
                 clock: Optional[Callable[[], float]] = None,
                 obs_store: Any = None, trigger_store: Any = None,
                 wargame_store: Any = None, decision_store: Any = None,
                 geo: str = "UZ"):
        self.targets = list(targets or ())
        self.fetch_fn = fetch_fn
        self.metrics_fn = metrics_fn
        self.outcome_fn = outcome_fn
        self.clock = clock or time.time
        self._obs_store = obs_store
        self._trigger_store = trigger_store
        self._wargame_store = wargame_store
        self._decision_store = decision_store
        self.geo = geo
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.last: Optional[StrategicCycle] = None

    # -- один проход ------------------------------------------------------
    def run_once(self) -> StrategicCycle:
        """Полный цикл. Никогда не бросает: сбой участка не рушит контур."""
        now = self.clock()
        cyc = StrategicCycle(ts=now)

        self._collect(cyc, now)
        self._distress(cyc)
        self._triggers(cyc)
        self._settle(cyc)

        parts = []
        if cyc.observations_added:
            parts.append("наблюдений %d" % cyc.observations_added)
        if cyc.triggers_fired:
            parts.append("триггеров %d" % len(cyc.triggers_fired))
        if cyc.outcomes_settled:
            parts.append("закрыто прогнозов %d" % cyc.outcomes_settled)
        cyc.note = ", ".join(parts) or "изменений нет"
        self.last = cyc
        return cyc

    # -- участки ----------------------------------------------------------
    def _collect(self, cyc: StrategicCycle, now: float) -> None:
        if not (self.targets and config.groundtruth_default()):
            return
        try:
            from ..groundtruth.schema import ObservationStore
            from ..osint.collect import collect_many
        except Exception as e:                       # pragma: no cover
            cyc.errors.append("сбор недоступен: %s" % type(e).__name__)
            return
        if self.fetch_fn is None:
            cyc.errors.append("доступ в сеть не настроен — наблюдений нет "
                              "(это не ноль активности конкурента)")
            return
        store = self._obs_store or ObservationStore()
        try:
            obs = collect_many(self.targets, self.fetch_fn, now)
        except Exception as e:
            cyc.errors.append("сбор не выполнен: %s" % type(e).__name__)
            return
        added = 0
        for o in obs:
            try:
                if store.append(o):
                    added += 1
            except Exception:
                continue
        cyc.observations_added = added
        cyc.subjects_seen = sorted({o.subject_id for o in obs})

    def _distress(self, cyc: StrategicCycle) -> None:
        if not (cyc.subjects_seen and config.groundtruth_default()):
            return
        try:
            from ..groundtruth import CHANNELS, distress_index, to_series
            from ..groundtruth.schema import ObservationStore
        except Exception:                            # pragma: no cover
            return
        store = self._obs_store or ObservationStore()
        try:
            allobs = store.all()
        except Exception as e:
            cyc.errors.append("журнал наблюдений не прочитан: %s"
                              % type(e).__name__)
            return
        out: Dict[str, Any] = {}
        for subj in cyc.subjects_seen:
            series = {ch: to_series(allobs, subj, ch) for ch in CHANNELS}
            idx = distress_index(series)
            out[subj] = idx.to_dict()
        cyc.distress = out

    def _triggers(self, cyc: StrategicCycle) -> None:
        if not config.mandate_default():
            return
        metrics: Dict[str, float] = {}
        if self.metrics_fn is not None:
            try:
                metrics = dict(self.metrics_fn() or {})
            except Exception as e:
                cyc.errors.append("метрики не собраны: %s" % type(e).__name__)
                return
        # индекс сжатия конкурента — тоже метрика, и она наблюдаемая
        for subj, d in (cyc.distress or {}).items():
            if d.get("status") == "actionable":
                metrics["rival_distress_index"] = max(
                    metrics.get("rival_distress_index", 0.0),
                    float(d.get("value", 0.0)))
        if not metrics:
            return
        try:
            from ..mandate.triggers import (TriggerStore, default_triggers,
                                            evaluate)
        except Exception:                            # pragma: no cover
            return
        store = self._trigger_store or TriggerStore()
        try:
            events = evaluate(default_triggers(), metrics, store=store,
                              now=cyc.ts)
        except Exception as e:
            cyc.errors.append("триггеры не прогнаны: %s" % type(e).__name__)
            return
        cyc.triggers_fired = [e.to_dict() for e in events
                              if e.state in ("fired", "escalated")]

    def _settle(self, cyc: StrategicCycle) -> None:
        """Закрыть созревшие прогнозы фактами.

        Прогноз, для которого факта нет, остаётся ОТКРЫТЫМ. Это главный
        инвариант участка: закрыть его нулём значит научить модель провалу,
        которого не было.
        """
        if self.outcome_fn is None or not config.strategic_default():
            return
        try:
            from ..decision.store import DecisionStore
            from .ledger_bridge import DECISION_CLASS, settle_move
        except Exception:                            # pragma: no cover
            return
        st = self._decision_store or DecisionStore()
        try:
            forecasts = st.load_forecasts(self.geo)
            closed = {o.prediction_id for o in st.load_outcomes(self.geo)}
        except Exception as e:
            cyc.errors.append("леджер не прочитан: %s" % type(e).__name__)
            return
        for fc in forecasts:
            if fc.decision_class != DECISION_CLASS:
                continue
            if fc.prediction_id in closed:
                continue
            try:
                actual = self.outcome_fn(fc.prediction_id)
            except Exception:
                actual = None
            if actual is None:
                cyc.outcomes_skipped += 1
                continue
            try:
                settle_move(fc.prediction_id, float(actual), geo=self.geo,
                            store=st, observed_at=cyc.ts)
                cyc.outcomes_settled += 1
            except Exception as e:
                cyc.errors.append("исход не записан: %s" % type(e).__name__)

    # -- поток ------------------------------------------------------------
    def start(self, interval: float = 3600.0) -> None:
        """Запустить фоновый поток. Повторный вызов ничего не делает."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        period = max(MIN_TICK, float(interval))

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass                     # контур не умирает от одного сбоя
                self._stop.wait(period)

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name="strategic-daemon")
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def run_once(**kw) -> StrategicCycle:
    """Разовый проход без запуска потока — для CLI и планировщика."""
    return StrategicDaemon(**kw).run_once()


__all__ = ["StrategicDaemon", "StrategicCycle", "run_once",
           "DEFAULT_INTERVALS", "MIN_TICK"]
