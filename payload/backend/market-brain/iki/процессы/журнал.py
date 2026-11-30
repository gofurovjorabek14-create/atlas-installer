# -*- coding: utf-8 -*-
"""Журнал событий в принятых данных: найти, подтвердить, прочитать.

Журнал процесса — это записи «случай (заявка, заказ, займ) — действие (этап,
статус) — когда — где (филиал)». Среди принятых выгрузок он узнаётся по форме:

* СЛУЧАЙ повторяется — у одного случая несколько записей;
* ДЕЙСТВИЕ — немного разных значений, и внутри случая они МЕНЯЮТСЯ;
* ВРЕМЯ — значения читаются датой/временем и внутри случая растут;
* ФИЛИАЛ — внутри случая один и тот же.

Имена колонок дают лишь прибавку к уверенности: «Номер заявки», «pk»,
«Этап», «Статус», «Дата изменения статуса», «Филиал». Решает человек — он
подтверждает предложение; без подтверждения журнал не разбирается.

Файлы наблюдаемой папки (этап 5) — по подключению на файл; журнал папки
собирается из ВСЕХ её файлов: процесс, присылаемый ежедневными выгрузками,
иначе распался бы на суточные обрывки.
"""
from __future__ import annotations

import datetime as _dt
import re
import time
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

ИМЕНА_СЛУЧАЯ = ("pk", "заявк", "заказ", "договор", "документ", "номер", "обращен", "тикет",
                "case", "order", "ticket", "request", "ref", "id")
ИМЕНА_ДЕЙСТВИЯ = ("stage", "status", "статус", "этап", "шаг", "действ", "операц", "событ",
                  "step", "activity", "event", "state", "holat", "bosqich")
ИМЕНА_ВРЕМЕНИ = ("event_time", "время", "дата", "date", "time", "timestamp", "period", "_at",
                 "sana", "vaqt")
ИМЕНА_ФИЛИАЛА = ("region", "outlet", "филиал", "отделен", "офис", "точк", "branch", "office",
                 "store", "склад", "department", "подразд", "filial")

МИН_ЗАПИСЕЙ = 20
ПРЕДЕЛ_ЗАПИСЕЙ_ОСМОТРА = 20_000

_ФОРМАТЫ = ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
            "%Y.%m.%d %H:%M:%S", "%Y.%m.%d")
_ПОХОЖЕ_НА_ДАТУ = re.compile(r"^\s*\d{1,4}[-./]\d{1,2}[-./]\d{1,4}")


def время(v: Any) -> Optional[_dt.datetime]:
    """Значение → дата-время. Голые числа не читаются: «2026» или сумма — не время."""
    if v is None:
        return None
    if isinstance(v, _dt.datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day)
    s = str(v).strip()
    if not s or not _ПОХОЖЕ_НА_ДАТУ.match(s):
        return None
    try:
        return _dt.datetime.fromisoformat(s.replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        pass
    for ф in _ФОРМАТЫ:
        try:
            return _dt.datetime.strptime(s, ф)
        except ValueError:
            continue
    return None


def _имя_даёт(имя: str, подсказки: Tuple[str, ...]) -> float:
    н = str(имя or "").lower()
    return 1.0 if any(п in н for п in подсказки) else 0.0


def _пустое(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


# ------------------------------------------------------------------ источники
def источники(store: Any) -> List[Dict[str, Any]]:
    """Источники журналов: подключение, а файлы одной наблюдаемой папки — вместе."""
    from ..integrations import папки
    по_папке: Dict[str, List[str]] = defaultdict(list)
    имена: Dict[str, str] = {}
    итог: List[Dict[str, Any]] = []
    for b in store.bindings():
        bid, ep = b.get("binding_id", ""), str(b.get("endpoint") or "")
        if папки.это_файл_папки(ep):
            wid = ep[len(папки.АДРЕС):].split("/", 1)[0]
            по_папке[wid].append(bid)
        elif папки.это_папка(ep):
            имена[ep[len(папки.АДРЕС):]] = b.get("name") or ep
        else:
            итог.append({"источник": bid, "bids": [bid], "имя": b.get("name") or bid})
    for wid, bids in по_папке.items():
        итог.append({"источник": f"папка:{wid}", "bids": sorted(bids),
                     "имя": имена.get(wid, f"папка {wid}")})
    return итог


def записи(store: Any, bids: Iterable[str], предел: int = 0) -> Iterator[Dict[str, Any]]:
    n = 0
    for bid in bids:
        for r in store.stream_ingest(binding_id=bid):
            props = r.get("props") or {}
            if isinstance(props, dict) and props:
                yield props
                n += 1
                if предел and n >= предел:
                    return


# -------------------------------------------------------------------- поиск
def _колонки(строки: List[Dict[str, Any]]) -> Dict[str, List[Any]]:
    кол: Dict[str, List[Any]] = defaultdict(list)
    for с in строки:
        for к, v in с.items():
            кол[к].append(v)
    return кол


def предложить(строки: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Лучшая тройка «случай — действие — время» (+ филиал) в строках или None."""
    n = len(строки)
    if n < МИН_ЗАПИСЕЙ:
        return None
    кол = _колонки(строки)
    сведения = {}
    for к, зн in кол.items():
        полные = [v for v in зн if not _пустое(v)]
        if len(полные) < 0.8 * n:
            continue
        разных = len({str(v) for v in полные})
        времени = sum(1 for v in полные if время(v) is not None) / len(полные)
        чисел = sum(1 for v in полные if isinstance(v, (int, float)) and not isinstance(v, bool)) / len(полные)
        сведения[к] = {"разных": разных, "времени": времени, "чисел": чисел, "полных": len(полные)}
    времена = [к for к, с in сведения.items() if с["времени"] >= 0.9]
    случаи = [к for к, с in сведения.items() if с["времени"] < 0.5 and 3 <= с["разных"] <= 0.7 * n]
    действия = [к for к, с in сведения.items()
                if с["времени"] < 0.5 and с["чисел"] < 0.5 and 2 <= с["разных"] <= min(60, 0.3 * n)]
    лучший: Optional[Tuple[float, Dict[str, Any]]] = None
    for кс in случаи:
        группы: Dict[str, List[int]] = defaultdict(list)
        for i, с in enumerate(строки):
            if not _пустое(с.get(кс)):
                группы[str(с[кс])].append(i)
        многие = [g for g in группы.values() if len(g) >= 2]
        if len(многие) < max(3, 0.5 * len(группы)):
            continue
        средне = sum(len(g) for g in группы.values()) / len(группы)
        if not 1.5 <= средне <= 200:
            continue
        for кд in действия:
            if кд == кс:
                continue
            меняется = sum(1 for g in многие if len({str(строки[i].get(кд)) for i in g}) >= 2) / len(многие)
            if меняется < 0.6:
                continue
            for кв in времена:
                растёт = sum(1 for g in многие
                             if len({время(строки[i].get(кв)) for i in g} - {None}) >= 2) / len(многие)
                if растёт < 0.6:
                    continue
                оценка = (меняется + растёт + 0.6 * _имя_даёт(кс, ИМЕНА_СЛУЧАЯ)
                          + 0.6 * _имя_даёт(кд, ИМЕНА_ДЕЙСТВИЯ) + 0.4 * _имя_даёт(кв, ИМЕНА_ВРЕМЕНИ)
                          + (0.3 if кв == "event_time" else 0.0))
                if лучший is None or оценка > лучший[0]:
                    лучший = (оценка, {"случай": кс, "действие": кд, "время": кв,
                                       "группы": группы, "многие": len(многие)})
    if лучший is None:
        return None
    оценка, в = лучший
    группы = в.pop("группы")
    филиал, лучший_ф = "", 0.0
    for кф, с in сведения.items():
        if кф in (в["случай"], в["действие"], в["время"]) or с["времени"] >= 0.5:
            continue
        if not 2 <= с["разных"] <= 1000 or с["разных"] >= len(группы):
            continue
        постоянно = sum(1 for g in группы.values()
                        if len({str(строки[i].get(кф)) for i in g}) == 1) / len(группы)
        if постоянно < 0.95:
            continue
        о = постоянно + _имя_даёт(кф, ИМЕНА_ФИЛИАЛА)
        if о > лучший_ф:
            филиал, лучший_ф = кф, о
    частоты = Counter(str(с.get(в["действие"])) for с in строки if not _пустое(с.get(в["действие"])))
    return {**в, "филиал": филиал, "записей": n, "случаев": len(группы),
            "все_колонки": sorted(кол),
            "действия": частоты.most_common(15),
            "уверенность": round(min(1.0, оценка / 3.4), 2),
            "почему": (f"у {в['многие']} из {len(группы)} случаев по нескольку записей; "
                       f"«{в['действие']}» внутри случая меняется, «{в['время']}» читается временем и растёт"
                       + (f"; «{филиал}» внутри случая постоянен — похоже на филиал" if филиал else ""))}


def найти(store: Any = None) -> List[Dict[str, Any]]:
    """Предложения журналов по всем принятым источникам, кроме уже подтверждённых."""
    from ..integrations.store import IntegrationStore
    store = store or IntegrationStore()
    подтверждённые = {ж["источник"] for ж in подтверждённые_журналы(store)}
    итог = []
    for и in источники(store):
        if и["источник"] in подтверждённые:
            continue
        строки = list(записи(store, и["bids"], предел=ПРЕДЕЛ_ЗАПИСЕЙ_ОСМОТРА))
        п = предложить(строки)
        if п:
            итог.append({**п, "источник": и["источник"], "bids": и["bids"], "имя": и["имя"]})
    итог.sort(key=lambda п: -п["уверенность"])
    return итог


# ----------------------------------------------------------- подтверждение
def подтверждённые_журналы(store: Any) -> List[Dict[str, Any]]:
    последнее: Dict[str, Dict[str, Any]] = {}
    for r in store.журналы_процессов():
        последнее[r["источник"]] = r
    return [r for r in последнее.values() if r.get("подтверждён")]


def подтвердить(store: Any, источник: str, *, случай: str, действие: str, время_: str,
                филиал: str = "", имя: str = "") -> Dict[str, Any]:
    """Человек подтвердил (или поправил) колонки журнала."""
    из = next((и for и in источники(store) if и["источник"] == источник), None)
    if из is None:
        raise ValueError("источник не найден среди принятых данных")
    if not (случай and действие and время_):
        raise ValueError("нужны колонки случая, действия и времени")
    запись = {"источник": источник, "bids": из["bids"], "имя": имя or из["имя"],
              "случай": случай, "действие": действие, "время": время_, "филиал": филиал or "",
              "подтверждён": True, "at": time.time()}
    store.записать_журнал_процесса(запись)
    return запись


def забыть(store: Any, источник: str) -> None:
    store.записать_журнал_процесса({"источник": источник, "подтверждён": False, "at": time.time()})


# ------------------------------------------------------------------ чтение
def события(store: Any, журнал: Dict[str, Any]) -> Tuple[List[Tuple[str, str, _dt.datetime, str]], Dict[str, int]]:
    """(случай, действие, время, филиал) подтверждённого журнала + счёт пропущенного."""
    bids = журнал.get("bids") or []
    if str(журнал["источник"]).startswith("папка:"):
        # у папки файлы прибывают — берём её подключения на сейчас
        bids = next((и["bids"] for и in источники(store) if и["источник"] == журнал["источник"]), bids)
    итог, пропущено = [], Counter()
    for п in записи(store, bids):
        с, д, в = п.get(журнал["случай"]), п.get(журнал["действие"]), время(п.get(журнал["время"]))
        if _пустое(с):
            пропущено["нет случая"] += 1
            continue
        if _пустое(д):
            пропущено["нет действия"] += 1
            continue
        if в is None:
            пропущено["время не читается"] += 1
            continue
        ф = str(п.get(журнал["филиал"]) or "") if журнал.get("филиал") else ""
        итог.append((str(с), str(д).strip(), в, ф.strip()))
    return итог, dict(пропущено)


__all__ = ["время", "источники", "записи", "предложить", "найти", "подтверждённые_журналы",
           "подтвердить", "забыть", "события"]
