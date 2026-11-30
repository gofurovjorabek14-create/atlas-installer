# -*- coding: utf-8 -*-
"""Внутренний контур: обстановка по данным САМОЙ организации.

Первый шаг цепочки рассуждения — «что происходит внутри». До сих пор он был
объявлен, но не подключён: аспект ``internal`` никто не производил, и ответ
строился на одной внешней части. Для клиента это означало, что платформа
рассуждает о его рынке, ни разу не заглянув в его собственные цифры.

Здесь этот шаг наконец делается, и делается ЛОКАЛЬНО. Данные не уходят никуда:
файл читается на машине клиента, разбирается на месте (:mod:`iki.derive`), и
наружу отправляется только вывод. Клиенты требуют, чтобы к внешнему ИИ не
уходило даже обрывка — это требование выполняется тем, что уходить попросту
нечему: сюда не подключён ни один внешний вызов.

Согласие остаётся гейтом. Читаются ТОЛЬКО источники, которые клиент явно
подтвердил (``consent.granted``); предложенный, но не подтверждённый биндинг
не открывается, сколько бы полезного в нём ни лежало.
"""

from __future__ import annotations

import re as _re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: сколько подтверждённых источников читать за один разбор. Предел есть всегда:
#: без него вопрос на организации с сотней подключённых выгрузок отвечал бы
#: минутами, и это выглядело бы как зависший продукт.
MAX_SOURCES = 12

#: сколько строк брать из одного источника. Ноль -- без предела; здесь предел
#: нужен: разбор идёт на машине клиента, пока он ждёт ответа.
MAX_ROWS = 200_000


#: Адрес источника, который лежит ВНУТРИ платформы: выгрузка уже принята,
#: разобрана и хранится в её собственном журнале, а файла на диске нет.
_ВНУТРИ = _re.compile(r"^reference://", _re.I)


def _имя_источника(path: str) -> str:
    """Человеческое имя источника — и для файла, и для внутренней выгрузки."""
    if _ВНУТРИ.match(path):
        return _ВНУТРИ.sub("", path).strip() or "внутренняя выгрузка"
    return Path(path).name


def _строки_изнутри(binding: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Строки принятой выгрузки из журнала платформы.

    Каждая запись журнала несёт готовый разбор строки в ``props`` — те же
    поля, что были в исходном файле. Читать их заново с диска не нужно и
    нельзя: файла может уже не быть, а данные есть.
    """
    from .integrations.store import IntegrationStore

    записи = IntegrationStore().ingest_log(binding.get("binding_id"))
    строки: List[Dict[str, Any]] = []
    for з in записи[:MAX_ROWS]:
        поля = з.get("props") if isinstance(з, dict) else None
        if isinstance(поля, dict) and поля:
            строки.append(поля)
    return строки


def granted_sources(client_id: str = "", *, store: Any = None
                    ) -> List[Tuple[str, Dict[str, Any]]]:
    """Подтверждённые файловые источники: (путь, биндинг).

    Биндинг без согласия сюда не попадает — это тот же гейт, что у любого
    другого источника, и обходить его внутренний контур не имеет права.
    """
    if store is None:
        from .integrations.store import IntegrationStore
        store = IntegrationStore()
    out: List[Tuple[str, Dict[str, Any]]] = []
    try:
        bindings = store.bindings()
    except Exception:
        return out
    for b in bindings:
        if client_id and b.get("client_id") != client_id:
            continue
        if not (b.get("consent") or {}).get("granted"):
            continue                      # не подтверждено — не открываем
        path = str(b.get("endpoint") or "")
        if not path:
            continue
        # Источник бывает не только файлом на диске. Выгрузки, уже принятые
        # платформой, лежат внутри неё и помечены ``reference://`` — файла по
        # такому адресу нет и быть не должно. Проверка «есть ли файл»
        # выбрасывала их все, и внутренний контур отвечал «подтверждённых
        # источников данных нет» ровно про те данные, по которым платформа в
        # ту же секунду считала прогноз и давление. Замерено: шесть биндингов
        # с согласием, файлов на диске — ноль, строк внутри — 408.
        if not _ВНУТРИ.match(path) and not Path(path).exists():
            continue
        out.append((path, b))
        if len(out) >= MAX_SOURCES:
            break
    return out


def read_rows(sources: List[Tuple[str, Dict[str, Any]]]
              ) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Прочитать строки подтверждённых источников. Возвращает (строки, что прочли, что нет).

    Источники НЕ склеиваются в одну таблицу: у разных выгрузок разные поля, и
    сшивание их в одну кучу породило бы измерения, которых нет ни в одной.
    Берётся самый крупный источник — по нему и считается обстановка.
    """
    from .local_discovery import read_file_rows

    best: List[Dict[str, Any]] = []
    used: List[str] = []
    failed: List[str] = []
    for path, _b in sources:
        try:
            rows = (_строки_изнутри(_b) if _ВНУТРИ.match(path)
                    else read_file_rows(path, max_rows=MAX_ROWS))
        except Exception as e:
            failed.append(f"{_имя_источника(path)}: {type(e).__name__}")
            continue
        if not rows:
            failed.append(f"{_имя_источника(path)}: пусто")
            continue
        used.append(_имя_источника(path))
        if len(rows) > len(best):
            best = rows
    return best, used, failed


def _ask_model(rows: List[Dict[str, Any]], shape: Any) -> Dict[str, Any]:
    """Спросить локальную модель, что ещё стоит посчитать, и проверить это.

    Модель предлагает ВОПРОСЫ; отвечает по-прежнему движок, со всеми
    предохранителями. Поэтому её ошибка ничего не стоит: непроверившееся
    просто не попадает в ответ.

    Выключено по умолчанию (``IKI_HYPOTHESES``). Причина не в осторожности к
    самой идее, а в стоимости: загрузка модели занимает секунды и сотни
    мегабайт памяти, и включать это на машине, где модели нет, значило бы
    замедлить каждый разбор ради ничего.
    """
    from . import config
    if not config.hypotheses_default():
        return {}
    try:
        from .hypotheses import propose
        from .hypotheses import runtime
        from .hypotheses.runner import check_all
    except Exception:
        return {}

    send = runtime.in_process_sender()
    endpoint = ""
    if send is None:
        from .hypotheses import find_endpoint
        endpoint = find_endpoint()
        if not endpoint:
            return {"note": "локальная модель не найдена — разбор идёт без "
                            "подсказанных гипотез",
                    "error": runtime.last_error()}
    try:
        prop = propose(shape, len(rows),
                       endpoint=endpoint or "http://127.0.0.1:0/v1/chat/completions",
                       post_fn=send)
        checked = check_all(rows, prop.hypotheses, shape)
    except Exception as e:
        # Гипотезы — надстройка. Их срыв не имеет права утащить за собой весь
        # разбор: без них ответ просто беднее, а без разбора его нет вовсе.
        return {"note": f"порождение гипотез не выполнено: {type(e).__name__}"}
    return {
        "proposed": [h.to_dict() for h in prop.hypotheses],
        "checked": [c.to_dict() for c in checked],
        "confirmed": [c.to_dict() for c in checked if c.confirmed],
        "note": prop.note,
        "source": "гипотезы предложены локальной моделью, проверены движком",
    }


#: сколько строк берём в разбор.
#:
#: Замер на машине клиента: аспект занимал 195 секунд из 197 всего «Глубокого
#: разбора» — то есть он один и делал функцию неработающей: запрос обрывался
#: по таймауту, и человек не получал ничего. Профилирование показало, что
#: время уходит в derive_actions и find_entities, и растёт КВАДРАТИЧНО:
#:
#:      200 строк — 0.9 c      1000 строк — 22 c
#:      500 строк — 4.9 c      2000 строк — 92 c
#:
#: На сотне тысяч строк, которая будет у любого реального холдинга, это часы.
#: Настоящее лечение — переписать перебор в derive; до тех пор выборка держит
#: ответ в секундах. Берётся ХВОСТ: свежие периоды важнее давних, а вопрос
#: всегда про сейчас. Сокращение объявляется в ответе, а не скрывается.
MAX_ROWS_FOR_ASPECT = 800


def analyse(client_id: str = "", *, store: Any = None,
            max_rows: int = MAX_ROWS_FOR_ASPECT,
            with_model: bool = True) -> Dict[str, Any]:
    """Аспект ``internal`` для оркестратора: что видно в данных организации.

    ``with_model`` — спрашивать ли локальную модель о гипотезах. Замер на
    машине клиента: этот шаг занимал 193 секунды из 195 всего аспекта —
    модель на 3 млрд параметров считает на процессоре минутами. В синхронном
    разборе, которого человек ждёт у экрана, это означало обрыв соединения по
    таймауту и пустоту вместо ответа. Поэтому вызывающий решает сам: экран
    просит разбор БЕЗ гипотез и получает его за секунды, а фоновые контуры,
    которых никто не ждёт, — с гипотезами.
    """
    sources = granted_sources(client_id, store=store)
    if not sources:
        return {"kind": "internal", "known": False, "sources": [],
                "finding": "",
                "note": "подтверждённых источников данных нет — обстановка "
                        "внутри организации не читалась"}

    rows, used, failed = read_rows(sources)
    всего_строк = len(rows)
    урезано = bool(max_rows and всего_строк > max_rows)
    if урезано:
        # берём ХВОСТ: свежие периоды важнее давних, а вопрос всегда про сейчас
        rows = rows[-max_rows:]
    if not rows:
        return {"kind": "internal", "known": False, "sources": used,
                "failed": failed, "finding": "",
                "note": "подтверждённые источники есть, но прочитать из них "
                        "строки не удалось"}

    from .derive import (derive_actions, find_dynamics, find_entities,
                         find_speed)
    shape, findings, actions = derive_actions(rows)
    dyn = find_dynamics(rows, shape)
    speed = find_speed(rows, shape)
    ent = find_entities(rows, shape)

    live = [f for f in findings if not f.explained_away]
    dropped = [f for f in findings if f.explained_away]
    # динамика идёт ПЕРВОЙ строкой: чаще всего с вопросом про неё и приходят,
    # а разбор потерь — это ответ на другой вопрос
    head = (dyn.text + " ") if dyn is not None else ""
    # Факт о клиентах идёт сразу за динамикой: «повторные хуже разовых» —
    # это ответ на вопрос, который руководитель задаёт первым, когда падает
    # выдача: «а не занять ли снова тем, кто уже брал».
    if ent is not None and ent.repeat_is_worse is not None:
        head += ent.text + " "
    if live:
        finding = head + " ".join(f.text for f in live[:2])
    elif dropped:
        finding = head + ("Заметных перекосов, которые не объяснялись бы составом "
                          "портфеля, не нашлось: " + dropped[0].explained_away)
    else:
        finding = head + (f"Разобрано записей: {len(rows)}. Разрезов, где потери "
                          f"сосредоточены сильнее случайного, не обнаружено.")

    guessed = _ask_model(rows, shape) if with_model else {
        "note": "гипотезы локальной модели не запрашивались: разбор идёт "
                "синхронно, а модель на этой машине отвечает минутами. "
                "Всё остальное посчитано движком полностью"}

    return {
        "kind": "internal",
        "known": True,
        "sources": used,
        "hypotheses": guessed,
        "failed": failed,
        "rows": len(rows),
        "finding": finding,
        "shape": shape.to_dict(),
        "dynamics": dyn.to_dict() if dyn is not None else None,
        "entities": ent.to_dict() if ent is not None else None,
        "speed": [s.to_dict() for s in speed[:8]],
        "findings": [f.to_dict() for f in findings],
        "actions": [a.to_dict() for a in actions] + _действия_процессов(),
        "caveats": list(shape.caveats),
        "rows_total": всего_строк,
        "sampled": урезано,
        "note": (f"прочитано локально, источников: {len(used)}; "
                 f"наружу не отправлялось ничего"
                 + (f". Разбор шёл по последним {len(rows)} строкам из "
                    f"{всего_строк}: полный проход по всем данным занимает "
                    f"минуты, и ради него пришлось бы держать вас в ожидании"
                    if урезано else "")),
    }


def _действия_процессов() -> list:
    """Отклонения процессов (этап 6 ТЗ приёма, флаг IKI_PROCESS_MINING) — тоже
    выведенные действия: «разобрать шаг «Одобрение» в филиале 37…». Читаются
    из готового разбора, журнал на запросе не пересчитывается."""
    try:
        from . import config
        if not config.process_mining_default():
            return []
        from .процессы.служба import действия
        return [д.to_dict() for д in действия()]
    except Exception:                                        # noqa: BLE001
        return []


__all__ = ["granted_sources", "read_rows", "analyse", "MAX_SOURCES", "MAX_ROWS"]
