# -*- coding: utf-8 -*-
"""Подставная 1С: стандартный интерфейс OData 8.3 на учебных данных.

Тестовой 1С нет (ТЗ приёма, этап 4), поэтому коннектор проверяется на этом
сервере — только стандартная библиотека (``http.server``). Он отдаёт то же, что
публикация 1С: служебный документ (``?$format=json``), ``$metadata`` (EDMX со
ссылками через ассоциации) и наборы записей с ``$top``/``$skip``/``$orderby``/
``$filter``; требует Basic-вход; умеет то, что бывает у живой 1С по сети:
401, таймаут, обрыв посреди ответа, неопубликованный объект (404).

Учебная торговая база: организации, контрагенты, номенклатура, склады,
физические лица; реализации и поступления; регистр накопления «Продажи».
Ссылки — настоящие GUID, пустая ссылка и пустая дата — как в 1С.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import random
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

ПУТЬ = "/trade/odata/standard.odata"
ЛОГИН, ПАРОЛЬ = "Администратор", "секрет-1с"
ПУСТАЯ = "00000000-0000-0000-0000-000000000000"

#: Свойства объектов: (имя, тип EDM, куда ведёт ссылка или None).
СХЕМА: Dict[str, List[Tuple[str, str, Optional[str]]]] = {
    "Catalog_Организации": [("Ref_Key", "Edm.Guid", None), ("DataVersion", "Edm.String", None),
                            ("DeletionMark", "Edm.Boolean", None), ("Code", "Edm.String", None),
                            ("Description", "Edm.String", None), ("ИНН", "Edm.String", None)],
    "Catalog_Контрагенты": [("Ref_Key", "Edm.Guid", None), ("DataVersion", "Edm.String", None),
                            ("DeletionMark", "Edm.Boolean", None), ("Parent_Key", "Edm.Guid", "Catalog_Контрагенты"),
                            ("IsFolder", "Edm.Boolean", None), ("Code", "Edm.String", None),
                            ("Description", "Edm.String", None), ("ИНН", "Edm.String", None),
                            ("Комментарий", "Edm.String", None)],
    "Catalog_Номенклатура": [("Ref_Key", "Edm.Guid", None), ("DeletionMark", "Edm.Boolean", None),
                             ("Code", "Edm.String", None), ("Description", "Edm.String", None),
                             ("Артикул", "Edm.String", None)],
    "Catalog_Склады": [("Ref_Key", "Edm.Guid", None), ("Code", "Edm.String", None),
                       ("Description", "Edm.String", None)],
    "Catalog_ФизическиеЛица": [("Ref_Key", "Edm.Guid", None), ("Code", "Edm.String", None),
                               ("Description", "Edm.String", None), ("ДатаРождения", "Edm.DateTime", None),
                               ("Телефон", "Edm.String", None)],
    "Document_РеализацияТоваровУслуг": [
        ("Ref_Key", "Edm.Guid", None), ("DataVersion", "Edm.String", None),
        ("DeletionMark", "Edm.Boolean", None), ("Number", "Edm.String", None),
        ("Date", "Edm.DateTime", None), ("Posted", "Edm.Boolean", None),
        ("Организация_Key", "Edm.Guid", "Catalog_Организации"),
        ("Контрагент_Key", "Edm.Guid", "Catalog_Контрагенты"),
        ("Склад_Key", "Edm.Guid", "Catalog_Склады"),
        ("Ответственный_Key", "Edm.Guid", "Catalog_ФизическиеЛица"),
        ("СуммаДокумента", "Edm.Double", None), ("Комментарий", "Edm.String", None),
        ("Товары", "Collection(StandardODATA.Document_РеализацияТоваровУслуг_Товары_RowType)", None)],
    "Document_ПоступлениеТоваровУслуг": [
        ("Ref_Key", "Edm.Guid", None), ("Number", "Edm.String", None),
        ("Date", "Edm.DateTime", None), ("Posted", "Edm.Boolean", None),
        ("Организация_Key", "Edm.Guid", "Catalog_Организации"),
        ("Контрагент_Key", "Edm.Guid", "Catalog_Контрагенты"),
        ("Склад_Key", "Edm.Guid", "Catalog_Склады"),
        ("СуммаДокумента", "Edm.Double", None)],
    "AccumulationRegister_Продажи_RecordType": [
        ("Recorder", "Edm.String", None), ("Recorder_Type", "Edm.String", None),
        ("Period", "Edm.DateTime", None), ("LineNumber", "Edm.Int64", None),
        ("Active", "Edm.Boolean", None),
        ("Номенклатура_Key", "Edm.Guid", "Catalog_Номенклатура"),
        ("Контрагент_Key", "Edm.Guid", "Catalog_Контрагенты"),
        ("Количество", "Edm.Double", None), ("Сумма", "Edm.Double", None)],
    # опубликованы, но не объекты этапа: табличная часть и регистр сведений
    "Document_РеализацияТоваровУслуг_Товары": [
        ("Ref_Key", "Edm.Guid", None), ("LineNumber", "Edm.Int64", None),
        ("Номенклатура_Key", "Edm.Guid", "Catalog_Номенклатура"), ("Количество", "Edm.Double", None)],
    "InformationRegister_ЦеныНоменклатуры": [
        ("Period", "Edm.DateTime", None), ("Номенклатура_Key", "Edm.Guid", "Catalog_Номенклатура"),
        ("Цена", "Edm.Double", None)],
}


def _guid(rnd: random.Random) -> str:
    return str(uuid.UUID(int=rnd.getrandbits(128), version=4))


class Данные:
    """Учебная база. Документы идут по возрастанию даты, у каждого своя секунда."""

    def __init__(self, *, документов: int = 1200, поступлений: int = 300, семя: int = 11) -> None:
        self.rnd = random.Random(семя)
        r = self.rnd
        self.наборы: Dict[str, List[Dict[str, Any]]] = {к: [] for к in СХЕМА}
        self.наборы["Catalog_Организации"] = [
            {"Ref_Key": _guid(r), "DataVersion": "AAAAAQAAAAA=", "DeletionMark": False, "Code": f"00000000{i}",
             "Description": имя, "ИНН": f"30{i}123456"} for i, имя in enumerate(["ООО «Торговый дом»", "ООО «Опт»"], 1)]
        группа = {"Ref_Key": _guid(r), "DataVersion": "x", "DeletionMark": False, "Parent_Key": ПУСТАЯ,
                  "IsFolder": True, "Code": "000000000", "Description": "Покупатели", "ИНН": "",
                  "Комментарий": ""}
        self.наборы["Catalog_Контрагенты"] = [группа] + [
            {"Ref_Key": _guid(r), "DataVersion": "x", "DeletionMark": False, "Parent_Key": группа["Ref_Key"],
             "IsFolder": False, "Code": f"{i:09d}", "Description": f"ООО «Клиент {i}»", "ИНН": f"{200000000 + i}",
             "Комментарий": f"звонил менеджер, тел. +99890{i:07d}"} for i in range(1, 61)]
        self.наборы["Catalog_Номенклатура"] = [
            {"Ref_Key": _guid(r), "DeletionMark": False, "Code": f"{i:09d}", "Description": f"Товар {i}",
             "Артикул": f"А-{i:04d}"} for i in range(1, 41)]
        self.наборы["Catalog_Склады"] = [
            {"Ref_Key": _guid(r), "Code": f"{i:09d}", "Description": f"Склад {г}"}
            for i, г in enumerate(["Ташкент", "Самарканд", "Фергана", "Бухара"], 1)]
        self.наборы["Catalog_ФизическиеЛица"] = [
            {"Ref_Key": _guid(r), "Code": f"{i:09d}", "Description": ф, "ДатаРождения": f"19{80 + i}-0{i}-1{i}T00:00:00",
             "Телефон": f"+998 90 123 45 6{i}"}
            for i, ф in enumerate(["Каримов Азиз Рустамович", "Юсупова Дилноза Бахтияровна",
                                   "Иванов Пётр Сергеевич"], 1)]
        self.начало = dt.datetime(2026, 1, 1, 9, 0, 0)
        self.секунда = 0
        self.добавить_реализации(документов)
        for _ in range(поступлений):
            self._поступление()

    def _время(self) -> str:
        self.секунда += 3571                    # ~1 ч между документами, всегда новая секунда
        return (self.начало + dt.timedelta(seconds=self.секунда)).strftime("%Y-%m-%dT%H:%M:%S")

    def _из(self, набор: str) -> Dict[str, Any]:
        элементы = [с for с in self.наборы[набор] if not с.get("IsFolder")]
        return self.rnd.choice(элементы)

    def добавить_реализации(self, n: int) -> List[Dict[str, Any]]:
        новые = []
        r = self.rnd
        for _ in range(n):
            номер = len(self.наборы["Document_РеализацияТоваровУслуг"]) + 1
            дата = self._время()
            контрагент = self._из("Catalog_Контрагенты")["Ref_Key"]
            строки = []
            for ln in range(1, r.randint(1, 3) + 1):
                кол = float(r.randint(1, 20))
                цена = float(r.randint(5, 500)) * 1000
                строки.append({"LineNumber": ln, "Номенклатура_Key": self._из("Catalog_Номенклатура")["Ref_Key"],
                               "Количество": кол, "Сумма": кол * цена})
            док = {"Ref_Key": _guid(r), "DataVersion": "x", "DeletionMark": False, "Number": f"ТД00-{номер:06d}",
                   "Date": дата, "Posted": True,
                   "Организация_Key": self._из("Catalog_Организации")["Ref_Key"],
                   "Контрагент_Key": контрагент, "Склад_Key": self._из("Catalog_Склады")["Ref_Key"],
                   "Ответственный_Key": (self._из("Catalog_ФизическиеЛица")["Ref_Key"] if номер % 5 else ПУСТАЯ),
                   "СуммаДокумента": sum(с["Сумма"] for с in строки), "Комментарий": "",
                   "Товары": [{**с, "Ref_Key": None} for с in строки]}
            self.наборы["Document_РеализацияТоваровУслуг"].append(док)
            for с in строки:
                self.наборы["AccumulationRegister_Продажи_RecordType"].append({
                    "Recorder": док["Ref_Key"], "Recorder_Type": "StandardODATA.Document_РеализацияТоваровУслуг",
                    "Period": дата, "LineNumber": с["LineNumber"], "Active": True,
                    "Номенклатура_Key": с["Номенклатура_Key"], "Контрагент_Key": контрагент,
                    "Количество": с["Количество"], "Сумма": с["Сумма"]})
            новые.append(док)
        return новые

    def _поступление(self) -> None:
        r = self.rnd
        номер = len(self.наборы["Document_ПоступлениеТоваровУслуг"]) + 1
        self.наборы["Document_ПоступлениеТоваровУслуг"].append({
            "Ref_Key": _guid(r), "Number": f"ПТ00-{номер:06d}", "Date": self._время(), "Posted": True,
            "Организация_Key": self._из("Catalog_Организации")["Ref_Key"],
            "Контрагент_Key": self._из("Catalog_Контрагенты")["Ref_Key"],
            "Склад_Key": self._из("Catalog_Склады")["Ref_Key"],
            "СуммаДокумента": float(r.randint(10, 900)) * 10000})


def метаданные() -> str:
    """EDMX v3 в форме, которую отдаёт 1С: ссылки — навигационные свойства через ассоциации."""
    ns = "StandardODATA"
    типы, ассоциации, наборы = [], [], []
    for набор, свойства in СХЕМА.items():
        ключ = "Ref_Key" if any(и == "Ref_Key" for и, _, _ in свойства) else "Recorder"
        строки = [f'<EntityType Name="{набор}"><Key><PropertyRef Name="{ключ}"/></Key>']
        for имя, тип, куда in свойства:
            строки.append(f'<Property Name="{имя}" Type="{тип}" Nullable="true"/>')
            if куда:
                нав = имя[:-4]
                отн = f"{набор}_{нав}"
                строки.append(f'<NavigationProperty Name="{нав}" Relationship="{ns}.{отн}" '
                              f'FromRole="Begin" ToRole="End"/>')
                ассоциации.append(f'<Association Name="{отн}"><End Role="Begin" Type="{ns}.{набор}" '
                                  f'Multiplicity="*"/><End Role="End" Type="{ns}.{куда}" '
                                  f'Multiplicity="0..1"/></Association>')
        строки.append("</EntityType>")
        типы.append("".join(строки))
        наборы.append(f'<EntitySet Name="{набор}" EntityType="{ns}.{набор}"/>')
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<edmx:Edmx xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx" Version="1.0">'
            '<edmx:DataServices xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" '
            'm:DataServiceVersion="3.0">'
            f'<Schema xmlns="http://schemas.microsoft.com/ado/2009/11/edm" Namespace="{ns}">'
            + "".join(типы) + "".join(ассоциации)
            + f'<EntityContainer Name="{ns}" m:IsDefaultEntityContainer="true">' + "".join(наборы)
            + "</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>")


_ФИЛЬТР = re.compile(r"^\s*([\wА-Яа-яЁё]+)\s+(ge|gt|le|lt|eq)\s+(.+?)\s*$")


def _значение(лит: str) -> Any:
    м = re.match(r"^datetime'(.+)'$", лит)
    if м:
        return м.group(1)
    м = re.match(r"^guid'(.+)'$", лит)
    if м:
        return м.group(1)
    if лит.startswith("'") and лит.endswith("'"):
        return лит[1:-1].replace("''", "'")
    if лит in ("true", "false"):
        return лит == "true"
    return float(лит) if "." in лит else int(лит)


def _сравнить(a: Any, оп: str, b: Any) -> bool:
    if a is None:
        return False
    return {"ge": a >= b, "gt": a > b, "le": a <= b, "lt": a < b, "eq": a == b}[оп]


class Подставная1С:
    """Поднять: ``with Подставная1С() as с1: с1.адрес …``. Режимы сбоев —
    атрибуты: ``задержка`` (с), ``обрыв_на`` ({набор: номер запроса к набору}),
    ``не_опубликовано`` (набор → 404)."""

    def __init__(self, данные: Optional[Данные] = None, *, порт: int = 0) -> None:
        self.данные = данные or Данные()
        self.порт = порт
        self.задержка = 0.0
        self.обрыв_на: Dict[str, int] = {}
        self.не_опубликовано: set = set()
        self.запросы: List[Tuple[str, Dict[str, str]]] = []
        self._счёт: Dict[str, int] = {}
        self._замок = threading.Lock()
        self._сервер: Optional[ThreadingHTTPServer] = None

    @property
    def адрес(self) -> str:
        return f"http://127.0.0.1:{self._сервер.server_address[1]}{ПУТЬ}"

    def запросы_к(self, набор: str) -> List[Dict[str, str]]:
        return [п for н, п in self.запросы if н == набор]

    def __enter__(self) -> "Подставная1С":
        подставная = self

        class Обработчик(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):                      # тихо
                pass

            def _ответ(self, код: int, тело: bytes, тип: str, extra: Optional[Dict[str, str]] = None) -> None:
                self.send_response(код)
                self.send_header("Content-Type", тип)
                self.send_header("Content-Length", str(len(тело)))
                for к, в in (extra or {}).items():
                    self.send_header(к, в)
                self.end_headers()
                self.wfile.write(тело)

            def do_GET(self):                               # noqa: N802
                ч = urlsplit(self.path)
                путь = unquote(ч.path)
                пары = dict(parse_qsl(ч.query, keep_blank_values=True))
                ожидалось = "Basic " + base64.b64encode(f"{ЛОГИН}:{ПАРОЛЬ}".encode("utf-8")).decode()
                if self.headers.get("Authorization") != ожидалось:
                    return self._ответ(401, b"", "text/plain", {"WWW-Authenticate": 'Basic realm="1C"'})
                if not путь.startswith(ПУТЬ):
                    return self._ответ(404, b"not found", "text/plain")
                хвост = путь[len(ПУТЬ):].strip("/")
                if подставная.задержка:
                    time.sleep(подставная.задержка)
                if хвост == "":
                    тело = {"odata.metadata": f"{ПУТЬ}/$metadata",
                            "value": [{"name": н, "url": н} for н in СХЕМА]}
                    return self._ответ(200, json.dumps(тело, ensure_ascii=False).encode(), "application/json")
                if хвост == "$metadata":
                    return self._ответ(200, метаданные().encode("utf-8"), "application/xml")
                набор = хвост
                if набор not in СХЕМА or набор in подставная.не_опубликовано:
                    тело = {"odata.error": {"code": "", "message": {"lang": "ru", "value": "Не найден"}}}
                    return self._ответ(404, json.dumps(тело, ensure_ascii=False).encode(), "application/json")
                with подставная._замок:
                    подставная.запросы.append((набор, пары))
                    подставная._счёт[набор] = подставная._счёт.get(набор, 0) + 1
                    номер = подставная._счёт[набор]
                строки = list(подставная.данные.наборы[набор])
                if "$filter" in пары:
                    м = _ФИЛЬТР.match(пары["$filter"])
                    if not м:
                        return self._ответ(400, b'{"odata.error":{"message":{"value":"bad filter"}}}',
                                           "application/json")
                    поле, оп, лит = м.groups()
                    знач = _значение(лит)
                    строки = [с for с in строки if _сравнить(с.get(поле), оп, знач)]
                for поле in reversed([п.strip() for п in пары.get("$orderby", "").split(",") if п.strip()]):
                    строки.sort(key=lambda с, п=поле: (с.get(п) is None, str(с.get(п)) if not isinstance(
                        с.get(п), (int, float)) else f"{с.get(п):020.4f}"))
                пропуск = int(пары.get("$skip", 0) or 0)
                верх = int(пары.get("$top", 0) or 0) or len(строки)
                страница = строки[пропуск:пропуск + верх]
                тело = json.dumps({"odata.metadata": f"{ПУТЬ}/$metadata#{набор}", "value": страница},
                                  ensure_ascii=False).encode("utf-8")
                if подставная.обрыв_на.get(набор) == номер:
                    # Заголовки и половина тела — и соединение рвётся.
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(тело)))
                    self.end_headers()
                    self.wfile.write(тело[:len(тело) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                return self._ответ(200, тело, "application/json")

        self._сервер = ThreadingHTTPServer(("127.0.0.1", self.порт), Обработчик)
        self._сервер.daemon_threads = True
        threading.Thread(target=self._сервер.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a) -> None:
        if self._сервер is not None:
            self._сервер.shutdown()
            self._сервер.server_close()


ОБЪЕКТЫ_ЭТАПА = ["Catalog_Организации", "Catalog_Контрагенты", "Catalog_Номенклатура", "Catalog_Склады",
                 "Catalog_ФизическиеЛица", "Document_РеализацияТоваровУслуг",
                 "Document_ПоступлениеТоваровУслуг", "AccumulationRegister_Продажи_RecordType"]
