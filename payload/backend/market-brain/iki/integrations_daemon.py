# -*- coding: utf-8 -*-
"""Автономная синхронизация подключённых систем клиента — второй по-настоящему
автономный контур платформы (первый — :mod:`iki.events_daemon`, для мировых
новостей).

До этого модуля ``IntegrationHub.sync`` вызывался ТОЛЬКО по нажатию кнопки в
интерфейсе (``POST /api/sources/sync``) — то самое «легко забыть», о котором
предупреждал владелец продукта: если руководитель бизнеса не зайдёт и не
нажмёт «обновить», данные о собственном бизнесе в платформе устаревают молча.

Архитектура — прямое зеркало ``EventsDaemon`` (тот же цикл, та же дисциплина
изоляции сбоев), а не ``wde/scheduler.py`` (тот вообще ничего не запускает
сам — см. распоряжение проекта). Разница только в единице работы: там —
источник новостей, здесь — сохранённый :class:`iki.integrations.schema.IntegrationBinding`
(подключение клиента к его CRM/ERP/складу/аналитике).

Тестируемость: ``run_once()`` — чистая функция от инъецированных секретов/
транспортов (через ``IntegrationStore``/``SecretStore``), без сна и без
потока. ``start()``/``stop()`` — тонкая обёртка потоком поверх неё, для
рантайма (тот же контракт, что у ``EventsDaemon``)."""

from __future__ import annotations

import os as _os
import threading
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional

from .integrations import IntegrationBinding, IntegrationHub, directory
from .integrations.secrets import SecretStore
from .integrations.store import IntegrationStore
from .integrations.transports import build_transport

#: интервалы обновления по КАТЕГОРИИ платформы, секунд — та же идея, что
#: DEFAULT_INTERVALS в events_daemon.py: быстро меняющиеся источники (CRM,
#: продуктовая аналитика) — чаще, объёмные складские/учётные системы — реже
#: (полная выгрузка ERP/склада тяжелее и не меняется поминутно).
DEFAULT_INTERVALS: Dict[str, float] = {
    "crm": 2 * 3600.0,
    "analytics": 2 * 3600.0,
    "social": 4 * 3600.0,
    "saas": 4 * 3600.0,
    "spreadsheet": 6 * 3600.0,
    "storage": 6 * 3600.0,
    "erp": 12 * 3600.0,
    "warehouse": 12 * 3600.0,
    "webhook": 0.0,          # push-источник — опрашивать нечего, транспорта нет
    # -- расширение 2026-07-27: отрасли за пределами банка/розницы ----------
    "pos": 2 * 3600.0,           # касса — меняется в течение дня, как CRM
    "ecommerce": 2 * 3600.0,     # заказы маркетплейса — как CRM
    "industrial_iot": 1 * 3600.0,  # телеметрия завода — чаще всего остального
    "accounting": 12 * 3600.0,   # бухгалтерия — как ERP, не меняется поминутно
    "hr": 24 * 3600.0,           # кадры — меняются редко
    "core_banking": 12 * 3600.0,
    "logistics": 6 * 3600.0,
    "healthcare": 12 * 3600.0,
    "telecom": 6 * 3600.0,
    "insurance": 12 * 3600.0,
    "real_estate": 24 * 3600.0,
    "government": 24 * 3600.0,
    "public": 24 * 3600.0,
    "_default": 6 * 3600.0,
}


class IntegrationsDaemon:
    """Фоновая синхронизация всех включённых биндингов клиента -> леджер приёма.

    Один процесс, один экземпляр — как ``EventsDaemon``. Секрет каждого
    биндинга резолвится по хэндлу (``SecretStore``) только в момент прохода,
    нигде не хранится в памяти дольше одного вызова ``sync``."""

    def __init__(self, store: Optional[IntegrationStore] = None,
                 secrets: Optional[SecretStore] = None,
                 hub: Optional[IntegrationHub] = None,
                 intervals: Optional[Dict[str, float]] = None,
                 clock: Callable[[], float] = time.time,
                 on_report: Optional[Callable[[str, dict], None]] = None,
                 transport_kwargs: Optional[Dict[str, object]] = None,
                 industry_store: Any = None,
                 после_прохода: Optional[Callable[[], None]] = None):
        self.store = store if store is not None else IntegrationStore()
        self.secrets = secrets if secrets is not None else SecretStore()
        self.hub = hub if hub is not None else IntegrationHub(store=self.store)
        self.intervals = dict(intervals) if intervals else dict(DEFAULT_INTERVALS)
        self._clock = clock
        self._last_synced: Dict[str, float] = {}
        self._on_report = on_report
        #: доп. параметры для build_transport (напр. fetch_fn/reader в тестах,
        #: чтобы не ходить в реальную сеть — тот же приём, что fetch_fn у
        #: EventsDaemon).
        self._transport_kwargs = dict(transport_kwargs or {})
        #: необязательный iki.industry_store.IndustryStore -- если передан,
        #: биндинги, помеченные target_object_type="industry_asset"/
        #: "industry_supplier", автоматически наполняют предиктивное
        #: обслуживание без ручного ввода формой (Фаза F: глубина внутренних
        #: данных). Инъектируется, не импортируется на уровне модуля -- этот
        #: демон не должен требовать industry_store.py без необходимости.
        self._industry_store = industry_store
        #: что сделать после каждого прохода потока — сервер сверяет здоровье
        #: источников и пишет переходы в красное в журнал (09.10.2026, этап 1
        #: ТЗ приёма): ошибка источника жила только в sync_log и на экране.
        self._после_прохода = после_прохода
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()

    def _interval_for(self, category: str) -> float:
        return self.intervals.get(category, self.intervals["_default"])

    def _due_bindings(self) -> List[dict]:
        now = self._clock()
        due = []
        for rec in self.store.bindings():
            if not rec.get("enabled", True):
                continue
            try:
                platform = directory.get_platform(rec.get("platform_key", ""))
            except KeyError:
                continue                       # платформа исчезла из каталога -- пропускаем, не падаем
            interval = self._interval_for(platform.category)
            if interval <= 0:
                continue                       # push-источник (webhook) -- опрашивать нечего
            last = self._last_synced.get(rec["binding_id"])
            if last is None or (now - last) >= interval:
                due.append(rec)
        return due

    def run_once(self) -> List[dict]:
        """Один проход: синхронизировать все биндинги, чей интервал истёк.

        Возвращает список итогов (``{binding_id, ok, accepted, rejected,
        error}``) этого прохода. Сбой ОДНОГО подключения (недоступен API,
        неверный секрет, драйвер БД не установлен) не должен остановить
        синхронизацию остальных — та же дисциплина изоляции, что у
        ``EventsDaemon.run_once``."""
        now = self._clock()
        results: List[dict] = []
        for rec in self._due_bindings():
            bid = rec["binding_id"]
            self._last_synced[bid] = now       # помечаем "попытались" даже при сбое --
            outcome = self._sync_one(rec, now)  # иначе постоянно недоступный источник
            results.append(outcome)             # опрашивался бы на каждом проходе демона
            if self._on_report:
                self._on_report(bid, outcome)
        if any(r.get("accepted") for r in results):
            self._после_приёма()
        return results

    def _после_приёма(self) -> None:
        """Опознание отрасли/ведомства фоном (07.10.2026, ревью, дефект 1).

        Только для хранилища платформы по умолчанию: фоновое опознание читает
        журнал ``IntegrationStore()``, и демон с чужим (проверочным)
        хранилищем не должен будить пересчёт по настоящим данным."""
        try:
            from . import config as _config
            if Path(self.store.root).resolve() != Path(_config.integrations_dir()).resolve():
                return
            from .после_приёма import опознать_после_приёма
            опознать_после_приёма()
        except Exception:                                    # noqa: BLE001
            pass

    def _sync_one(self, rec: dict, now: float) -> dict:
        bid = rec["binding_id"]
        # Отраслевой набор загружается напрямую, файла за ним нет. Демон
        # честно пытался его синхронизировать, не находил источника и писал
        # ошибку — шесть красных отметок на экране данных при том, что все
        # шесть систем работают и вся платформа считает по ним. Красная
        # отметка рядом с исправной системой хуже её отсутствия: она
        # заставляет искать поломку там, где её нет.
        # Наблюдаемая папка (этап 5 ТЗ приёма): её файлы принимает наблюдатель —
        # с проверкой повтора и структуры. Отметки в журнале заходов здесь нет:
        # «обновлено» без нового файла спрятало бы, что файлы перестали приходить.
        from .integrations.папки import это_папка
        if это_папка(rec.get("endpoint", "")):
            return {"binding_id": bid, "ok": True, "accepted": 0, "rejected": 0,
                    "error": "", "пропущено": "наблюдаемая папка"}
        if str(rec.get("endpoint", "")).startswith(("reference://", "demo://")):
            self.store.append_sync_log(bid, ok=True, accepted=0, rejected=0,
                                       error="", at=now)
            return {"binding_id": bid, "ok": True, "accepted": 0,
                    "rejected": 0, "error": ""}

        # НЕИЗМЕНИВШИЙСЯ ФАЙЛ НЕ ПРИНИМАЕТСЯ ЗАНОВО.
        #
        # ЗАМЕР, ИЗ-ЗА КОТОРОГО ЭТО ЗАВЕДЕНО. Демон принимал все источники
        # безусловно, на каждом проходе. Тридцать пять выгрузок по семь тысяч
        # строк — это 245 000 записей, дописываемых в журнал ЗАНОВО каждый
        # раз. В журнале приёма оказалось 497 679 строк при 245 000 разных
        # ключей: ровно два прогона одних и тех же данных, и дальше он рос бы
        # так же.
        #
        # Цена этого видна на экране. Разбор журнала стоит 32 секунды (223 МБ),
        # а кэш схлопнутого итога обесценивается любой дописью. Проверено:
        # страница «Где течёт» отвечала 13–21 секунду НА КАЖДОМ заходе, потому
        # что демон успевал дописать журнал между запросами.
        #
        # Ничего при этом не теряется: ключ записи (pk) выводится из
        # содержимого строки, поэтому повторный приём неизменного файла даёт
        # ТЕ ЖЕ ключи и схлопывается в то же самое. То есть работа делалась,
        # журнал рос, а знание не менялось.
        #
        # Отпечаток — размер и время правки, он же кладётся в журнал заходов:
        # отдельный файл состояния тут не нужен, а после перезапуска (на этой
        # машине питание пропадает раз в двое суток) отпечаток находится в
        # журнале и лишнего приёма не случается.
        отпечаток = self._отпечаток_файла(rec.get("endpoint", ""))
        if отпечаток and отпечаток == self._прежний_отпечаток(bid):
            self.store.append_sync_log(bid, ok=True, accepted=0, rejected=0,
                                       note=отпечаток, error="", at=now)
            return {"binding_id": bid, "ok": True, "accepted": 0,
                    "rejected": 0, "error": "",
                    "note": "файл не изменился — принимать заново нечего"}
        try:
            platform = directory.get_platform(rec.get("platform_key", ""))
            binding = IntegrationBinding.from_dict(rec)
            if not binding.field_map:
                outcome = {"binding_id": bid, "ok": False, "accepted": 0,
                          "rejected": 0, "error": "не заданы поля для импорта"}
            else:
                secret = self.secrets.get(rec.get("credentials_ref", "")) or ""
                transport = build_transport(platform.transport, secret=secret,
                                            endpoint=binding.endpoint,
                                            **self._transport_kwargs)
                if transport is None:
                    outcome = {"binding_id": bid, "ok": False, "accepted": 0,
                              "rejected": 0, "error": "push-источник, транспорта нет"}
                else:
                    # Записи отчёта копятся (O(строк)) только когда их
                    # читает отраслевая панель; иначе — обычный вызов, и
                    # заглушка хаба в проверках его тоже понимает.
                    if self._industry_store is not None:
                        report = self.hub.sync(binding, transport,
                                               собирать_записи=True)
                    else:
                        report = self.hub.sync(binding, transport)
                    outcome = {"binding_id": bid, "ok": True,
                              "accepted": report.accepted, "rejected": report.rejected,
                              "error": ""}
                    if getattr(report, "truncated", False):
                        # Принятое лежит в журнале, но таблица — не целиком:
                        # заход честно ошибочный, чтобы источник покраснел.
                        outcome["ok"] = False
                        outcome["error"] = report.note.split("; ВНИМАНИЕ: ", 1)[-1]
                    # СВЕРКА (этап 3 ТЗ приёма): у инкрементного подключения раз
                    # в сутки (или раз в N заходов) — полное чтение источника и
                    # сверка счёта и контрольной суммы с журналом. Удаления и
                    # правки задним числом видны в плашке здоровья источников.
                    from .integrations import инкремент
                    if (инкремент.режим(binding, platform, transport)
                            and hasattr(self.store, "состояние_инкремента")
                            and инкремент.пора_сверять(self.store.состояние_инкремента(bid), now)):
                        try:
                            outcome["сверка"] = инкремент.сверить(
                                binding, transport, self.store, hub=self.hub, сейчас=now)
                        except Exception as e:                       # noqa: BLE001
                            outcome["сверка_ошибка"] = f"{type(e).__name__}: {e}"
                    if self._industry_store is not None and report.accepted:
                        try:
                            self._industry_store.sync_from_ingest(
                                [r.to_dict() for r in report.records], self.store)
                        except Exception:
                            pass   # риск-панель просто не обновится этим проходом, демон жив
        except Exception as e:                  # источник недоступен/секрет невалиден/
            outcome = {"binding_id": bid, "ok": False, "accepted": 0,  # драйвер не стоит --
                      "rejected": 0, "error": str(e)}                  # не роняем демон
        # Отпечаток кладётся ТОЛЬКО при удачном приёме: после сбоя источник
        # обязан быть опрошен снова, иначе один неудачный заход навсегда
        # объявил бы файл принятым.
        self.store.append_sync_log(
            bid, ok=outcome["ok"], accepted=outcome["accepted"],
            rejected=outcome["rejected"],
            note=(отпечаток if (отпечаток and outcome["ok"]) else ""),
            error=outcome["error"], at=now)
        return outcome

    @staticmethod
    def _отпечаток_файла(endpoint: str) -> str:
        """Размер и время правки файла-источника, строкой.

        Пустая строка означает «отпечаток снять не удалось» — не файл, нет
        доступа, сетевой источник. Тогда приём идёт как раньше: пропускать
        источник, о котором ничего не известно, нельзя.
        """
        путь = str(endpoint or "")
        if not путь or "://" in путь:
            return ""
        try:
            с = _os.stat(путь)
        except OSError:
            return ""
        return "файл:%d:%d" % (с.st_size, с.st_mtime_ns)

    def _прежний_отпечаток(self, bid: str) -> str:
        """Отпечаток файла при последнем удачном приёме этого источника."""
        try:
            заходы = self.store.sync_log(bid, limit=50)
        except Exception:
            return ""
        for з in reversed(заходы):
            если = str(з.get("note") or "")
            if з.get("ok") and если.startswith("файл:"):
                return если
        return ""

    # -- управление потоком (рантайм; тесты используют run_once() напрямую) --
    def start(self, wake_interval: float = 300.0) -> None:
        if self._thread is not None:
            return
        self._stop_flag.clear()

        def loop():
            while not self._stop_flag.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass   # один сбойный проход не должен убить демон навсегда
                if self._после_прохода is not None:
                    try:
                        self._после_прохода()
                    except Exception:
                        pass   # сводка здоровья — надстройка, демон жив без неё
                self._stop_flag.wait(wake_interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_flag.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


__all__ = ["IntegrationsDaemon", "DEFAULT_INTERVALS"]
