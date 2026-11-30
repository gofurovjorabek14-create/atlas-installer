# -*- coding: utf-8 -*-
"""Коннектор к 1С:Предприятие 8.3 через стандартный интерфейс OData
(09.10.2026, этап 4 ТЗ приёма; флаг ``IKI_1C_ODATA``, по умолчанию выключен).

ЗАЧЕМ. 1С — главный учёт в Узбекистане, а в каталоге она числилась общим REST:
один адрес, один JSON, ни справочников, ни ссылок между ними, ни постраничной
выборки. Живая проверка автопривязки на именах полей 1С показала, что общий
путь читает их неверно: «Number» (номер документа) — как ТЕЛЕФОН и помечает
личным, «Сумма» — как остаток займа, «Склад_Key» — как торговую точку.

ЧТО ДЕЛАЕТ.

* Читает публикацию 1С (``…/odata/standard.odata``): список объектов из
  служебного документа и их устройство из ``$metadata`` — справочники
  (``Catalog_*``), документы (``Document_*``), регистры накопления
  (``AccumulationRegister_*_RecordType``). Человек выбирает нужные; каждое —
  своё подключение со своим журналом, свежестью и сверкой.
* Забирает постранично (``$top``/``$skip`` по устойчивому порядку) только
  GET-запросами; инкремент этапа 3 — ``$filter`` по дате документа или периоду
  регистра (водяной знак ставит человек; ``ge``, а не ``gt``: граничные строки
  берутся повторно и схлопываются по ключу, а не теряются).
* Своя карта полей: ``Ref_Key`` — ключ записи, ``Date``/``Period`` — период,
  ``Number`` — номер документа, ссылки ``*_Key`` — по метаданным, куда они
  ведут (``Контрагент_Key`` → ``Catalog_Контрагенты``). Ссылки ложатся в
  онтологию СВЯЗЯМИ (``объявленные_ключи`` → самосборка) — не угаданными по
  совпадению значений, а объявленными самой 1С.
* Логин и пароль — только в ``secrets.py`` (строка «логин:пароль»), в адрес,
  журнал, отчёт и текст ошибки не попадают.

ГРАНИЦА. 1С живёт во внутренней сети клиента (сервер в офисе, а то и на этой
же машине), поэтому общая SSRF-защита REST (запрет внутренних адресов) здесь
неприменима. Вместо неё — своя: только http/https, только путь стандартного
OData 1С, только GET, без логина в адресе, служебные адреса (link-local, в том
числе облачные метаданные 169.254.*) запрещены, перенаправление — только на тот
же сервер.

Тестовой 1С нет: проверено на подставном OData-сервере (``tests/_подставная_1с.py``,
стандартная библиотека) — пагинация, фильтры, ссылки, 401, таймаут, обрыв.
"""
from __future__ import annotations

import base64
import datetime as _dt
import decimal
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import PlatformConnector
from .schema import FieldMapping, IntegrationBinding
from .transports import BlockedTarget

ПЛАТФОРМА = "1c_odata"
ПУТЬ_ODATA = "/odata/standard.odata"
#: Записей на страницу. 1С отдаёт страницу в тысячу документов за доли секунды
#: на сервере средней конфигурации; больше — дольше держит сеанс.
СТРАНИЦА = 1000
#: Сколько строк одно подключение забирает целиком (без водяного знака). Выше —
#: обрезка ВСЛУХ, как у SQL (этап 3): таблица в памяти целиком, а миллион
#: записей регистра — гигабайты.
ПРЕДЕЛ_ЦЕЛИКОМ = 200_000
ТАЙМАУТ = 60.0
ПУСТАЯ_ССЫЛКА = "00000000-0000-0000-0000-000000000000"

ВИДЫ = (("Catalog_", "справочник"), ("Document_", "документ"),
        ("AccumulationRegister_", "регистр накопления"))


def включено() -> bool:
    from .. import config
    return config.odata_1c_default()


# --------------------------------------------------------------------- ошибки
class Ошибка1С(Exception):
    """Сбой обмена с 1С. Текст безопасен для экрана: логина и пароля в нём нет."""


class Доступ1С(Ошибка1С):
    """1С отказала в доступе (401/403)."""


class Обрыв1С(Ошибка1С):
    """Связь оборвалась посреди ответа: принятое этим заходом не засчитывается."""


# --------------------------------------------------------------------- адреса
def база(адрес: str) -> str:
    """Адрес публикации 1С → корень стандартного OData (``…/odata/standard.odata``).

    Принимает и адрес базы (``http://srv/trade``), и уже полный адрес OData, и
    адрес объекта — человеку не нужно знать, где кончается одно и начинается
    другое."""
    а = (адрес or "").strip()
    if not а:
        raise ValueError("нужен адрес публикации 1С, например http://сервер/база")
    ч = urlsplit(а)
    if ч.scheme not in ("http", "https"):
        raise BlockedTarget("адрес 1С начинается с http:// или https://")
    if ч.username or ч.password:
        raise BlockedTarget("логин и пароль в адресе не пишутся — для них отдельные поля")
    путь = unquote(ч.path).rstrip("/")
    i = путь.lower().find(ПУТЬ_ODATA)
    путь = путь[:i + len(ПУТЬ_ODATA)] if i >= 0 else путь + ПУТЬ_ODATA
    return f"{ч.scheme}://{ч.netloc}{путь}"


def разобрать(endpoint: str) -> Tuple[str, str]:
    """Адрес подключения ``…/odata/standard.odata/<Объект>`` → (база, объект)."""
    б = база(endpoint)
    путь = unquote(urlsplit(endpoint).path).rstrip("/")
    хвост = путь[путь.lower().find(ПУТЬ_ODATA) + len(ПУТЬ_ODATA):].strip("/")
    if not хвост or "/" in хвост:
        raise ValueError("в адресе подключения 1С нет объекта: …/odata/standard.odata/<Объект>")
    return б, хвост


def адрес(б: str, хвост: str = "", параметры: Iterable[Tuple[str, Any]] = ()) -> str:
    """URL запроса: кириллица пути и значения параметров — в %-кодах, ``$`` в
    именах параметров — как есть (так их ждёт OData)."""
    ч = urlsplit(б)
    путь = quote(unquote(ч.path) + (("/" + хвост) if хвост else ""), safe="/$")
    запрос = "&".join(f"{к}={quote(str(з), safe=chr(39) + ',()')}" for к, з in параметры)
    return f"{ч.scheme}://{ч.netloc}{путь}" + (f"?{запрос}" if запрос else "")


def _коротко(url: str) -> str:
    """Для текста ошибки: последний кусок пути, без параметров и сервера."""
    return unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1] or url


def _охрана(url: str) -> None:
    ч = urlsplit(url)
    if ч.scheme not in ("http", "https"):
        raise BlockedTarget("адрес 1С начинается с http:// или https://")
    if ч.username or ч.password:
        raise BlockedTarget("логин и пароль в адресе не пишутся — для них отдельные поля")
    if ПУТЬ_ODATA not in unquote(ч.path).lower():
        raise BlockedTarget("адрес должен вести к стандартному интерфейсу OData 1С "
                            "(…/odata/standard.odata)")
    хост = ч.hostname or ""
    try:
        сведения = socket.getaddrinfo(хост, None)
    except socket.gaierror as e:
        raise Ошибка1С(f"сервер 1С «{хост}» не найден в сети") from e
    for с in сведения:
        ip = ipaddress.ip_address(с[4][0].split("%", 1)[0])
        if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise BlockedTarget(f"адрес {ip} служебный (link-local или групповой) — "
                                f"сервер 1С так не адресуется")


class _ТотЖеСервер(HTTPRedirectHandler):
    """Перенаправление — только на тот же сервер и в тот же OData: иначе пароль
    1С уехал бы чужому хосту вместе с заголовком."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        было, стало = urlsplit(req.full_url), urlsplit(newurl)
        if (стало.scheme, стало.netloc) != (было.scheme, было.netloc):
            raise BlockedTarget("1С перенаправляет на другой сервер — переход не выполнен")
        _охрана(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _текст_ошибки_1с(e: HTTPError) -> str:
    try:
        тело = json.loads(e.read().decode("utf-8", "replace") or "{}")
        с = ((тело.get("odata.error") or тело.get("error") or {}).get("message") or {})
        return str(с.get("value") if isinstance(с, dict) else с)[:300]
    except Exception:                                          # noqa: BLE001
        return ""


def _ошибка_http(e: HTTPError, url: str) -> Ошибка1С:
    что = _коротко(url)
    if e.code in (401, 403):
        return Доступ1С(f"1С отказала в доступе (код {e.code}): проверьте имя пользователя "
                        f"и пароль; у пользователя должно быть право на стандартный интерфейс OData")
    if e.code == 404:
        return Ошибка1С(f"1С не нашла «{что}» (код 404): объект не опубликован в стандартном "
                        f"интерфейсе OData — его включают в 1С: Администрирование → "
                        f"Настройка стандартного интерфейса OData")
    подробно = _текст_ошибки_1с(e)
    if e.code == 400:
        return Ошибка1С(f"1С не приняла запрос к «{что}» (код 400)" + (f": {подробно}" if подробно else ""))
    return Ошибка1С(f"ошибка на стороне 1С при чтении «{что}» (код {e.code})"
                    + (f": {подробно}" if подробно else ""))


# ------------------------------------------------------------------ транспорт
class Транспорт1С:
    """Доступ к одной публикации 1С: GET по адресу → текст/JSON.

    Пароль живёт только в заголовке ``Authorization`` внутри объекта; ``repr``
    его не показывает. ``fetch_fn`` подменяется в проверках."""

    это_1с = True

    def __init__(self, секрет: str = "", *, таймаут: float = ТАЙМАУТ,
                 max_bytes: int = 50_000_000, страница: int = СТРАНИЦА,
                 max_rows: int = ПРЕДЕЛ_ЦЕЛИКОМ,
                 fetch_fn: Optional[Callable[[str], str]] = None) -> None:
        self._заголовки = {"Accept": "application/json", "User-Agent": "Iki-Atlas"}
        if секрет:
            логин, _, пароль = секрет.partition(":")
            токен = base64.b64encode(f"{логин}:{пароль}".encode("utf-8")).decode("ascii")
            self._заголовки["Authorization"] = "Basic " + токен
        self.таймаут = float(таймаут)
        self.max_bytes = int(max_bytes)
        self.страница = max(1, int(страница))
        self.max_rows = int(max_rows)
        self.обрезано = False
        self.запросов = 0
        self._fetch = fetch_fn
        self._opener = build_opener(_ТотЖеСервер())

    def __repr__(self) -> str:                                  # пароль не печатается
        return f"Транспорт1С(страница={self.страница}, таймаут={self.таймаут:.0f} с)"

    def текст(self, url: str) -> str:
        self.запросов += 1
        if self._fetch is not None:
            return self._fetch(url)
        _охрана(url)
        запрос = Request(url, headers=self._заголовки, method="GET")
        try:
            with self._opener.open(запрос, timeout=self.таймаут) as ответ:
                # ОБРЫВ ПОСЕРЕДИНЕ ТЕЛА http.client МОЛЧА ОТДАЁТ ПОЛОВИНОЙ: чтение
                # с пределом (`read(n)`) недостачу против Content-Length не считает
                # ошибкой. Найдено подставной 1С: половина JSON читалась как «1С
                # ответила не JSON» — не та причина. Поэтому длина сверяется.
                длина = ответ.headers.get("Content-Length")
                длина = int(длина) if длина and длина.isdigit() else None
                if длина is not None and длина > self.max_bytes:
                    raise Ошибка1С(f"ответ 1С на «{_коротко(url)}» больше "
                                   f"{self.max_bytes // 1_000_000} МБ")
                сырьё = ответ.read() if длина is not None else ответ.read(self.max_bytes + 1)
                if длина is not None and len(сырьё) < длина:
                    raise http.client.IncompleteRead(сырьё, длина - len(сырьё))
        except HTTPError as e:
            raise _ошибка_http(e, url) from None
        except (http.client.IncompleteRead, http.client.RemoteDisconnected,
                ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            raise Обрыв1С(f"связь с 1С оборвалась посреди ответа («{_коротко(url)}»): "
                          f"принятое этим заходом не засчитано, повтор начнёт с того же места") from None
        except (TimeoutError, socket.timeout):
            raise Ошибка1С(f"1С не ответила за {self.таймаут:.0f} с («{_коротко(url)}»)") from None
        except URLError as e:
            if isinstance(e.reason, (TimeoutError, socket.timeout)):
                raise Ошибка1С(f"1С не ответила за {self.таймаут:.0f} с («{_коротко(url)}»)") from None
            if isinstance(e.reason, ConnectionRefusedError):
                raise Ошибка1С("сервер 1С не принимает соединение: веб-публикация 1С не "
                               "запущена или указан не тот адрес") from None
            raise Ошибка1С(f"сервер 1С недоступен: {e.reason}") from None
        if len(сырьё) > self.max_bytes:
            raise Ошибка1С(f"ответ 1С на «{_коротко(url)}» больше {self.max_bytes // 1_000_000} МБ")
        return сырьё.decode("utf-8-sig", "replace")

    def json(self, url: str) -> Dict[str, Any]:
        т = self.текст(url)
        try:
            д = json.loads(т)
        except ValueError:
            raise Ошибка1С(f"1С ответила на «{_коротко(url)}» не JSON — похоже, адрес ведёт "
                           f"не к стандартному интерфейсу OData") from None
        if not isinstance(д, dict):
            raise Ошибка1С(f"неожиданный ответ 1С на «{_коротко(url)}»")
        return д


def транспорт_1с(секрет: str = "", **кв) -> Транспорт1С:
    допустимые = ("таймаут", "max_bytes", "страница", "max_rows", "fetch_fn", "timeout")
    кв = {к: в for к, в in кв.items() if к in допустимые}
    if "timeout" in кв:
        кв["таймаут"] = кв.pop("timeout")
    return Транспорт1С(секрет, **кв)


# ------------------------------------------------------------------ метаданные
def _местное(тег: str) -> str:
    return тег.rsplit("}", 1)[-1]


def _без_пространства(имя: str) -> str:
    return (имя or "").rsplit(".", 1)[-1]


def разобрать_метаданные(xml: str) -> Dict[str, Dict[str, Any]]:
    """``$metadata`` (EDMX) → {объект: {"свойства": [(имя, тип)], "ключ", "ссылки"
    {поле_Key: объект_куда}, "составные": [поле, тип которого в поле_Type]}}."""
    корень = ET.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml)
    ассоциации: Dict[str, Dict[str, str]] = {}
    типы: Dict[str, Dict[str, Any]] = {}
    наборы: Dict[str, str] = {}
    for эл in корень.iter():
        м = _местное(эл.tag)
        if м == "Association":
            ассоциации[эл.get("Name", "")] = {
                к.get("Role", ""): _без_пространства(к.get("Type", ""))
                for к in эл if _местное(к.tag) == "End"}
        elif м == "EntityType":
            свойства, ключ, нав = [], [], {}
            for к in эл.iter():
                мк = _местное(к.tag)
                if мк == "Property":
                    свойства.append((к.get("Name", ""), к.get("Type", "")))
                elif мк == "PropertyRef":
                    ключ.append(к.get("Name", ""))
                elif мк == "NavigationProperty":
                    нав[к.get("Name", "")] = (_без_пространства(к.get("Relationship", "")),
                                              к.get("ToRole", ""))
            типы[эл.get("Name", "")] = {"свойства": свойства, "ключ": ключ, "нав": нав}
        elif м == "EntitySet":
            наборы[эл.get("Name", "")] = _без_пространства(эл.get("EntityType", ""))
    тип_в_набор = {т: н for н, т in наборы.items()}
    итог: Dict[str, Dict[str, Any]] = {}
    for набор, имя_типа in (наборы or {т: т for т in типы}).items():
        т = типы.get(имя_типа)
        if т is None:
            continue
        имена = {и for и, _ in т["свойства"]}
        ссылки: Dict[str, str] = {}
        for нав, (отношение, роль) in т["нав"].items():
            куда_тип = ассоциации.get(отношение, {}).get(роль, "")
            куда = тип_в_набор.get(куда_тип, куда_тип)
            if куда and f"{нав}_Key" in имена:
                ссылки[f"{нав}_Key"] = куда
        составные = [и for и in имена if f"{и}_Type" in имена and f"{и}_Key" not in имена]
        итог[набор] = {"свойства": т["свойства"], "ключ": т["ключ"], "ссылки": ссылки,
                       "составные": sorted(составные)}
    return итог


def вид_набора(имя: str, все: Iterable[str] = ()) -> str:
    """Справочник / документ / регистр накопления; пусто — объект не из этапа
    (табличные части, регистры сведений, планы счетов и прочее)."""
    if имя.startswith("AccumulationRegister_"):
        return "регистр накопления" if имя.endswith("_RecordType") else ""
    for префикс, вид in ВИДЫ[:2]:
        if имя.startswith(префикс):
            # Табличная часть («Document_Реализация_Товары») — тоже набор OData,
            # но это строки документа, а не сам объект.
            if any(имя != д and имя.startswith(д + "_") for д in все):
                return ""
            return вид
    return ""


def название(набор: str) -> str:
    """``Document_РеализацияТоваровУслуг`` → «Документ «Реализация товаров услуг»»."""
    вид = вид_набора(набор) or "объект"
    имя = набор.split("_", 1)[1] if "_" in набор else набор
    if имя.endswith("_RecordType"):
        имя = имя[:-len("_RecordType")]
    слова = re.sub(r"(?<=[а-яёa-z])(?=[А-ЯЁA-Z])", " ", имя).replace("_", " ")
    слова = слова[:1] + слова[1:].lower()
    return f"{вид[:1].upper() + вид[1:]} «{слова}»"


# ----------------------------------------------------------------- карта полей
#: Системные поля 1С → свойство записи. «Number» здесь — номер документа: общая
#: автопривязка читала его телефоном и помечала личным.
_СИСТЕМНЫЕ = {"Ref_Key": "pk", "Date": "period", "Period": "period",
              "Number": "номер_документа", "Code": "код", "Description": "наименование",
              "DeletionMark": "пометка_удаления", "Posted": "проведён", "IsFolder": "это_группа",
              "LineNumber": "номер_строки", "Active": "активна", "RecordType": "вид_движения"}
_ССЫЛКИ_СИСТЕМНЫЕ = {"Parent_Key": "родитель", "Owner_Key": "владелец", "Recorder": "регистратор"}
_НЕ_БРАТЬ = {"DataVersion", "Predefined", "PredefinedDataName", "Комментарий", "Comment"}
_ЧИСЛА = ("Edm.Decimal", "Edm.Double", "Edm.Single", "Edm.Int16", "Edm.Int32", "Edm.Int64",
          "Edm.Byte", "Edm.SByte")
#: Справочник людей: его «Description» — ФИО, а не наименование (обезличится этапом 2).
_ЛЮДИ = re.compile(r"ФизическиеЛица|ФизЛица|Сотрудник|Работник|Пациент|Учащ|Студент|"
                   r"Заемщик|Заёмщик|ЧастныеЛица", re.IGNORECASE)
_ПРОДАЖИ = re.compile(r"Реализац|Продаж|ЧекККМ|РозничнаяПродажа|ОтчетОРозничных|ОтчётОРозничных",
                      re.IGNORECASE)
_ЗАКУПКИ = re.compile(r"Поступлени|Закупк|ПриобретениеТоваров", re.IGNORECASE)
КЛЮЧ_РЕГИСТРА = "Ключ_записи"


def _словами(имя: str) -> str:
    """«ДатаРождения» → «дата_рождения» (слова слитного имени реквизита 1С)."""
    return re.sub(r"(?<=[а-яёa-z0-9])(?=[А-ЯЁA-Z])", "_", имя).replace("__", "_").lower()


def _цель_суммы(набор: str, поле: str) -> Optional[str]:
    """Главная сумма документа продажи — выручка, закупки — затраты; прочие суммы
    остаются суммами под своим именем (роль по догадке хуже честного имени)."""
    if поле not in ("СуммаДокумента", "Сумма"):
        return None
    if _ПРОДАЖИ.search(набор):
        return "income"
    if _ЗАКУПКИ.search(набор):
        return "cost"
    return None


def карта_полей(набор: str, с: Dict[str, Any]) -> Dict[str, Any]:
    """Метаданные объекта → (карта полей, поле ключа, ссылки, кандидат в водяной знак)."""
    from ..обезличивание import вид_поля
    регистр = набор.startswith("AccumulationRegister_")
    люди = набор.startswith("Catalog_") and bool(_ЛЮДИ.search(набор))
    ссылки_мета: Dict[str, str] = dict(с.get("ссылки") or {})
    составные = set(с.get("составные") or ())
    имена = {и for и, _ in с.get("свойства") or ()}
    поля: List[FieldMapping] = []
    занято: set = set()
    ссылки: Dict[str, List[str]] = {}

    def добавить(источник: str, цель: str, **кв) -> None:
        if цель in занято:
            цель = f"{цель}_{источник}"
        занято.add(цель)
        поля.append(FieldMapping(source_field=источник, target_prop=цель, **кв))

    for имя, тип in с.get("свойства") or ():
        if (not имя or имя in _НЕ_БРАТЬ or тип.startswith("Collection(")
                or (имя.endswith("_Type") and имя[:-5] in имена)):
            continue
        if имя in ссылки_мета or имя in составные or имя in _ССЫЛКИ_СИСТЕМНЫЕ:
            цель = _ССЫЛКИ_СИСТЕМНЫЕ.get(имя) or (имя[:-4] if имя.endswith("_Key") else имя)
            # Категория «ссылка»: значение — непрозрачный GUID записи 1С, не личные
            # данные (этап 2 его не обезличивает, иначе связь не сойдётся).
            добавить(имя, цель, category="ссылка")
            куда = ссылки_мета.get(имя)
            ссылки[цель] = [куда] if куда else ["*"]       # «*» — составной тип: любой объект базы
            continue
        if имя in _СИСТЕМНЫЕ:
            if люди and имя == "Description":
                добавить(имя, "name", is_pii=True, category="contact")
            else:
                добавить(имя, _СИСТЕМНЫЕ[имя])
            continue
        if тип in _ЧИСЛА:
            добавить(имя, _цель_суммы(набор, имя) or имя, transform="to_number",
                     category="financial" if имя.lower().startswith("сумм") else "general")
            continue
        # Имена реквизитов 1С слитные («ДатаРождения», «НомерТелефона»), а
        # обезличивание этапа 2 узнаёт личное поле по словам: слитное имя оно не
        # видит, и дата рождения ушла бы в журнал как есть. Поэтому личное
        # поле ложится под именем из слов («дата_рождения») — его узнаёт и
        # приём (minimize), и самосборка.
        словами = _словами(имя)
        вид = вид_поля(словами)
        if вид:
            добавить(имя, словами, is_pii=True, category="contact")
        else:
            добавить(имя, имя)

    поле_ключа = "Ref_Key" if "Ref_Key" in имена else ""
    if регистр and not поле_ключа:
        поле_ключа = КЛЮЧ_РЕГИСТРА
        добавить(КЛЮЧ_РЕГИСТРА, "pk")
    кандидат = None
    if набор.startswith("Document_") and "Date" in имена:
        кандидат = {"поле": "Date", "вид": "дата документа", "ловит_правки": False,
                    "почему": "дата документа 1С: новые документы видны сразу; правку старого "
                              "документа без смены даты поймает ежедневная сверка"}
    elif регистр and "Period" in имена:
        кандидат = {"поле": "Period", "вид": "период регистра", "ловит_правки": False,
                    "почему": "период записи регистра: новые движения видны сразу; "
                              "перепроведение задним числом поймает ежедневная сверка"}
    return {"field_map": поля, "pk_field": поле_ключа, "ссылки": ссылки, "кандидат": кандидат}


# -------------------------------------------------------------------- объекты
def объекты(транспорт: "Транспорт1С", адрес_базы: str) -> Dict[str, Any]:
    """Что опубликовано в OData этой 1С и что из этого коннектор забирает."""
    б = база(адрес_базы)
    сервис = транспорт.json(адрес(б, "", [("$format", "json")]))
    имена = [str(в.get("name") or в.get("url") or "") for в in (сервис.get("value") or [])
             if isinstance(в, dict)]
    мета = разобрать_метаданные(транспорт.текст(адрес(б, "$metadata")))
    список = []
    for имя in имена:
        вид = вид_набора(имя, имена)
        if not вид:
            continue
        с = мета.get(имя) or {}
        к = карта_полей(имя, с)
        список.append({"набор": имя, "вид": вид, "название": название(имя),
                       "полей": len(к["field_map"]), "ссылок": len(к["ссылки"]),
                       "водяной_знак": (к["кандидат"] or {}).get("поле", "")})
    порядок = {"справочник": 0, "документ": 1, "регистр накопления": 2}
    список.sort(key=lambda о: (порядок.get(о["вид"], 9), о["название"]))
    return {"база": б, "объекты": список, "всего_в_публикации": len(имена), "метаданные": мета}


# ------------------------------------------------------------------- выборка
_ИМЯ_ПОЛЯ = re.compile(r"^[A-Za-zА-Яа-яЁё_][0-9A-Za-zА-Яа-яЁё_]*$")
_ДАТА_ВРЕМЯ = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


def _литерал(v: Any) -> str:
    """Значение водяного знака → литерал ``$filter`` (OData v3, как его ждёт 1С)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float, decimal.Decimal)):
        return str(v)
    if isinstance(v, _dt.datetime):
        return f"datetime'{v.strftime('%Y-%m-%dT%H:%M:%S')}'"
    s = str(v)
    if _ДАТА_ВРЕМЯ.match(s):
        return f"datetime'{s}'"
    if re.match(r"^-?\d+(\.\d+)?$", s):
        return s
    return "'" + s.replace("'", "''") + "'"


def _плоская(строка: Dict[str, Any], набор: str) -> Dict[str, Any]:
    """Запись OData → плоская строка: без служебных ``odata.*``/``@…``, без
    табличных частей; пустая ссылка и пустая дата 1С — это «нет значения»."""
    итог: Dict[str, Any] = {}
    for к, v in строка.items():
        if "@" in к or к.startswith("odata."):
            continue
        if isinstance(v, (list, dict)):
            continue
        if v == ПУСТАЯ_ССЫЛКА or (isinstance(v, str) and v.startswith("0001-01-01T")):
            v = None
        итог[к] = v
    if набор.endswith("_RecordType") and "Ref_Key" not in итог and итог.get("Recorder"):
        итог[КЛЮЧ_РЕГИСТРА] = f"{итог['Recorder']}#{итог.get('LineNumber')}"
    return итог


def _порядок(набор: str, поле: str = "") -> str:
    ключ = "Recorder,LineNumber" if набор.endswith("_RecordType") else "Ref_Key"
    return f"{поле},{ключ}" if поле else ключ


def строки(транспорт: "Транспорт1С", endpoint: str, *, поле: str = "", после: Any = None,
           без_предела: bool = False) -> Iterator[Dict[str, Any]]:
    """Записи объекта 1С постранично; с ``поле``/``после`` — только начиная с
    этого значения водяного знака (``ge``: граница берётся повторно и
    схлопывается по ключу записи, а не теряется)."""
    б, набор = разобрать(endpoint)
    if поле and not _ИМЯ_ПОЛЯ.match(поле):
        raise ValueError(f"недопустимое имя поля водяного знака: {поле!r}")
    параметры: List[Tuple[str, Any]] = [("$format", "json"), ("$orderby", _порядок(набор, поле))]
    if поле and после is not None:
        параметры.append(("$filter", f"{поле} ge {_литерал(после)}"))
    транспорт.обрезано = False
    предел = None if без_предела else транспорт.max_rows
    шаг = транспорт.страница
    пропуск = выдано = 0
    while True:
        страница = транспорт.json(адрес(б, набор, параметры + [("$top", шаг), ("$skip", пропуск)]))
        значения = страница.get("value")
        if not isinstance(значения, list):
            raise Ошибка1С(f"в ответе 1С на «{набор}» нет списка записей")
        for с in значения:
            if not isinstance(с, dict):
                continue
            if предел is not None and выдано >= предел:
                транспорт.обрезано = True
                return
            выдано += 1
            yield _плоская(с, набор)
        if len(значения) < шаг:
            return
        пропуск += шаг


class Коннектор1С(PlatformConnector):
    """Транспорт ``odata``: подключение = один объект публикации 1С."""

    transport = "odata"

    def pull(self, binding: IntegrationBinding, transport: Any) -> List[Dict[str, Any]]:
        if not getattr(transport, "это_1с", False):
            # Готовые строки (повторный приём при сверке этапа 3: транспорт —
            # список, а не 1С).
            сырьё = transport(binding.endpoint) if callable(transport) else transport
            return [dict(r) for r in (сырьё or []) if isinstance(r, dict)]
        return list(строки(transport, binding.endpoint))

    def pull_incremental(self, binding: IntegrationBinding, transport: Any,
                         последнее: Any) -> Iterator[Dict[str, Any]]:
        return строки(transport, binding.endpoint, поле=binding.watermark_field,
                      после=последнее, без_предела=True)


def привязка(б: str, набор: str, мета_набора: Dict[str, Any], *, credentials_ref: str,
             purpose: str = "аналитика и прогноз по данным учёта 1С",
             client_id: str = "default", binding_id: str = "") -> Tuple[IntegrationBinding, Dict[str, Any]]:
    """Подключение одного объекта 1С + его схема (куда ведут ссылки, кандидат в
    водяной знак). Согласие — подтверждение человека кнопкой «Подключить»."""
    from .schema import ConsentScope
    к = карта_полей(набор, мета_набора)
    b = IntegrationBinding(
        client_id=client_id, platform_key=ПЛАТФОРМА, credentials_ref=credentials_ref,
        consent=ConsentScope(client_id=client_id, purpose=purpose, granted=True),
        field_map=к["field_map"], pk_field=к["pk_field"], endpoint=f"{б}/{набор}",
        name=f"1С: {название(набор)}", binding_id=binding_id)
    схема = {"база": б, "набор": набор, "вид": вид_набора(набор), "ссылки": к["ссылки"],
             "кандидат": к["кандидат"]}
    return b, схема


# ------------------------------------------------------- связи для онтологии
def объявленные_ключи(bids: Iterable[str], store: Any = None) -> List[Dict[str, Any]]:
    """Ссылки 1С между принятыми объектами — для самосборки онтологии.

    [{"из": bid, "колонка": свойство, "в": [bid, …]}]: колонка «Контрагент»
    документа ведёт в подключение справочника «Контрагенты» той же базы. Ссылка
    составного типа (регистратор движения) — в любой объект той же базы: GUID
    записи 1С уникален, поэтому совпадение ключа однозначно."""
    if not включено():
        return []
    from .store import IntegrationStore
    store = store or IntegrationStore()
    схемы = store.схемы_1с() if hasattr(store, "схемы_1с") else {}
    if not схемы:
        return []
    по_набору = {(с.get("база"), с.get("набор")): bid for bid, с in схемы.items()}
    итог = []
    for bid in bids:
        с = схемы.get(bid)
        if not с:
            continue
        for колонка, цели in (с.get("ссылки") or {}).items():
            if "*" in цели:
                в = [b for b, сх in схемы.items() if сх.get("база") == с.get("база")]
            else:
                в = [по_набору[(с.get("база"), ц)] for ц in цели if (с.get("база"), ц) in по_набору]
            if в:
                итог.append({"из": bid, "колонка": колонка, "в": в})
    return итог


def ключ_связи(тип_из: str, колонка: str, тип_в: str) -> str:
    """Ключ типа связи «ссылка 1С»: читаемое начало + отпечаток, чтобы обрезка
    длинных кириллических имён не склеила разные связи."""
    хвост = hashlib.sha1(f"{тип_из}|{колонка}|{тип_в}".encode("utf-8")).hexdigest()[:10]
    return f"Ссылка1С_{колонка}"[:60] + "_" + хвост


__all__ = ["ПЛАТФОРМА", "Ошибка1С", "Доступ1С", "Обрыв1С", "Транспорт1С", "транспорт_1с",
           "база", "разобрать", "адрес", "разобрать_метаданные", "вид_набора", "название",
           "карта_полей", "объекты", "строки", "Коннектор1С", "объявленные_ключи",
           "ключ_связи", "включено"]
