# -*- coding: utf-8 -*-
"""Фоновый контур макро-разведки: работает сам, до вопроса пользователя.

Один проход (``run_once``) делает всю цепочку:

    источники → структурные метаданные → срез клиента → корреляция →
    предупреждение → прогноз с окном → (по истечении окна) факт и разбор

Проактивность здесь не украшение, а смысл: руководитель не должен спрашивать
«а не касается ли нас вчерашнее решение по пошлинам». Контур сам поднимает
предупреждение и кладёт его в общую ленту событий (``iki.events``), которую
интерфейс уже показывает — отдельного канала уведомлений не изобретаем.

Тестируемость ровно та же, что у ``events_daemon``: ``run_once()`` — чистая
функция от инъецированных ``fetch_fn``/``clock``, без сна и без потока;
``start()``/``stop()`` — тонкая обёртка потоком поверх неё.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import config
from .macro import correlate as _correlate
from .macro import extract as _extract
from .macro import exposure as _exposure
from .macro import recommend as _recommend
from .macro import sources as _sources
from .macro import sync as _sync
from .macro.loop import (MacroPredictionStore, feed_causal_graph, settle_due,
                         to_prediction)

#: каденция опроса по категории источника — те же значения, что у ленты
#: событий (``events_daemon.DEFAULT_INTERVALS``): макро-повестка не обновляется
#: чаще, чем новости, из которых она собирается.
DEFAULT_INTERVALS: Dict[str, float] = {
    "international": 3600.0,
    "central_bank": 6 * 3600.0,
    "analytics": 12 * 3600.0,
    "_default": 6 * 3600.0,
}


@dataclass
class MacroCycle:
    """Что произошло за один проход — honest-отчёт, а не «ок»."""
    collected: int = 0
    events: int = 0
    actionable: int = 0
    correlated: int = 0
    advisories: List[Any] = field(default_factory=list)
    predictions: int = 0
    settled: List[Any] = field(default_factory=list)
    learned: Dict[str, Any] = field(default_factory=dict)
    ffc: Dict[str, Any] = field(default_factory=dict)
    synced: Dict[str, Any] = field(default_factory=dict)
    skipped_sources: Dict[str, str] = field(default_factory=dict)
    failed_sources: Dict[str, str] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"collected": self.collected, "events": self.events,
                "actionable": self.actionable, "correlated": self.correlated,
                "advisories": [a.to_dict() for a in self.advisories],
                "predictions": self.predictions,
                "settled": [{"prediction": p.to_dict(), "outcome": o.to_dict()}
                            for p, o in self.settled],
                "learned": dict(self.learned), "ffc": dict(self.ffc),
                "synced": dict(self.synced),
                "skipped_sources": dict(self.skipped_sources),
                "failed_sources": dict(self.failed_sources), "note": self.note}


class MacroDaemon:
    """Контур макро-разведки. Один процесс, один экземпляр."""

    def __init__(self, sources: Optional[Sequence[_sources.MacroSource]] = None,
                 fetch_fn: Optional[Callable[[str], str]] = None, *,
                 exposure_fn: Optional[Callable[[], _exposure.ClientExposure]] = None,
                 prediction_store: Optional[MacroPredictionStore] = None,
                 mechanism_store: Optional[Any] = None,
                 event_sink: Optional[Callable[[Any, Any], None]] = None,
                 credentials: Optional[Dict[str, str]] = None,
                 intervals: Optional[Dict[str, float]] = None,
                 post_fn: Optional[Callable] = None,
                 sync_endpoint: Optional[str] = None,
                 sync_token: Optional[str] = None,
                 client_id: Optional[str] = None,
                 clock: Callable[[], float] = time.time):
        self.sources = list(sources if sources is not None
                            else (_sources.DEFAULT_MACRO_SOURCES
                                  + _sources.PAID_MACRO_SOURCES))
        self.fetch_fn = fetch_fn or (lambda url: "")
        self.exposure_fn = exposure_fn or _exposure.load_exposure
        self.store = prediction_store or MacroPredictionStore()
        self.mechanism_store = mechanism_store
        self.credentials = dict(credentials) if credentials is not None \
            else config.macro_credentials()
        self.intervals = dict(intervals) if intervals else dict(DEFAULT_INTERVALS)
        # исходящая синхронизация обобщений: тот же адрес узла, что у
        # обучающего сигнала прогноз↔факт — второй канал к тому же приёмнику
        # платформе не нужен. Адрес читается ЧЕРЕЗ getattr: подсистемы
        # телеметрии в развёртывании может не быть вовсе (в государственном
        # контуре её и нет), и падать из-за этого контур не должен.
        # Адрес не задан → наружу не уходит ничего.
        def _cfg(name: str) -> str:
            fn = getattr(config, name, None)
            try:
                return fn() if callable(fn) else ""
            except Exception:
                return ""

        self.sync_endpoint = (_cfg("telemetry_endpoint") if sync_endpoint is None
                              else sync_endpoint)
        self.sync_token = (_cfg("telemetry_token") if sync_token is None
                           else sync_token)
        self.client_id = (_cfg("telemetry_client_id") if client_id is None
                          else client_id)
        if post_fn is None and self.sync_endpoint:
            post_fn = _sync.http_post
        self.post_fn = post_fn
        self._clock = clock
        self._event_sink = event_sink
        self._last_collected: Dict[str, float] = {}
        self._seen_advisories: set = set()
        #: последняя извлечённая значимая повестка. Держится в памяти, чтобы
        #: сопоставить её с данными клиента сразу, как они появятся, а не ждать
        #: следующего опроса источников (см. run_once).
        self._last_actionable: List[Any] = []
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()

    # -- расписание --------------------------------------------------------
    def _interval_for(self, s: _sources.MacroSource) -> float:
        return self.intervals.get(s.category, self.intervals["_default"])

    def _due_sources(self) -> List[_sources.MacroSource]:
        now = self._clock()
        out = []
        for s in self.sources:
            last = self._last_collected.get(s.key)
            if last is None or (now - last) >= self._interval_for(s):
                out.append(s)
        return out

    def source_status(self) -> List[Dict[str, Any]]:
        return [st.to_dict() for st in
                _sources.source_status(self.sources, self.credentials)]

    # -- один проход -------------------------------------------------------
    def run_once(self) -> MacroCycle:
        now = self._clock()
        cycle = MacroCycle()

        # 4. сначала закрываем то, чему вышел срок: обещание проверить факт
        #    не должно зависеть от того, удалось ли сегодня собрать новости
        try:
            cycle.settled = settle_due(self.store, self.exposure_fn, now=now)
        except Exception as e:
            cycle.note = f"закрытие прогнозов не выполнено: {type(e).__name__}: {e}"

        # 4б. закрытые цепочки возвращаем в причинный граф. Без этого шага петля
        #     обучения существовала бы только на бумаге: исходы копились бы, а
        #     граф о них не узнавал никогда.
        if cycle.settled:
            try:
                cycle.learned = self._feed_causal_graph()
            except Exception as e:
                cycle.learned = {"error": f"{type(e).__name__}: {e}"}

        # 4в. по тем же закрытым парам пишутся цепочки «прогноз — факт —
        #     причина»: слова к числам. Формулирует локальная модель, если она
        #     есть; нет — детерминированный разбор расхождения, с честной
        #     пометкой автора в каждой записи. Срыв этого шага не трогает
        #     ни закрытие, ни обучение: цепочки — надстройка.
        if cycle.settled:
            try:
                from .macro import ffc as _ffc
                cycle.ffc = _ffc.record_chains(cycle.settled)
            except Exception as e:
                cycle.ffc = {"error": f"{type(e).__name__}: {e}"}

        # 5. и отдаём наружу ОБОБЩЕНИЯ — только если адрес узла реально задан.
        #    Платформа никуда не «звонит» сама по себе, пока её не попросили.
        if self.sync_endpoint and self.post_fn is not None:
            try:
                # очередь пуста -> даже срез клиента не собираем: на большом
                # леджере это чтение всех записей приёма каждые 15 минут ради
                # того, чтобы ничего не отправить
                if self.store.unsynced_pairs():
                    cycle.synced = _sync.flush(
                        self.store, self.exposure_fn(), self.post_fn,
                        endpoint=self.sync_endpoint, token=self.sync_token,
                        client_id=self.client_id)
            except Exception as e:
                cycle.synced = {"reachable": False,
                                "error": f"{type(e).__name__}: {e}"}

        due = self._due_sources()
        if due:
            res = _sources.collect(due, self.fetch_fn, self.credentials)
            for s in due:
                self._last_collected[s.key] = now
            cycle.collected = len(res.items)
            cycle.skipped_sources = dict(res.skipped)
            cycle.failed_sources = dict(res.failed)

            hints = {s.key: list(s.scope_hint) for s in self.sources if s.scope_hint}
            events = _extract.extract_many(res.items, scope_hints=hints)
            cycle.events = len(events)
            actionable = [e for e in events if e.is_actionable]
            self._last_actionable = list(actionable)
        else:
            # Источники опрошены недавно — но это НЕ причина ничего не делать.
            # Сопоставление внешних событий с данными клиента раньше стояло за
            # сбором новостей, и на свежей установке получалась щель: при
            # старте данных клиента ещё нет (цикл выходит на «сводить не с
            # чем»), а сразу после подключения источники «не подошли по
            # расписанию» — и цикл выходил ещё раньше, даже не пытаясь.
            # Первое предупреждение появлялось только через интервал опроса,
            # до часа, и всё это время платформа отвечала «внешняя обстановка
            # ещё не собрана», хотя повестка давно лежала в памяти.
            actionable = list(self._last_actionable)
            cycle.note = ("источники опрошены недавно — сопоставляем уже "
                          "собранную повестку, не дожидаясь следующего опроса")
        cycle.actionable = len(actionable)
        if not actionable:
            return cycle

        exposure = self.exposure_fn()
        if exposure.is_empty:
            cycle.note = ("нет подключённых данных клиента — сводить макро-события "
                          "не с чем; предупреждения не выпускаются")
            return cycle

        pairs = _correlate.correlate_many(actionable, exposure)
        cycle.correlated = len(pairs)
        advisories = _recommend.advise(pairs, exposure, now=now)

        fresh = [a for a in advisories if a.advisory_id not in self._seen_advisories]
        for a in fresh:
            self._seen_advisories.add(a.advisory_id)
        cycle.advisories = fresh

        by_id = {e.event_id: e for e in actionable}
        for a in fresh:
            if self._event_sink is not None:
                try:
                    self._event_sink(by_id.get(a.event_id), a)
                except Exception:
                    pass      # доставка в ленту не должна ронять контур
            p = to_prediction(a, exposure, now=now)
            if p is not None:
                self.store.append_prediction(p)
                cycle.predictions += 1
        return cycle

    def _feed_causal_graph(self) -> Dict[str, Any]:
        """Довести накопленные цепочки до АКТИВНОГО графа — кандидатами.

        ``feed_causal_graph`` только стейджит механизмы; если их никуда не
        положить, они исчезают вместе с объектом, и «обратная связь в причинный
        граф» остаётся словами. Здесь они ДОБАВЛЯЮТСЯ к активной версии
        (``active + новые``), а не заменяют её — публикация одним лишь новым
        механизмом стёрла бы весь граф.

        Безопасно ровно потому, что они ``candidate``: на выдачу такой механизм
        не влияет (``lenses._ACTIVE_TIERS``), до ``reference`` его поднимают
        предохранители, до ``promoted`` — реальные исходы леджера. Контур
        приносит наблюдение, а не право считаться знанием.
        """
        res = feed_causal_graph(self.store)
        staged = res.get("staged") or []
        if not staged:
            return {"claims": len(res.get("claims") or []), "added": 0}
        from .brain.stores import MechanismStore
        from .brain import safeguards
        ms = self.mechanism_store or MechanismStore()
        active = ms.load_active()
        known = {m.id for m in active}
        fresh = [m for m in staged if m.id not in known]
        if not fresh:
            return {"claims": len(res.get("claims") or []), "added": 0,
                    "note": "эти механизмы уже в графе"}
        # L3-гейт РОВНО на своих механизмах. Без него кандидат ложился в граф и
        # замерзал там навсегда: в рантайме платформы ``screen_and_publish`` не
        # вызывает никто, то есть лестница уверенности не двигалась ни для кого.
        # Скринится только принесённое этим контуром: ``screen_mechanism`` трогает
        # исключительно candidate, чужие reference/promoted не затрагиваются, а
        # прогонять гейт по всем 9,5 тыс. чужих кандидатов разом — не решение
        # макро-контура.
        screened = [safeguards.screen_mechanism(m) for m in fresh]
        version = ms.publish(active + screened)
        return {"claims": len(res.get("claims") or []), "added": len(screened),
                "version": version,
                "by_confidence": {c: sum(1 for m in screened if m.confidence == c)
                                  for c in sorted({m.confidence for m in screened})}}

    # -- поток -------------------------------------------------------------
    def start(self, wake_interval: float = 300.0) -> None:
        if self._thread is not None:
            return
        self._stop_flag.clear()

        def loop():
            while not self._stop_flag.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass      # один сбойный проход не убивает контур навсегда
                self._stop_flag.wait(wake_interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_flag.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


def advisory_to_event(event: Any, advisory: Any) -> Dict[str, Any]:
    """Предупреждение в форме записи ленты событий (``iki.events.WorldEvent``).

    Отдельного канала уведомлений не заводим: у платформы уже есть лента,
    которую человек смотрит, и её же читает интерфейс. Рекомендация кладётся
    в то же поле ``recommendation``, что использует тактический пересчёт.

    Поля ``assessment``/``recommendation`` заполняются ОБЯЗАТЕЛЬНО: карточка
    события в интерфейсе читает именно их (это контракт тактического сигнала
    ``autoscan.Signal``). Без них макро-предупреждение выглядело бы в ленте
    пустым — заголовок есть, «есть рекомендация» написано, а внутри ничего,
    то есть самое ценное (уязвимость, деньги, шаги) до человека не доходило бы.
    """
    rec = advisory.to_dict()
    rec["assessment"] = "; ".join(advisory.vulnerability)
    rec["recommendation"] = (advisory.actions[0] if advisory.actions else "")
    return {"event_id": f"macro_{advisory.advisory_id}",
            "ts": advisory.created_at,
            "headline": advisory.headline,
            "summary": (advisory.vulnerability[0] if advisory.vulnerability else ""),
            "source_key": (getattr(event, "source_key", "") if event else ""),
            "link": (getattr(event, "link", "") if event else ""),
            "root_key": None,
            "recommendation": rec}


__all__ = ["MacroDaemon", "MacroCycle", "DEFAULT_INTERVALS", "advisory_to_event"]
