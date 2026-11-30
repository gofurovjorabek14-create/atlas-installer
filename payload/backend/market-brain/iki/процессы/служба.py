# -*- coding: utf-8 -*-
"""Служба анализа процессов: подтверждённые журналы → разбор → итог на диске →
онтология; выведенные действия из отклонений.

Итог каждого процесса лежит в ``data/процессы/<источник>.json`` — экран и
выведенные действия читают его, а не пересчитывают журнал на запросе.
Пересчёт идёт, когда в источник пришли новые данные (по журналу заходов), —
после прохода приёма и после принятых файлов папки.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import журнал as Ж
from . import разбор as Р


def папка() -> Path:
    from .. import config
    п = Path(config.data_dir()) / "процессы"
    п.mkdir(parents=True, exist_ok=True)
    return п


def _файл(источник: str) -> Path:
    return папка() / ("п_" + hashlib.sha1(источник.encode("utf-8")).hexdigest()[:16] + ".json")


def _данные_на(store: Any, bids: List[str]) -> float:
    """Когда в источник последний раз пришли данные (по журналу заходов)."""
    последний = 0.0
    нужные = set(bids)
    for з in (store.sync_log(None, limit=10 ** 9) if hasattr(store, "sync_log") else []):
        if з.get("binding_id") in нужные and з.get("ok") and з.get("accepted"):
            последний = max(последний, float(з.get("at") or 0))
    return последний


def разобрать_журнал(store: Any, журнал: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    события, пропущено = Ж.события(store, журнал)
    итог = Р.разобрать(события)
    if события:
        моменты = sorted(в for _, _, в, _ in события)
        итог["с"], итог["по"] = моменты[0].isoformat(" ", "minutes"), моменты[-1].isoformat(" ", "minutes")
    итог.update({"источник": журнал["источник"], "имя": журнал.get("имя") or журнал["источник"],
                 "колонки": {к: журнал.get(к) for к in ("случай", "действие", "время", "филиал")},
                 "пропущено_записей": пропущено, "разобрано_at": time.time(),
                 "данные_на": _данные_на(store, журнал.get("bids") or []),
                 "секунд": round(time.perf_counter() - t0, 3)})
    return итог


def обновить(store: Any = None, *, только_новое: bool = False, в_онтологию: bool = True,
             платформа: Any = None) -> List[Dict[str, Any]]:
    """Разобрать подтверждённые журналы (с ``только_новое`` — те, куда пришли
    данные после прошлого разбора) и записать итог на диск и в онтологию."""
    from ..integrations.store import IntegrationStore
    store = store or IntegrationStore()
    сводки = []
    открыта_здесь = False
    try:
        for ж in Ж.подтверждённые_журналы(store):
            if только_новое:
                прежний = результат(ж["источник"])
                if прежний and прежний.get("данные_на", 0) >= _данные_на(store, ж.get("bids") or []):
                    continue
            итог = разобрать_журнал(store, ж)
            if в_онтологию and итог.get("случаев"):
                if платформа is None:
                    from ..онтология.платформа import открыть
                    платформа, открыта_здесь = открыть(), True
                from . import онтология
                итог["онтология"] = онтология.записать(платформа, ж["источник"], итог["имя"], итог)
            _файл(ж["источник"]).write_text(json.dumps(итог, ensure_ascii=False, default=str),
                                            encoding="utf-8")
            сводки.append({"источник": ж["источник"], "имя": итог["имя"], "случаев": итог.get("случаев", 0),
                           "отклонений": len(итог.get("отклонения") or [])})
    finally:
        if открыта_здесь:
            платформа.закрыть()
    return сводки


def найти_и_сохранить(store: Any = None) -> List[Dict[str, Any]]:
    """Поиск журналов событий в принятых данных — по кнопке, не на каждом заходе
    экрана (он читает до 20 тыс. записей каждого источника)."""
    предложения = Ж.найти(store)
    (папка() / "предложения.json").write_text(
        json.dumps({"at": time.time(), "предложения": предложения}, ensure_ascii=False, default=str),
        encoding="utf-8")
    return предложения


def предложения_сохранённые() -> Dict[str, Any]:
    try:
        return json.loads((папка() / "предложения.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"at": None, "предложения": []}


def результат(источник: str) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(_файл(источник).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def результаты(store: Any = None) -> List[Dict[str, Any]]:
    from ..integrations.store import IntegrationStore
    store = store or IntegrationStore()
    итог = []
    for ж in Ж.подтверждённые_журналы(store):
        р = результат(ж["источник"])
        итог.append(р or {"источник": ж["источник"], "имя": ж.get("имя"), "колонки": {
            к: ж.get(к) for к in ("случай", "действие", "время", "филиал")}, "ещё_не_разобран": True})
    return итог


# ----------------------------------------------------- выведенные действия
def _быстрые(итог: Dict[str, Any], шаг: str, кроме: str, n: int = 2) -> List[str]:
    по = [(св["медиана_ч"], ф) for ф, шаги in (итог.get("по_филиалам") or {}).items()
          for ш, св in шаги.items() if ш == шаг and ф != кроме and ф != Р.БЕЗ_ФИЛИАЛА
          and св.get("случаев", 0) >= Р.МИН_СЛУЧАЕВ_ШАГА]
    return [ф for _, ф in sorted(по)[:n]]


def действия(store: Any = None) -> List[Any]:
    """Отклонения процессов как выведенные действия (``derive.DerivedAction``):
    формулировка — словами и именами из данных клиента."""
    from ..derive import DerivedAction
    итог = []
    for р in результаты(store):
        for о in р.get("отклонения") or []:
            ф, шаг = о.get("филиал") or "", о.get("шаг") or ""
            if о["вид"] == "узкое_место":
                быстрые = _быстрые(р, шаг, ф)
                текст = (f"Разобрать шаг «{шаг}» в филиале «{ф}»: он идёт в {о['раз']:.1f} раза дольше "
                         f"остальной сети. Перенять порядок у филиалов, где этот шаг быстрее всего"
                         + (f" ({', '.join('«' + б + '»' for б in быстрые)})" if быстрые else "")
                         + ", — очередь, полномочия, кто подписывает.").replace(".0 раза", " раза")
                итог.append(DerivedAction(text=текст, dimension="филиал", move_from=[ф], move_to=быстрые,
                                          rationale=о["текст"]))
            elif о["вид"] == "петля":
                текст = ((f"Выяснить, почему в филиале «{ф}» случаи возвращаются" if ф else
                          "Выяснить, почему по всей сети случаи возвращаются")
                         + f" с «{о.get('откуда')}» на «{шаг}», и закрыть причину возврата на входе "
                           f"шага «{шаг}» (чего не хватает с первого раза).")
                итог.append(DerivedAction(text=текст, dimension="филиал", move_from=[ф] if ф else [],
                                          rationale=о["текст"]))
            elif о["вид"] == "пропуск":
                итог.append(DerivedAction(
                    text=(f"Проверить в филиале «{ф}», почему завершённые случаи проходят без "
                          f"обязательного шага «{шаг}» — обход правила или ошибка учёта."),
                    dimension="филиал", move_from=[ф], rationale=о["текст"]))
            elif о["вид"] == "нетипичный_путь":
                итог.append(DerivedAction(
                    text=(f"Разобрать в филиале «{ф}» случаи с нетипичным порядком шагов "
                          f"({' → '.join(о.get('пример') or [])}): почему шаги идут не в обычном порядке."),
                    dimension="филиал", move_from=[ф], rationale=о["текст"]))
    return итог


__all__ = ["папка", "разобрать_журнал", "обновить", "результат", "результаты", "действия"]
