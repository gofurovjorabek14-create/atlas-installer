# -*- coding: utf-8 -*-
"""Фоновый контур ускоренного обучения: история + обмен знанием с ядром.

Делает две вещи, которые раньше требовали человека и потому не происходили:

1. **Прогоняет историю.** Один раз на установку: 2000 → 2026 отрезками по пять
   лет. Результат — знание, вошедшее в граф кандидатами, и статистика
   собственных систематических ошибок. Повторно не гоняется: архив не меняется,
   и второй прогон дал бы те же выводы, только удвоив опору на ровном месте —
   то есть подделал бы уверенность.
2. **Обменивается с ядром.** Отдаёт накопленное знание, принимает свод сети.
   Адрес ядра не задан — контур молчит и никуда не обращается.

Запуск истории идёт в ФОНЕ и не блокирует старт сервера: прогон читает архив и
считает, это секунды-минуты, но платформа обязана отвечать сразу.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import config

#: как часто обмениваться с ядром. Раз в 6 часов: знание накапливается медленно
#: (нужны закрытые исходы), чаще ходить незачем.
DEFAULT_INTERVAL = 6 * 3600.0

#: отметка о том, что история уже прожита. Файл, а не флаг в памяти: перезапуск
#: сервера не должен запускать двадцать шесть лет заново.
_DONE_MARKER = "history.done"


@dataclass
class HistoryReport:
    """Итог прогона истории — с пробелами напоказ."""
    ran: bool = False
    segments: int = 0
    forecasts: int = 0
    resolved: int = 0
    knowledge: int = 0
    mechanisms_added: int = 0
    note: str = ""
    warnings: List[str] = field(default_factory=list)
    #: ряды, по которым шло обучение — прямой ответ на «чему именно училось»
    series: List[str] = field(default_factory=list)
    #: откуда взялись настоящие числа и сколько их
    sources: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"ran": self.ran, "segments": self.segments,
                "forecasts": self.forecasts, "resolved": self.resolved,
                "knowledge": self.knowledge,
                "mechanisms_added": self.mechanisms_added,
                "note": self.note, "warnings": list(self.warnings),
                "series": list(self.series), "sources": dict(self.sources)}


class LearningHistoryDaemon:
    """Ускоренное обучение на истории + федеративный обмен."""

    def __init__(self, *, archive: Any = None, core_client: Any = None,
                 mechanism_store: Any = None,
                 post_fn: Optional[Callable] = None,
                 endpoint: Optional[str] = None,
                 token: Optional[str] = None,
                 industry: str = "",
                 clock: Callable[[], float] = time.time):
        self._archive = archive
        self._client = core_client
        self.mechanism_store = mechanism_store
        self.endpoint = config.core_endpoint() if endpoint is None else endpoint
        self.token = config.core_token() if token is None else token
        self.industry = industry
        self.post_fn = post_fn
        self._clock = clock
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self.last_history: Optional[HistoryReport] = None

    # -- ленивые зависимости ----------------------------------------------
    def archive(self):
        if self._archive is None:
            from .learning.archive import HistoricalArchive
            self._archive = HistoricalArchive()
        return self._archive

    def client(self):
        if self._client is None:
            from .learning.federation import FederationClient
            self._client = FederationClient()
        return self._client

    def store(self):
        if self.mechanism_store is None:
            from .brain.stores import MechanismStore
            self.mechanism_store = MechanismStore()
        return self.mechanism_store

    # -- история -----------------------------------------------------------
    @property
    def _marker(self):
        return config.history_dir() / _DONE_MARKER

    def already_ran(self) -> bool:
        return self._marker.exists()

    def run_history(self, *, force: bool = False) -> HistoryReport:
        """Прожить историю один раз и внести выученное в граф КАНДИДАТАМИ."""
        rep = HistoryReport()
        if self.already_ran() and not force:
            rep.note = "история уже прожита на этой установке"
            # Отметить это и в СОСТОЯНИИ, иначе индикатор эпохи навсегда
            # застревает на «проживание ещё не начиналось». Именно так и
            # выглядела установка, прожившая историю СТАРОЙ версией: отметка
            # о прогоне осталась, состояния для индикатора не было, и человек
            # видел ноль процентов на давно законченной работе.
            try:
                from .learning import progress
                from .learning.archive import ARCHIVE_END, ARCHIVE_START, segments
                if progress.read().get("phase") in (None, "", progress.IDLE):
                    tracker = progress.ProgressTracker(clock=self._clock)
                    tracker.begin(segments(ARCHIVE_START, ARCHIVE_END),
                                  start=ARCHIVE_START, end=ARCHIVE_END)
                    tracker.finish("история была прожита ранее — подробности "
                                   "прогона не сохранились, повторно она не "
                                   "запускается: архив не менялся")
            except Exception:
                pass        # индикатор не имеет права мешать работе
            return rep

        from .learning import progress, seed_history
        from .learning.archive import ARCHIVE_END, ARCHIVE_START, segments
        from .learning.simulation import HistoricalSimulation

        arc = self.archive()
        if len(arc) == 0:
            # архив пуст → заливаем опорный корпус. Он честно помечен
            # source_ref=seed:хроника, и по нему видно, где данные опорные, а
            # где загружены из настоящего источника.
            seed_history.install(arc)
        rep.sources = self._load_real_series(arc)

        tracker = progress.ProgressTracker(clock=self._clock)
        tracker.begin(segments(ARCHIVE_START, ARCHIVE_END),
                      start=ARCHIVE_START, end=ARCHIVE_END)
        sim = HistoricalSimulation(
            arc, industry=self.industry,
            on_moment=tracker.at_moment,
            on_segment_start=tracker.enter_segment,
            on_segment_done=lambda i, seg: tracker.finish_segment(
                i, forecasts=seg.forecasts, resolved=seg.resolved))
        try:
            res = sim.run()
        except Exception as e:
            # срыв обязан быть видимым: молча оставленное «идёт работа» ждало бы
            # вечно, а «не начиналось» соврало бы, что прогон не запускали
            tracker.fail(f"{type(e).__name__}: {e}")
            raise
        tracker.finish(res.note)
        rep.series = list(res.series)
        rep.ran = True
        rep.segments = len(res.segments)
        rep.forecasts = res.total_forecasts
        rep.resolved = res.total_resolved
        rep.knowledge = len(res.knowledge)
        rep.note = res.note
        rep.warnings = [s["warning"] for s in res.segments if s.get("warning")]

        rep.mechanisms_added = self._publish(sim._to_mechanisms(res.knowledge))
        self._remember(res)
        self._marker.parent.mkdir(parents=True, exist_ok=True)
        self._marker.write_text(str(self._clock()), encoding="utf-8")
        self.last_history = rep
        return rep

    def _load_real_series(self, archive: Any) -> Dict[str, Any]:
        """Долить в архив настоящие числовые ряды из открытых источников.

        Без рядов прогон превращается в упражнение: прогнозы выпускаются, а
        валидатор на каждый отвечает «значение неизвестно». Хроника событий
        этого не лечит — ряды нельзя вспомнить, их можно только взять у
        источника.

        Сеть недоступна — не беда и не ошибка: берётся кэш, а если и его нет,
        обучение идёт на одной хронике. Это видно в сводке, а не замалчивается.
        """
        try:
            from .learning.sources import worldbank
            return worldbank.install(archive,
                                     allow_network=config.history_fetch_default())
        except Exception as e:
            return {"source": "нет данных", "fetched": 0, "added": 0,
                    "note": f"загрузка рядов не выполнена: {type(e).__name__}: {e}"}

    def _publish(self, mechanisms: List[Any]) -> int:
        """Добавить выученное к активному графу, не затирая его.

        Публикация одним лишь новым механизмом стёрла бы весь граф — поэтому
        ``active + новые``. Безопасно ровно потому, что новые — ``candidate``:
        на выдачу они не влияют, пока не пройдут предохранители.
        """
        if not mechanisms:
            return 0
        try:
            store = self.store()
            active = store.load_active()
            known = {m.id for m in active}
            fresh = [m for m in mechanisms if m.id not in known]
            if not fresh:
                return 0
            store.publish(active + fresh)
            return len(fresh)
        except Exception:
            return 0

    def _remember(self, res: Any) -> None:
        """Поставить выученное в очередь на отправку в ядро."""
        try:
            from .learning.knowledge import Knowledge
            self.client().enqueue([Knowledge.from_dict(k) for k in res.knowledge])
        except Exception:
            pass

    # -- обмен -------------------------------------------------------------
    def sync_core(self) -> Dict[str, Any]:
        """Отдать знание и принять свод сети. Адреса нет — молчим."""
        if not self.endpoint:
            return {"skipped": "адрес ядра не задан (IKI_CORE_ENDPOINT)"}
        client = self.client()
        post = self.post_fn
        secret = config.core_secret()
        if post is None:
            from .learning.transport import http_post_json, sealed_post
            base = http_post_json
        else:
            from .learning.transport import sealed_post
            base = post
        if secret:
            # запечатывание поверх HTTPS: TLS закрывает канал, печать — само
            # содержимое, на случай если канал оканчивается раньше получателя
            def post(endpoint, payload, token="", *, timeout=20.0, _b=base):
                return sealed_post(endpoint, payload, token, secret=secret,
                                   sender=client.client_id, post_fn=_b,
                                   timeout=timeout)
        else:
            post = base
        res = client.sync(post, endpoint=self.endpoint, token=self.token)
        adopted = self._publish(client.adopt())
        out = res.to_dict()
        out["adopted"] = adopted
        return out

    # -- проход ------------------------------------------------------------
    def run_once(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        try:
            if config.historical_learning_default():
                out["history"] = self.run_history().to_dict()
        except Exception as e:
            out["history"] = {"error": f"{type(e).__name__}: {e}"}
        try:
            if config.federation_default():
                out["federation"] = self.sync_core()
        except Exception as e:
            out["federation"] = {"error": f"{type(e).__name__}: {e}"}
        return out

    # -- поток -------------------------------------------------------------
    def start(self, wake_interval: float = DEFAULT_INTERVAL) -> None:
        if self._thread is not None:
            return
        self._stop_flag.clear()

        def loop():
            while not self._stop_flag.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass      # сбойный проход не убивает обучение навсегда
                self._stop_flag.wait(wake_interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_flag.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


__all__ = ["LearningHistoryDaemon", "HistoryReport", "DEFAULT_INTERVAL"]
