# -*- coding: utf-8 -*-
"""Инкрементная синхронизация: забирать новое и изменённое, а не всю таблицу.

ЗАЧЕМ (09.10.2026, ТЗ «автоматический приём данных», этап 3). Каждая
синхронизация забирала таблицу целиком: на сотнях филиалов это часы и нагрузка
на базу клиента. А транспорт к тому же резал выборку на 100 000 строк молча —
у таблицы в миллион строк платформа видела десятую часть и не говорила об этом.

КАК. У подключения — «водяной знак»: колонка, по которой видно новое (дата
изменения или растущий номер), и последнее принятое значение. Колонку
предлагает автопривязка (:func:`кандидат`), подтверждает человек — без
подтверждения подключение забирается целиком, как раньше. Флаг ``IKI_INCREMENTAL``.

* SQL: ``SELECT * FROM (<запрос>) AS src WHERE поле > ? ORDER BY поле LIMIT n``
  пачками; значение уходит ПАРАМЕТРОМ (склейка строки с данными из базы клиента
  — это инъекция), имя колонки проверено и взято в кавычки диалекта. Строки с
  одинаковым значением на границе пачки дочитываются отдельно (``= ?``), иначе
  при ``> последнее`` хвост пачки терялся бы, а пачка из одних равных значений
  крутилась бы на месте. Строки с пустым водяным знаком инкрементом не видны —
  их ловит сверка.
* REST: то же параметром запроса (``watermark_param``), если API его понимает;
  иначе — целиком, как раньше.
* Сверка (:func:`сверить`): раз в сутки (``IKI_RECONCILE_HOURS``) или раз в N
  синхронизаций (``IKI_RECONCILE_EVERY``) — полное чтение источника, счёт и
  контрольная сумма по ключам против журнала. Удаления и правки задним числом
  (строка изменилась, а водяной знак — нет) видны в плашке этапа 1; изменённые и
  пропущенные строки принимаются заново, удалённые — только называются (журнал
  дописываемый, стирать из него нельзя).

Вид источника («журнал событий» — ключ повторяется, или «снимок») решается на
ПЕРВОЙ (полной) загрузке и запоминается: на пачке из тысячи новых строк ключ
может случайно оказаться уникальным, и журнал платежей схлопнулся бы как снимок.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import re
import time
from typing import Any, Callable, Dict, Iterator, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

#: Строк в одной пачке инкрементной выборки — заведомо меньше предела транспорта
#: (100 000), чтобы пачка не обрезалась молча.
ПАЧКА = 5000


def включено() -> bool:
    from .. import config
    return config.incremental_default()


def режим(binding: Any, platform: Any, transport: Any) -> str:
    """``sql`` / ``rest`` / ``odata`` — подключение забирается инкрементом; пусто — целиком."""
    if not включено() or not getattr(binding, "watermark_field", ""):
        return ""
    if platform.transport == "sql" and getattr(transport, "placeholder", None):
        return "sql"
    if platform.transport == "rest" and getattr(binding, "watermark_param", ""):
        return "rest"
    if platform.transport == "odata" and getattr(transport, "это_1с", False):
        return "odata"                      # 1С: $filter по дате (этап 4 ТЗ приёма)
    return ""


# ------------------------------------------------------------ значения знака
def в_хранимое(v: Any) -> Any:
    """Значение водяного знака → JSON (дата-время помнит, что она дата-время)."""
    if isinstance(v, _dt.datetime):
        return {"дата-время": v.isoformat()}
    if isinstance(v, _dt.date):
        return {"дата": v.isoformat()}
    if isinstance(v, decimal.Decimal):
        return {"десятичное": str(v)}
    if isinstance(v, (bytes, bytearray)):
        return {"байты": bytes(v).hex()}
    return v


def из_хранимого(v: Any) -> Any:
    if isinstance(v, dict):
        if "дата-время" in v:
            return _dt.datetime.fromisoformat(v["дата-время"])
        if "дата" in v:
            return _dt.date.fromisoformat(v["дата"])
        if "десятичное" in v:
            return decimal.Decimal(v["десятичное"])
        if "байты" in v:
            return bytes.fromhex(v["байты"])
    return v


# ------------------------------------------------------------------ SQL
_ПЛОХОЕ_ИМЯ = re.compile(r"[\"`\[\];\x00-\x1f]|--|/\*")


def _в_кавычках(имя: str, диалект: str) -> str:
    """Имя колонки в кавычках диалекта. Имя приходит из подтверждённой человеком
    привязки, но в запрос оно встаёт текстом — поэтому кавычки и разделители в
    нём запрещены вовсе, а не экранируются."""
    if not имя or _ПЛОХОЕ_ИМЯ.search(имя):
        raise ValueError(f"недопустимое имя колонки водяного знака: {имя!r}")
    if диалект == "mysql":
        return f"`{имя}`"
    if диалект == "mssql":
        return f"[{имя}]"
    return f'"{имя}"'


def _запрос(диалект: str, ph: str, запрос: str, поле: str, *, сравнение: str,
            пачка: int) -> str:
    q = запрос.strip().rstrip(";").strip()
    условие = f"{поле} IS NOT NULL"
    if сравнение:
        условие += f" AND {поле} {сравнение} {ph}"
    предел = "" if сравнение == "=" else str(int(пачка))
    if диалект == "mssql":
        верх = f"TOP ({предел}) " if предел else ""
        return f"SELECT {верх}* FROM ({q}) AS src WHERE {условие} ORDER BY {поле}"
    хвост = f" LIMIT {предел}" if предел else ""
    return f"SELECT * FROM ({q}) AS src WHERE {условие} ORDER BY {поле}{хвост}"


def _ключ_строки(строка: Dict[str, Any], поле: str) -> str:
    if поле in строка:
        return поле
    for к in строка:
        if str(к).lower() == поле.lower():
            return к
    raise ValueError(f"колонки водяного знака «{поле}» нет в выборке источника")


def строки_sql(run: Callable, запрос: str, поле: str, последнее: Any = None,
               пачка: int = ПАЧКА) -> Iterator[Dict[str, Any]]:
    """Строки источника с водяным знаком строго больше ``последнее``, по порядку."""
    диалект = getattr(run, "dialect", "sqlite")
    ph = getattr(run, "placeholder", "?")
    поле_кв = _в_кавычках(поле, диалект)
    ключ: Optional[str] = None
    while True:
        if последнее is None:
            строки = run(_запрос(диалект, ph, запрос, поле_кв, сравнение="", пачка=пачка), ())
        else:
            строки = run(_запрос(диалект, ph, запрос, поле_кв, сравнение=">", пачка=пачка),
                         (последнее,))
        if not строки:
            return
        if ключ is None:
            ключ = _ключ_строки(строки[0], поле)
        if len(строки) < пачка:
            yield from строки
            return
        # Пачка полная: строки с её последним значением могут продолжаться за
        # пределом — их дочитываем отдельно, все, а дальше идём строго выше.
        макс = строки[-1][ключ]
        yield from (с for с in строки if с[ключ] != макс)
        yield from run(_запрос(диалект, ph, запрос, поле_кв, сравнение="=", пачка=пачка), (макс,))
        последнее = макс


def строки_без_знака(run: Callable, запрос: str, поле: str) -> List[Dict[str, Any]]:
    """Строки с пустым водяным знаком — инкремент их не видит, видит сверка."""
    диалект = getattr(run, "dialect", "sqlite")
    q = запрос.strip().rstrip(";").strip()
    return run(f"SELECT * FROM ({q}) AS src WHERE {_в_кавычках(поле, диалект)} IS NULL", ())


# ------------------------------------------------------------------ REST
def адрес_rest(url: str, параметр: str, последнее: Any) -> str:
    """URL с параметром «с какого значения»; без последнего — как был."""
    if последнее is None or not параметр:
        return url
    ч = urlsplit(url)
    пары = [(к, з) for к, з in parse_qsl(ч.query, keep_blank_values=True) if к != параметр]
    знач = последнее.isoformat() if isinstance(последнее, (_dt.date, _dt.datetime)) else str(последнее)
    пары.append((параметр, знач))
    return urlunsplit((ч.scheme, ч.netloc, ч.path, urlencode(пары), ч.fragment))


# ------------------------------------------------------- кандидат автопривязки
_ДАТА_ИЗМЕНЕНИЯ = ("updated_at", "updatedat", "updated", "modified", "modified_at",
                   "modifiedat", "last_modified", "lastmodified", "changed_at", "changedat",
                   "change_date", "changedate", "датаизменения", "дата_изменения",
                   "изменено", "изменен", "датаизм", "timestamp", "rowversion",
                   "last_update", "lastupdate", "updatetime", "update_time", "o_zgartirilgan")
_РАСТУЩИЙ_НОМЕР = ("id", "rowid", "row_id", "record_id", "recordid", "seq", "sequence",
                   "номер_записи", "ид", "идентификатор")


def _имя(к: Any) -> str:
    return re.sub(r"[\s\-]+", "_", str(к).strip().lower())


def _похоже_на_дату(v: Any) -> bool:
    if isinstance(v, (_dt.date, _dt.datetime)):
        return True
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?", str(v or "")) or
                re.match(r"^\d{1,2}\.\d{1,2}\.\d{4}", str(v or "")))


def кандидат(строки: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Колонка-кандидат в водяной знак по образцу строк источника.

    Дата изменения лучше растущего номера: номер видит только новые строки, а
    дата — ещё и правки. Решение за человеком — здесь только предложение."""
    if not строки:
        return None
    колонки = list(строки[0].keys())
    for к in колонки:
        if _имя(к) in _ДАТА_ИЗМЕНЕНИЯ or _имя(к).replace("_", "") in _ДАТА_ИЗМЕНЕНИЯ:
            значения = [с.get(к) for с in строки if с.get(к) not in (None, "")]
            if значения and all(_похоже_на_дату(v) for v in значения):
                return {"поле": к, "вид": "дата изменения", "ловит_правки": True,
                        "почему": f"колонка «{к}» — дата изменения записи: видно и новые строки, и правки"}
    for к in колонки:
        if _имя(к) in _РАСТУЩИЙ_НОМЕР:
            значения = [с.get(к) for с in строки if с.get(к) not in (None, "")]
            if значения and all(isinstance(v, int) or str(v).isdigit() for v in значения) \
                    and len(set(значения)) == len(значения):
                return {"поле": к, "вид": "растущий номер", "ловит_правки": False,
                        "почему": (f"колонка «{к}» — уникальный номер записи: видно новые строки; "
                                   "правки задним числом поймает только ежедневная сверка")}
    return None


# --------------------------------------------------------------- сверка
def пора_сверять(состояние: Dict[str, Any], сейчас: Optional[float] = None) -> bool:
    from .. import config
    сейчас = time.time() if сейчас is None else сейчас
    каждые = config.incremental_reconcile_every()
    if каждые and int(состояние.get("синхронизаций_с_сверки") or 0) >= каждые:
        return True
    часы = config.incremental_reconcile_hours()
    было = float(состояние.get("сверка_at") or 0)
    return bool(часы) and (сейчас - было) >= часы * 3600.0


def сверить(binding: Any, transport: Any, store: Any, *, hub: Any = None,
            сейчас: Optional[float] = None) -> Dict[str, Any]:
    """Полная сверка источника с журналом: счёт и контрольная сумма по ключам."""
    from . import directory, governance
    from .runtime import IntegrationHub, _row_pk
    from ..wde.model import content_hash
    сейчас = time.time() if сейчас is None else сейчас
    bid = binding.binding_id
    состояние = store.состояние_инкремента(bid)
    журнал_событий = bool(состояние.get("журнал_событий"))
    platform = directory.get_platform(binding.platform_key)
    if platform.transport == "sql" and getattr(transport, "placeholder", None):
        запрос = binding.endpoint or f"SELECT * FROM {binding.platform_key}"
        сырьё = list(строки_sql(transport, запрос, binding.watermark_field, None))
        сырьё += строки_без_знака(transport, запрос, binding.watermark_field)
    elif platform.transport == "odata" and getattr(transport, "это_1с", False):
        # 1С — весь объект без предела одного захода: обрезанная выборка
        # показала бы хвост таблицы «удалённым в источнике».
        from .коннектор_1с import строки as строки_1с
        сырьё = list(строки_1с(transport, binding.endpoint, без_предела=True))
    else:
        from .base import DEFAULT_CONNECTORS
        сырьё = list(DEFAULT_CONNECTORS[platform.transport].pull(binding, transport))
    источник: Dict[str, str] = {}
    по_ключу: Dict[str, Dict[str, Any]] = {}
    for строка in сырьё:
        if not isinstance(строка, dict):
            continue
        props, _pii = governance.minimize(строка, binding)
        if not props:
            continue
        pk = _row_pk(строка, props, binding)
        if журнал_событий:
            pk = f"{pk}:{content_hash(bid, props)[:12]}"
        источник[pk] = content_hash(bid, props)
        по_ключу[pk] = строка
    наш = {r["pk"]: content_hash(bid, r.get("props") or {}) for r in store.ingest_log(bid)}
    не_было = sorted(pk for pk in источник if pk not in наш)
    удалено = sorted(pk for pk in наш if pk not in источник)
    изменено = sorted(pk for pk in источник if pk in наш and наш[pk] != источник[pk])
    принято = 0
    if не_было or изменено:
        строки = [по_ключу[pk] for pk in не_было + изменено]
        # Транспорт-список без параметров: принимается как есть, водяной знак
        # не двигается — это починка прошлого, а не новый заход.
        отчёт = (hub or IntegrationHub(store=store)).sync(binding, lambda _q, _п=(), с=строки: с)
        принято = отчёт.accepted
    итог = {"at": сейчас, "в_источнике": len(источник), "в_журнале": len(наш),
            "не_было": len(не_было), "удалено_в_источнике": len(удалено),
            "изменено_задним_числом": len(изменено), "принято_заново": принято,
            "примеры_удалённых": удалено[:5], "примеры_изменённых": изменено[:5]}
    состояние.update({"сверка_at": сейчас, "сверка": итог, "синхронизаций_с_сверки": 0})
    store.записать_состояние_инкремента(bid, состояние)
    return итог


def словами_сверка(итог: Dict[str, Any]) -> str:
    """«сверка: удалено в источнике 3, изменено задним числом 2 (принято заново 2)»."""
    части = []
    if итог.get("удалено_в_источнике"):
        части.append(f"удалено в источнике {итог['удалено_в_источнике']}")
    if итог.get("изменено_задним_числом"):
        части.append(f"изменено задним числом {итог['изменено_задним_числом']}")
    if итог.get("не_было"):
        части.append(f"не было принято {итог['не_было']}")
    if not части:
        return ""
    хвост = f" (принято заново {итог['принято_заново']})" if итог.get("принято_заново") else ""
    return "сверка нашла расхождение: " + ", ".join(части) + хвост


__all__ = ["ПАЧКА", "включено", "режим", "в_хранимое", "из_хранимого", "строки_sql",
           "строки_без_знака", "адрес_rest", "кандидат", "пора_сверять", "сверить",
           "словами_сверка"]
