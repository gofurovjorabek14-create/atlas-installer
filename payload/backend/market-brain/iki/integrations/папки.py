# -*- coding: utf-8 -*-
"""Наблюдение за папками (09.10.2026, этап 5 ТЗ приёма; флаг ``IKI_FOLDER_WATCH``,
по умолчанию выключен).

ЗАЧЕМ. Филиалы присылают Excel и отчёты, а загружать их должен был человек.
Теперь: файл положили в папку (и сетевую, ``\\\\сервер\\общая``) — наблюдатель
дожидается, пока он допишется, проверяет, что это не повтор и что структура та
же, принимает его через ``приём_любого.py`` по сохранённой привязке папки и
ставит онтологию на пересборку. Ничего не удаляется; перемещение принятого — только
если клиент сам включил «в подпапку «Принято»».

ТРИ РЕШЕНИЯ, НА КОТОРЫХ ЭТО СТОИТ.

1. **Своё подключение у каждого файла.** Журнал файлового источника показывает
   только ПОСЛЕДНЮЮ партию (файл читается целиком при каждом приёме, см.
   ``store._окна_партий``). Одна привязка на всю папку означала бы, что второй
   файл скрывает первый, а файл поменьше считается недописанным. Поэтому файл —
   своё подключение по образцу привязки папки: исправленный файл с тем же
   именем заменяет свою прежнюю версию, новые файлы копятся.
2. **Повтор узнаётся по хешу содержимого**, а не по имени: тот же отчёт,
   присланный второй раз под другим именем, не принимается дважды.
3. **Смена структуры — не молча.** Пропала или появилась колонка против
   образца — файл не принимается, а уходит в «ждёт подтверждения» с причиной
   словами; папка краснеет в плашке здоровья (этап 1). Человек принимает (и
   новая структура становится нормой) или отклоняет.

Состояние папки (ждёт подтверждения, недоступна, сколько принято) несёт
подключение самой папки (адрес ``папка://<ид>``); файловые подключения
(``папка://<ид>/<файл>``) в список и в плашку не выносятся. Фоновая
синхронизация (``integrations_daemon``) такие адреса пропускает: файлы папки
принимает только наблюдатель — иначе изменённый файл ушёл бы в обход проверки
структуры.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..wde.model import content_hash
from .schema import ConsentScope, IntegrationBinding
from .store import IntegrationStore

АДРЕС = "папка://"
ПРИНЯТО = "Принято"
#: Служебные и недописанные файлы: блокировка Excel («~$»), скрытые, загрузки.
_СЛУЖЕБНЫЕ_НАЧАЛА = ("~$", "~", ".")
_СЛУЖЕБНЫЕ_КОНЦЫ = (".tmp", ".part", ".crdownload", ".partial", ".lock", ".download")
#: Не чаще раза в столько секунд онтология пересобирается после принятых файлов.
ОНТОЛОГИЯ_НЕ_ЧАЩЕ = 30.0


def включено() -> bool:
    from .. import config
    return config.folder_watch_default()


def ид_наблюдения(папка: str) -> str:
    return "w_" + hashlib.sha1(os.path.normcase(os.path.abspath(папка)).encode("utf-8")).hexdigest()[:12]


def это_папка(endpoint: str) -> bool:
    return str(endpoint or "").startswith(АДРЕС)


def это_файл_папки(endpoint: str) -> bool:
    """Файловое подключение наблюдаемой папки (``папка://<ид>/<файл>``)."""
    return это_папка(endpoint) and "/" in str(endpoint)[len(АДРЕС):]


def _расширения() -> Tuple[str, ...]:
    from ..приём_любого import РАСШИРЕНИЯ_ТАБЛИЦ
    return РАСШИРЕНИЯ_ТАБЛИЦ


# ------------------------------------------------------------------ структура
def _ключ(имя: Any) -> str:
    from .governance import _ключ_колонки
    return _ключ_колонки(имя)


def структура(путь: str, предел: int = 200) -> List[str]:
    """Колонки файла по первым строкам — в порядке первого появления."""
    from ..приём_любого import строки
    колонки: Dict[str, None] = {}
    for с in строки(путь, max_rows=предел):
        for к in с:
            колонки.setdefault(str(к), None)
    return list(колонки)


def сравнить(ожидаемая: List[str], есть: List[str]) -> Dict[str, List[str]]:
    """Что пропало и что появилось против образца — по смыслу имени колонки
    (пробелы и регистр не в счёт: та же чистка, что у приёма)."""
    было = {_ключ(к): к for к in ожидаемая}
    стало = {_ключ(к): к for к in есть}
    return {"пропали": [было[к] for к in было if к not in стало],
            "появились": [стало[к] for к in стало if к not in было]}


def словами(расх: Dict[str, List[str]]) -> str:
    части = []
    for ключ, одна, много in (("пропали", "пропала колонка", "пропали колонки"),
                              ("появились", "появилась колонка", "появились колонки")):
        имена = расх.get(ключ) or []
        if имена:
            части.append(f"{одна if len(имена) == 1 else много} "
                         + ", ".join(f"«{и}»" for и in имена[:8])
                         + (f" и ещё {len(имена) - 8}" if len(имена) > 8 else ""))
    return "; ".join(части)


def хеш_файла(путь: str) -> str:
    h = hashlib.sha256()
    with open(путь, "rb") as f:
        for кусок in iter(lambda: f.read(1 << 20), b""):
            h.update(кусок)
    return h.hexdigest()


# --------------------------------------------------------------- журнал папки
#: Состояния, которые РЕШАЮТ судьбу содержимого. «Повтор» и «ошибка» — лишь
#: отметки о попытке: учитывай их, третья копия принятого файла прошла бы
#: как новая (последней по хешу оказалась бы запись «повтор»).
РЕШАЮЩИЕ = ("принят", "ждёт", "отклонён")


def _последние_по_хешу(store: Any, наблюдение_id: str) -> Dict[str, Dict[str, Any]]:
    """Решённое состояние каждого содержимого (хеша) в папке: последнее решение."""
    итог: Dict[str, Dict[str, Any]] = {}
    for r in store.файлы_папки(наблюдение_id):
        if r.get("хеш") and r.get("статус") in РЕШАЮЩИЕ:
            итог[r["хеш"]] = r
    return итог


def ожидающие(store: Any, наблюдение_id: str) -> List[Dict[str, Any]]:
    """Файлы, ждущие решения человека (последнее состояние — «ждёт»)."""
    return [r for r in _последние_по_хешу(store, наблюдение_id).values() if r.get("статус") == "ждёт"]


def принятые(store: Any, наблюдение_id: str) -> List[Dict[str, Any]]:
    return [r for r in _последние_по_хешу(store, наблюдение_id).values() if r.get("статус") == "принят"]


# --------------------------------------------------------------- подключения
def _подключение_файла(шаблон: IntegrationBinding, н: Dict[str, Any], отн: str) -> IntegrationBinding:
    """Подключение одного файла папки по образцу привязки папки."""
    отн_ключ = отн.replace("\\", "/")
    bid = "b_" + content_hash(н["id"], os.path.normcase(отн_ключ))[:14]
    return dataclasses.replace(
        шаблон, binding_id=bid, endpoint=f"{АДРЕС}{н['id']}/{отн_ключ}",
        name=f"«{os.path.basename(отн)}» — папка «{os.path.basename(н['папка'].rstrip(os.sep)) or н['папка']}»")


def _шаблон(store: Any, н: Dict[str, Any]) -> IntegrationBinding:
    рек = store.get_binding(н["binding_id"])
    if not рек:
        raise ValueError("привязка папки удалена — наблюдение нужно настроить заново")
    return IntegrationBinding.from_dict(рек)


def принять_файл(store: Any, н: Dict[str, Any], путь: str, *, hub: Any = None,
                 сейчас: Optional[float] = None) -> Any:
    """Принять один файл папки через общий приём по образцу привязки папки."""
    from .runtime import IntegrationHub
    from .transports import file_transport
    сейчас = time.time() if сейчас is None else сейчас
    отн = os.path.relpath(путь, н["папка"])
    файловое = _подключение_файла(_шаблон(store, н), н, отн)
    if not store.get_binding(файловое.binding_id):
        store.put_binding(файловое)
    # Приём читает файл по его настоящему пути; в подключении хранится адрес папки.
    отчёт = (hub or IntegrationHub(store=store)).sync(
        dataclasses.replace(файловое, endpoint=путь), file_transport())
    store.append_sync_log(файловое.binding_id, ok=True, accepted=отчёт.accepted,
                          rejected=отчёт.rejected, note=отчёт.note, at=сейчас)
    return отчёт


# -------------------------------------------------------------- наблюдатель
def _служебный(имя: str) -> bool:
    н = имя.lower()
    return н.startswith(_СЛУЖЕБНЫЕ_НАЧАЛА) or н.endswith(_СЛУЖЕБНЫЕ_КОНЦЫ)


def _файлы(н: Dict[str, Any]) -> Iterator[Tuple[str, int, int]]:
    """(путь, размер, время правки) подходящих файлов папки. Недоступная папка —
    ``OSError`` (его ловит наблюдатель и говорит словами)."""
    расш = tuple(e.lower() for e in (н.get("расширения") or _расширения()))
    папки = [н["папка"]]
    while папки:
        текущая = папки.pop()
        with os.scandir(текущая) as все:
            for э in все:
                if э.is_dir(follow_symlinks=False):
                    if н.get("подпапки") and э.name != ПРИНЯТО and not _служебный(э.name):
                        папки.append(э.path)
                    continue
                if _служебный(э.name) or not э.name.lower().endswith(расш):
                    continue
                try:
                    с = э.stat()
                except OSError:
                    continue
                yield э.path, с.st_size, с.st_mtime_ns


def _читается(путь: str) -> bool:
    """Файл открыт на запись другой программой (Windows держит его) — не сейчас."""
    try:
        with open(путь, "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


class Наблюдатель:
    """Обход наблюдаемых папок. Один ``пройти()`` — один осмотр всех папок."""

    def __init__(self, store: Any = None, *, пауза: Optional[float] = None,
                 часы: Callable[[], float] = time.time,
                 онтология: Optional[Callable[[Any], Any]] = None) -> None:
        from .. import config
        self.store = store or IntegrationStore()
        self.пауза = config.folder_settle_seconds() if пауза is None else float(пауза)
        self._часы = часы
        self._онтология = онтология if онтология is not None else обновить_онтологию
        self._видели: Dict[Tuple[str, str], Tuple[Tuple[int, int], float]] = {}
        self._недоступна: Dict[str, str] = {}
        self._нужна_онтология = False
        self._онтология_at = 0.0
        self.последняя_онтология: Optional[Dict[str, Any]] = None
        # Решённое не решается заново после перезапуска: отпечаток (размер,
        # время правки) каждого файла, по которому уже есть итог.
        self._решено: Dict[Tuple[str, str], Tuple[int, int]] = {}
        for r in self.store.файлы_папки():
            if r.get("путь") and r.get("размер") is not None:
                self._решено[(r.get("наблюдение"), r["путь"])] = (r["размер"], r.get("mtime_ns"))

    def пройти(self) -> List[Dict[str, Any]]:
        итоги: List[Dict[str, Any]] = []
        for н in self.store.наблюдения():
            if н.get("включено", True):
                итоги.extend(self._папка(н))
        if self._нужна_онтология and self._часы() - self._онтология_at >= ОНТОЛОГИЯ_НЕ_ЧАЩЕ:
            self.онтология_сейчас()
        return итоги

    def онтология_сейчас(self) -> None:
        self._нужна_онтология = False
        self._онтология_at = self._часы()
        try:
            self.последняя_онтология = {"ok": True, "at": self._онтология_at,
                                        "итог": self._онтология(self.store)}
        except Exception as e:                                # noqa: BLE001
            self.последняя_онтология = {"ok": False, "at": self._онтология_at,
                                        "ошибка": f"{type(e).__name__}: {e}"}

    def _папка(self, н: Dict[str, Any]) -> List[Dict[str, Any]]:
        сейчас = self._часы()
        try:
            файлы = list(_файлы(н))
        except OSError as e:
            текст = (f"папка «{н['папка']}» недоступна: "
                     f"{getattr(e, 'strerror', None) or e} — файлы из неё не принимаются")
            if self._недоступна.get(н["id"]) != текст:
                self._недоступна[н["id"]] = текст
                self.store.append_sync_log(н["binding_id"], ok=False, error=текст, at=сейчас)
            return [{"наблюдение": н["id"], "статус": "недоступна", "причина": текст}]
        if self._недоступна.pop(н["id"], None):
            self.store.append_sync_log(н["binding_id"], ok=True, accepted=0,
                                       note="папка снова доступна", at=сейчас)
        итоги = []
        for путь, размер, mtime in файлы:
            ключ, отпечаток = (н["id"], путь), (размер, mtime)
            if self._решено.get(ключ) == отпечаток:
                continue
            было = self._видели.get(ключ)
            if было is None or было[0] != отпечаток:
                # Новый или ещё дописывается: ждём, пока размер не перестанет меняться.
                self._видели[ключ] = (отпечаток, сейчас)
                continue
            if сейчас - было[1] < self.пауза or not _читается(путь):
                continue
            итоги.append(self._файл(н, путь, отпечаток, сейчас))
            self._решено[ключ] = отпечаток
            self._видели.pop(ключ, None)
        return итоги

    def _файл(self, н: Dict[str, Any], путь: str, отпечаток: Tuple[int, int],
              сейчас: float) -> Dict[str, Any]:
        отн = os.path.relpath(путь, н["папка"])
        запись: Dict[str, Any] = {"наблюдение": н["id"], "путь": путь, "имя": отн,
                                  "размер": отпечаток[0], "mtime_ns": отпечаток[1], "at": сейчас}
        try:
            запись["хеш"] = хеш_файла(путь)
            прежнее = _последние_по_хешу(self.store, н["id"]).get(запись["хеш"])
            if прежнее:
                как = {"принят": "уже принято", "отклонён": "уже отклонено человеком",
                       "ждёт": "уже ждёт подтверждения"}[прежнее["статус"]]
                запись.update(статус="повтор", причина=(
                    f"то же содержимое {как} («{прежнее.get('имя')}», "
                    f"{time.strftime('%d.%m %H:%M', time.localtime(прежнее.get('at') or 0))})"))
                self.store.записать_файл_папки(запись)
                return запись
            колонки = структура(путь)
        except Exception as e:                                # noqa: BLE001
            запись.update(статус="ошибка", причина=f"файл не прочитан: {e}")
            self.store.записать_файл_папки(запись)
            self.store.append_sync_log(н["binding_id"], ok=False,
                                       error=f"файл «{отн}» не прочитан: {e}", at=сейчас)
            return запись
        запись["колонки"] = колонки
        расх = сравнить(н.get("структура") or [], колонки)
        if расх["пропали"] or расх["появились"]:
            запись.update(статус="ждёт", причина=словами(расх))
            self.store.записать_файл_папки(запись)
            self.store.append_sync_log(
                н["binding_id"], ok=False, at=сейчас,
                error=f"файл «{отн}» ждёт подтверждения: {запись['причина']}")
            return запись
        return self._принять(н, запись, сейчас)

    def _принять(self, н: Dict[str, Any], запись: Dict[str, Any], сейчас: float) -> Dict[str, Any]:
        try:
            from .runtime import IntegrationHub
            отчёт = принять_файл(self.store, н, запись["путь"], сейчас=сейчас,
                                 hub=IntegrationHub(store=self.store, clock=self._часы))
        except Exception as e:                                # noqa: BLE001
            запись.update(статус="ошибка", причина=f"приём не удался: {type(e).__name__}: {e}")
            self.store.записать_файл_папки(запись)
            self.store.append_sync_log(н["binding_id"], ok=False, at=сейчас,
                                       error=f"файл «{запись['имя']}»: {запись['причина']}")
            return запись
        запись.update(статус="принят", строк=отчёт.accepted, отклонено=отчёт.rejected)
        перенос = _перенести(н, запись["путь"])
        if перенос:
            запись["перенесён_в"] = перенос
        self.store.записать_файл_папки(запись)
        self.store.append_sync_log(н["binding_id"], ok=True, accepted=отчёт.accepted,
                                   rejected=отчёт.rejected, at=сейчас,
                                   note=f"файл «{запись['имя']}»: принято {отчёт.accepted}")
        self._нужна_онтология = True
        return запись


def _перенести(н: Dict[str, Any], путь: str) -> str:
    """В подпапку «Принято» — только если клиент сам включил. Не удаляет никогда:
    при совпадении имени в «Принято» добавляется номер."""
    if н.get("после_приёма") != "в_принято":
        return ""
    куда = Path(н["папка"]) / ПРИНЯТО
    куда.mkdir(exist_ok=True)
    цель = куда / Path(путь).name
    n = 1
    while цель.exists():
        цель = куда / f"{Path(путь).stem} ({n}){Path(путь).suffix}"
        n += 1
    shutil.move(путь, цель)
    return str(цель)


# ------------------------------------------------------------ решения человека
def решить(store: Any, наблюдение_id: str, хеш: str, решение: str, *,
           сейчас: Optional[float] = None) -> Dict[str, Any]:
    """Файл из «ждёт подтверждения»: ``принять`` (его структура становится нормой
    папки) или ``отклонить``."""
    сейчас = time.time() if сейчас is None else сейчас
    н = next((x for x in store.наблюдения() if x["id"] == наблюдение_id), None)
    if н is None:
        raise ValueError("наблюдение не найдено")
    ждёт = next((r for r in ожидающие(store, наблюдение_id) if r.get("хеш") == хеш), None)
    if ждёт is None:
        raise ValueError("этот файл не ждёт подтверждения")
    if решение == "отклонить":
        запись = {**ждёт, "статус": "отклонён", "причина": "отклонён человеком: " + ждёт.get("причина", ""),
                  "at": сейчас}
        store.записать_файл_папки(запись)
        _отметить_очередь(store, н, сейчас)
        return запись
    if решение != "принять":
        raise ValueError("решение — «принять» или «отклонить»")
    if not os.path.isfile(ждёт["путь"]) or хеш_файла(ждёт["путь"]) != хеш:
        raise ValueError("файл с тех пор изменён или убран — он будет проверен заново, "
                         "когда появится снова")
    отчёт = принять_файл(store, н, ждёт["путь"], сейчас=сейчас)
    store.записать_наблюдение({**н, "структура": ждёт.get("колонки") or н.get("структура"),
                               "структура_с": сейчас})
    запись = {**ждёт, "статус": "принят", "строк": отчёт.accepted, "отклонено": отчёт.rejected,
              "причина": "принят человеком, структура стала нормой: " + ждёт.get("причина", ""),
              "at": сейчас}
    перенос = _перенести(н, ждёт["путь"])
    if перенос:
        запись["перенесён_в"] = перенос
    store.записать_файл_папки(запись)
    # Новая норма принята человеком — остальные ждущие файлы ТОЙ ЖЕ структуры
    # прошли бы проверку, приди они сейчас; держать их в очереди незачем.
    норма = ждёт.get("колонки") or []
    принято = отчёт.accepted
    for другой in ожидающие(store, наблюдение_id):
        расх = сравнить(норма, другой.get("колонки") or [])
        if (расх["пропали"] or расх["появились"] or not os.path.isfile(другой["путь"])
                or хеш_файла(другой["путь"]) != другой["хеш"]):
            continue
        о2 = принять_файл(store, н, другой["путь"], сейчас=сейчас)
        принято += о2.accepted
        store.записать_файл_папки({**другой, "статус": "принят", "строк": о2.accepted,
                                   "отклонено": о2.rejected, "at": сейчас,
                                   "причина": "структура совпала с принятой человеком нормой"})
    _отметить_очередь(store, н, сейчас, принято=принято, имя=ждёт.get("имя", ""))
    return запись


def _отметить_очередь(store: Any, н: Dict[str, Any], сейчас: float, *,
                      принято: int = 0, имя: str = "") -> None:
    """После решения: ещё ждут — папка остаётся красной; очередь пуста — зелёная."""
    ещё = ожидающие(store, н["id"])
    if ещё:
        store.append_sync_log(н["binding_id"], ok=False, at=сейчас,
                              error=f"файл «{ещё[0].get('имя')}» ждёт подтверждения: "
                                    f"{ещё[0].get('причина')}")
    else:
        store.append_sync_log(н["binding_id"], ok=True, accepted=принято, at=сейчас,
                              note=(f"файл «{имя}» принят человеком" if имя else
                                    "очередь подтверждения пуста"))


# ---------------------------------------------------------------- настройка
def создать(store: Any, папка: str, *, binding_id: str = "", подпапки: bool = False,
            после_приёма: str = "оставить", только_новые: bool = False,
            расширения: Optional[List[str]] = None, client_id: str = "default",
            purpose: str = "аналитика и прогноз по отчётам филиалов",
            источник: str = "папка", сейчас: Optional[float] = None) -> Dict[str, Any]:
    """Начать наблюдение за папкой. Привязка — образец (``binding_id``) или
    выводится автопривязкой по самому свежему файлу папки; согласие — нажатие
    человека «Наблюдать»."""
    from ..приём_любого import строки
    from .autobind import infer_binding
    сейчас = time.time() if сейчас is None else сейчас
    папка = os.path.abspath(папка) if not папка.startswith("\\\\") else папка.rstrip("\\")
    if not os.path.isdir(папка):
        raise ValueError(f"папка «{папка}» не найдена или недоступна")
    ид = ид_наблюдения(папка)
    черновик = {"id": ид, "папка": папка, "подпапки": bool(подпапки),
                "расширения": [e.lower() for e in (расширения or [])]}
    файлы = sorted(_файлы(черновик), key=lambda ф: ф[2], reverse=True)
    образец = next((ф for ф in файлы if _читается(ф[0])), None)
    if binding_id:
        рек = store.get_binding(binding_id)
        if not рек:
            raise ValueError("привязка-образец не найдена")
        шаблон = IntegrationBinding.from_dict(рек)
        структура_ = (структура(образец[0]) if образец
                      else [m.source_field for m in шаблон.field_map])
        разметка = None
    else:
        if образец is None:
            raise ValueError("в папке нет ни одного файла выгрузки — положите образец, "
                             "по нему настроится, какие колонки брать")
        выборка = list(строки(образец[0], max_rows=200))
        разметка = infer_binding(выборка, client_id=client_id, platform_key="custom_file",
                                 purpose=purpose)
        шаблон = разметка["binding"]
        if not шаблон.field_map:
            raise ValueError(f"в образце «{os.path.basename(образец[0])}» не опознано ни одной "
                             f"колонки — подключите файл вручную и укажите колонки")
        структура_ = list(выборка[0].keys()) if выборка else []
        структура_ = list(dict.fromkeys(к for с in выборка for к in с)) or структура_
    имя = os.path.basename(папка.rstrip("\\/")) or папка
    шаблон = dataclasses.replace(
        шаблон, client_id=client_id, platform_key="custom_file", endpoint=f"{АДРЕС}{ид}",
        name=f"Папка «{имя}»", binding_id="b_" + content_hash(ид, "папка")[:14],
        consent=ConsentScope(client_id=client_id, purpose=purpose, granted=True,
                             lawful_basis="contract"))
    store.put_binding(шаблон)
    наблюдение = {**черновик, "binding_id": шаблон.binding_id, "структура": структура_,
                  "после_приёма": "в_принято" if после_приёма == "в_принято" else "оставить",
                  "включено": True, "создано_at": сейчас, "источник": источник,
                  "образец": os.path.basename(образец[0]) if образец else ""}
    store.записать_наблюдение(наблюдение)
    if только_новые:
        for путь, размер, mtime in файлы:
            store.записать_файл_папки({"наблюдение": ид, "путь": путь, "имя": os.path.relpath(путь, папка),
                                       "размер": размер, "mtime_ns": mtime, "статус": "был_до",
                                       "причина": "лежал в папке до начала наблюдения", "at": сейчас})
    return {"наблюдение": наблюдение, "binding": шаблон,
            "review": (разметка or {}).get("review", []), "dropped": (разметка or {}).get("dropped", [])}


def убрать(store: Any, наблюдение_id: str) -> None:
    """Перестать наблюдать. Файлы и принятое не трогаются."""
    н = next((x for x in store.наблюдения() if x["id"] == наблюдение_id), None)
    if н is None:
        raise ValueError("наблюдение не найдено")
    store.записать_наблюдение({**н, "удалено": True, "включено": False})


def сводка(store: Any = None) -> List[Dict[str, Any]]:
    """Для экрана: папки, их состояние, очередь подтверждения, последние файлы."""
    store = store or IntegrationStore()
    итог = []
    for н in store.наблюдения():
        файлы = store.файлы_папки(н["id"])
        по_хешу = _последние_по_хешу(store, н["id"])
        приняты = [r for r in по_хешу.values() if r.get("статус") == "принят"]
        итог.append({
            "id": н["id"], "папка": н["папка"], "подпапки": н.get("подпапки", False),
            "после_приёма": н.get("после_приёма", "оставить"), "источник": н.get("источник", "папка"),
            "binding_id": н["binding_id"], "колонок_в_норме": len(н.get("структура") or []),
            "принято_файлов": len(приняты),
            "принято_строк": sum(int(r.get("строк") or 0) for r in приняты),
            "ждут": [{"хеш": r["хеш"], "имя": r.get("имя"), "причина": r.get("причина"), "at": r.get("at")}
                     for r in ожидающие(store, н["id"])],
            "последние": [{"имя": r.get("имя"), "статус": r.get("статус"), "причина": r.get("причина", ""),
                           "строк": r.get("строк"), "at": r.get("at")}
                          for r in файлы if r.get("статус") != "был_до"][-8:][::-1],
        })
    return итог


# --------------------------------------------------------------------- демон
class Демон:
    """Фоновый обход: папки — раз в ``IKI_FOLDER_POLL_SECONDS`` (10 с), почта —
    раз в ``IKI_MAIL_POLL_SECONDS`` (5 мин). Каждое — только при своём флаге."""

    def __init__(self, store: Any = None, *, после_прохода: Optional[Callable[[], None]] = None,
                 журнал: Optional[Callable[[str], None]] = None) -> None:
        self.store = store or IntegrationStore()
        self.наблюдатель = Наблюдатель(self.store)
        self._после = после_прохода
        self._журнал = журнал or (lambda _с: None)
        self._стоп = threading.Event()
        self._поток: Optional[threading.Thread] = None
        self._почта_at = 0.0

    def проход(self) -> None:
        from .. import config
        from . import почта
        if почта.включено() and time.time() - self._почта_at >= config.mail_poll_seconds():
            self._почта_at = time.time()
            for и in почта.пройти(self.store):
                if not и.get("ok"):
                    self._журнал(f"[почта] {и.get('ошибка')}")
                elif и.get("сохранено"):
                    self._журнал(f"[почта] вложений сохранено: {len(и['сохранено'])}")
        if включено() or почта.включено():
            for и in self.наблюдатель.пройти():
                if и.get("статус") in ("принят", "ждёт", "ошибка", "недоступна"):
                    self._журнал(f"[папки] {и.get('имя') or и.get('наблюдение')}: {и['статус']}"
                                 + (f" — {и.get('причина')}" if и.get("причина") else "")
                                 + (f", строк {и.get('строк')}" if и.get("строк") is not None else ""))
        if self._после:
            self._после()

    def start(self) -> None:
        from .. import config

        def цикл():
            while not self._стоп.is_set():
                try:
                    self.проход()
                except Exception as e:                        # noqa: BLE001 — демон не падает
                    self._журнал(f"[папки] проход не удался: {type(e).__name__}: {e}")
                self._стоп.wait(config.folder_poll_seconds())
        self._поток = threading.Thread(target=цикл, daemon=True, name="наблюдение-папок")
        self._поток.start()

    def stop(self) -> None:
        self._стоп.set()


# ------------------------------------------------------------------ онтология
_замок_онтологии = threading.Lock()


def обновить_онтологию(store: Any = None) -> Dict[str, Any]:
    """Самосборка онтологии по всему журналу приёма — та же, что в круге
    геостратегии, но сразу после принятых файлов («положил файл — через минуту
    он в онтологии»). Один сборщик за раз."""
    from ..онтология import мир, самосборка
    from ..онтология.платформа import открыть
    store = store or IntegrationStore()
    if not _замок_онтологии.acquire(blocking=False):
        return {"пропущено": "сборка уже идёт"}
    try:
        имена = {b["binding_id"]: (b.get("name") or b["binding_id"]) for b in store.bindings()}
        о = открыть()
        try:
            мир.объявить(о)
            отч = самосборка.собрать(о, store.stream_ingest(), имена_источников=имена)
            from .. import config
            if config.process_mining_default():
                # Журнал процесса из папки — разбор сразу (этап 6 ТЗ приёма).
                from ..процессы.служба import обновить as _процессы
                отч["счёт"]["процессы"] = _процессы(store, только_новое=True, платформа=о)
        finally:
            о.закрыть()
        return отч["счёт"]
    finally:
        _замок_онтологии.release()


__all__ = ["АДРЕС", "ПРИНЯТО", "включено", "ид_наблюдения", "это_папка", "это_файл_папки",
           "структура", "сравнить", "словами", "хеш_файла", "ожидающие", "принятые",
           "принять_файл", "Наблюдатель", "решить", "создать", "убрать", "сводка",
           "обновить_онтологию"]
