# -*- coding: utf-8 -*-
"""Коннектор к 1С 8.3 через стандартный OData (этап 4 ТЗ приёма, 09.10.2026).

Тестовой 1С нет — всё на подставном OData-сервере (``tests/_подставная_1с.py``).
Держат: список объектов и своя карта полей 1С (общая автопривязка читала
«Number» телефоном); постраничная выборка; вся подставная 1С ложится в
онтологию со связями по ссылкам ``*_Key``; повторный заход забирает только
новое; обрыв на середине не даёт дублей; 401, таймаут и 404 — вслух и без
пароля; пароль — только в secrets.json; без флага коннектора не видно.
"""
from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest

from iki.integrations import directory, инкремент
from iki.integrations import коннектор_1с as К
from iki.integrations.runtime import IntegrationHub
from iki.integrations.store import IntegrationStore, сбросить_кэш
from iki.integrations.transports import BlockedTarget
from tests._подставная_1с import ЛОГИН, ОБЪЕКТЫ_ЭТАПА, ПАРОЛЬ, Подставная1С

РЕАЛИЗАЦИЯ = "Document_РеализацияТоваровУслуг"
СЕКРЕТ = f"{ЛОГИН}:{ПАРОЛЬ}"


@pytest.fixture
def среда(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IKI_1C_ODATA", "1")
    monkeypatch.delenv("IKI_INCREMENTAL", raising=False)
    monkeypatch.delenv("IKI_PII_AT_INGEST", raising=False)
    сбросить_кэш()
    return tmp_path / "data"


def _подключить(с1, наборы=ОБЪЕКТЫ_ЭТАПА, *, store=None, страница=500, секрет=СЕКРЕТ):
    """Как маршрут /api/sources/1c/connect: подключение и схема на объект."""
    store = store or IntegrationStore()
    т = К.транспорт_1с(секрет, страница=страница)
    о = К.объекты(т, с1.адрес)
    итог = {}
    for набор in наборы:
        б, схема = К.привязка(о["база"], набор, о["метаданные"][набор], credentials_ref="")
        store.put_binding(б)
        store.записать_схему_1с(б.binding_id, схема)
        итог[набор] = б
    return итог, т, store


def test_объекты_и_карта_полей_1с(среда):
    with Подставная1С() as с1:
        о = К.объекты(К.транспорт_1с(СЕКРЕТ), с1.адрес)
    наборы = {x["набор"]: x for x in о["объекты"]}
    # табличная часть и регистр сведений — не объекты этапа
    assert set(наборы) == set(ОБЪЕКТЫ_ЭТАПА) and о["всего_в_публикации"] == 10
    assert наборы[РЕАЛИЗАЦИЯ]["водяной_знак"] == "Date"
    assert наборы["AccumulationRegister_Продажи_RecordType"]["водяной_знак"] == "Period"
    к = К.карта_полей(РЕАЛИЗАЦИЯ, о["метаданные"][РЕАЛИЗАЦИЯ])
    поля = {m.source_field: m for m in к["field_map"]}
    assert к["pk_field"] == "Ref_Key" and поля["Ref_Key"].target_prop == "pk"
    # Общая автопривязка читала «Number» ТЕЛЕФОНОМ и помечала личным.
    assert поля["Number"].target_prop == "номер_документа" and not поля["Number"].is_pii
    assert поля["Date"].target_prop == "period"
    assert поля["Контрагент_Key"].target_prop == "Контрагент" and поля["Контрагент_Key"].category == "ссылка"
    assert к["ссылки"]["Контрагент"] == ["Catalog_Контрагенты"]
    assert поля["СуммаДокумента"].target_prop == "income" and поля["СуммаДокумента"].transform == "to_number"
    assert "Комментарий" not in поля and "DataVersion" not in поля and "Товары" not in поля
    физ = {m.source_field: m for m in К.карта_полей("Catalog_ФизическиеЛица",
                                                     о["метаданные"]["Catalog_ФизическиеЛица"])["field_map"]}
    assert физ["Description"].target_prop == "name" and физ["Description"].is_pii
    assert физ["ДатаРождения"].target_prop == "дата_рождения" and физ["ДатаРождения"].is_pii
    рег = К.карта_полей("AccumulationRegister_Продажи_RecordType",
                        о["метаданные"]["AccumulationRegister_Продажи_RecordType"])
    assert рег["pk_field"] == К.КЛЮЧ_РЕГИСТРА and рег["ссылки"]["регистратор"] == ["*"]


def test_постраничная_выборка_целиком(среда):
    with Подставная1С() as с1:
        п, т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        отчёт = IntegrationHub(store=store).sync(п[РЕАЛИЗАЦИЯ], т)
        запросы = с1.запросы_к(РЕАЛИЗАЦИЯ)
    assert отчёт.accepted == 1200 and not отчёт.truncated
    assert [з["$skip"] for з in запросы] == ["0", "500", "1000"] and {з["$top"] for з in запросы} == {"500"}
    assert all(з["$orderby"] == "Ref_Key" for з in запросы)
    журнал = store.ingest_log(п[РЕАЛИЗАЦИЯ].binding_id)
    assert len(журнал) == 1200 and len({r["pk"] for r in журнал}) == 1200


def test_предел_одного_захода_вслух(среда):
    with Подставная1С() as с1:
        п, _т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        т = К.транспорт_1с(СЕКРЕТ, страница=300, max_rows=1000)
        отчёт = IntegrationHub(store=store).sync(п[РЕАЛИЗАЦИЯ], т)
        assert отчёт.accepted == 1000 and отчёт.truncated
        assert "предел одного захода" in отчёт.note
        # ровно на пределе — не обрезка: 1С знает, была ли запись сверх
        т2 = К.транспорт_1с(СЕКРЕТ, страница=300, max_rows=1200)
        assert not IntegrationHub(store=store).sync(п[РЕАЛИЗАЦИЯ], т2).truncated


def test_подставная_1с_целиком_в_онтологию_со_связями(среда, tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_PII_AT_INGEST", "1")
    from iki.онтология import мир, самосборка
    from iki.онтология.платформа import Онтология
    with Подставная1С() as с1:
        п, т, store = _подключить(с1)
        for б in п.values():
            assert IntegrationHub(store=store).sync(б, т).accepted > 0
        данные = с1.данные.наборы
    о = Онтология(tmp_path / "онто")
    try:
        мир.объявить(о)
        имена = {б.binding_id: б.name for б in п.values()}
        отч = самосборка.собрать(о, store.stream_ingest(), имена_источников=имена,
                                  найти_статьи=lambda v: [])
    finally:
        о.закрыть()
    объявленные = [вн for вн in отч["внешние_ключи"] if вн.get("объявлена")]
    по_колонке = {(вн["из"], вн["колонка"], вн["в"]): вн["опора"] for вн in объявленные}
    бид = {н: б.binding_id for н, б in п.items()}
    реал, рег = бид[РЕАЛИЗАЦИЯ], бид["AccumulationRegister_Продажи_RecordType"]
    # каждый документ связан с контрагентом, складом и организацией
    assert по_колонке[(реал, "Контрагент", бид["Catalog_Контрагенты"])] == 1200
    assert по_колонке[(реал, "Склад", бид["Catalog_Склады"])] == 1200
    ответственных = sum(1 for д in данные[РЕАЛИЗАЦИЯ] if д["Ответственный_Key"] != К.ПУСТАЯ_ССЫЛКА)
    assert по_колонке[(реал, "Ответственный", бид["Catalog_ФизическиеЛица"])] == ответственных
    # регистр: регистратор (составной тип) находит свой документ, а не «любой»
    движений = len(данные["AccumulationRegister_Продажи_RecordType"])
    assert по_колонке[(рег, "регистратор", реал)] == движений
    assert (рег, "регистратор", бид["Document_ПоступлениеТоваровУслуг"]) not in по_колонке
    assert по_колонке[(рег, "Номенклатура", бид["Catalog_Номенклатура"])] == движений
    # иерархия справочника: элементы — в группе
    assert по_колонке[(бид["Catalog_Контрагенты"], "родитель", бид["Catalog_Контрагенты"])] == 60
    assert отч["счёт"]["связей"] >= sum(по_колонке.values())
    # GUID ссылок сущностями онтологии не стали
    assert not any(any(к.endswith((".Контрагент", ".Склад", ".регистратор")) for к in с["из_колонок"])
                   for с in отч["сущности"])
    # личные данные карточки физлица обезличены, а ссылка на неё — цела
    физ = store.ingest_log(бид["Catalog_ФизическиеЛица"])
    assert физ and all(str(r["props"]["name"]).startswith("отп:") for r in физ)
    assert all(str(r["props"]["дата_рождения"]).startswith("отп:") for r in физ)
    текст = "".join(п_.read_text(encoding="utf-8", errors="ignore")
                    for п_ in Path(среда).rglob("*") if п_.is_file() and п_.suffix in (".ndjson", ".json"))
    assert "Каримов" not in текст and "+998 90 123 45 61" not in текст
    assert "звонил менеджер" not in текст, "свободный текст «Комментарий» не берётся"


def test_повторный_заход_только_новое(среда, monkeypatch):
    monkeypatch.setenv("IKI_INCREMENTAL", "1")
    with Подставная1С() as с1:
        п, т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        б = п[РЕАЛИЗАЦИЯ]
        б.watermark_field = "Date"                       # подтверждено человеком
        store.put_binding(б)
        первый = IntegrationHub(store=store).sync(б, т)
        assert первый.accepted == 1200
        было_запросов = len(с1.запросы_к(РЕАЛИЗАЦИЯ))
        с1.данные.добавить_реализации(30)
        второй = IntegrationHub(store=store).sync(б, т)
        новые = с1.запросы_к(РЕАЛИЗАЦИЯ)[было_запросов:]
    # «ge», а не «gt»: последний документ прошлого захода берётся повторно и
    # схлопывается по ключу — документ с той же секундой не теряется.
    assert второй.accepted == 31
    assert all(з["$filter"].startswith("Date ge datetime'") for з in новые)
    assert all(з["$orderby"] == "Date,Ref_Key" for з in новые)
    assert len(новые) == 2, "два прохода приёма по одной странице"
    журнал = store.ingest_log(б.binding_id)
    assert len(журнал) == 1230 and len({r["pk"] for r in журнал}) == 1230


def test_обрыв_на_середине_не_даёт_дублей(среда, monkeypatch):
    with Подставная1С() as с1:
        п, т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        б = п[РЕАЛИЗАЦИЯ]
        # Целиком: обрыв на второй странице — в журнал не легло ничего.
        с1.обрыв_на[РЕАЛИЗАЦИЯ] = 2
        with pytest.raises(К.Обрыв1С, match="оборвалась"):
            IntegrationHub(store=store).sync(б, т)
        assert store.ingest_log(б.binding_id) == []
        assert IntegrationHub(store=store).sync(б, т).accepted == 1200
        assert len(store.ingest_log(б.binding_id)) == 1200
        # Инкремент, обрыв на ВТОРОМ проходе, когда первая страница уже записана.
        monkeypatch.setenv("IKI_INCREMENTAL", "1")
        monkeypatch.setattr(IntegrationHub, "ПАКЕТ", 100)
        б2 = п[РЕАЛИЗАЦИЯ].__class__.from_dict({**б.to_dict(), "binding_id": "b_1c_inc",
                                                 "watermark_field": "Date"})
        store.put_binding(б2)
        уже = len(с1.запросы_к(РЕАЛИЗАЦИЯ))
        с1.обрыв_на[РЕАЛИЗАЦИЯ] = уже + 5             # проход 1 — 3 страницы, проход 2 — вторая
        with pytest.raises(К.Обрыв1С):
            IntegrationHub(store=store).sync(б2, т)
        частично = len(store.ingest_log("b_1c_inc"))
        assert 0 < частично < 1200
        assert "последнее" not in store.состояние_инкремента("b_1c_inc"), "знак не сдвинут"
        повтор = IntegrationHub(store=store).sync(б2, т)
    журнал = store.ingest_log("b_1c_inc")
    assert повтор.accepted == 1200 and len(журнал) == 1200 and len({r["pk"] for r in журнал}) == 1200


def test_сверка_ловит_правку_и_удаление_в_1с(среда, monkeypatch):
    monkeypatch.setenv("IKI_INCREMENTAL", "1")
    with Подставная1С() as с1:
        п, т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        б = п[РЕАЛИЗАЦИЯ]
        б.watermark_field = "Date"
        store.put_binding(б)
        IntegrationHub(store=store).sync(б, т)
        документы = с1.данные.наборы[РЕАЛИЗАЦИЯ]
        документы[10]["СуммаДокумента"] += 1_000_000           # правка без смены даты
        удалён = документы.pop(20)
        итог = инкремент.сверить(б, т, store)
    assert итог["изменено_задним_числом"] == 1 and итог["удалено_в_источнике"] == 1
    assert итог["принято_заново"] == 1 and удалён["Ref_Key"] in итог["примеры_удалённых"]


def test_401_таймаут_404_вслух_и_без_пароля(среда):
    with Подставная1С() as с1:
        with pytest.raises(К.Доступ1С) as e:
            К.объекты(К.транспорт_1с(f"{ЛОГИН}:неверный-пароль"), с1.адрес)
        assert "401" in str(e.value) and "неверный-пароль" not in str(e.value)
        assert ЛОГИН not in str(e.value)
        с1.не_опубликовано.add("Catalog_Склады")
        with pytest.raises(К.Ошибка1С, match="не опубликован"):
            list(К.строки(К.транспорт_1с(СЕКРЕТ), с1.адрес + "/Catalog_Склады"))
        с1.задержка = 2.5
        with pytest.raises(К.Ошибка1С, match="не ответила за 1 с"):
            К.объекты(К.транспорт_1с(СЕКРЕТ, таймаут=1), с1.адрес)
        с1.задержка = 0
    with pytest.raises(К.Ошибка1С, match="не принимает соединение"):
        К.транспорт_1с(СЕКРЕТ, таймаут=3).текст("http://127.0.0.1:9/b/odata/standard.odata/")


def test_демон_пишет_ошибку_1с_вслух(среда):
    from iki.integrations.secrets import SecretStore
    from iki.integrations_daemon import IntegrationsDaemon
    with Подставная1С() as с1:
        п, _т, store = _подключить(с1, [РЕАЛИЗАЦИЯ])
        б = п[РЕАЛИЗАЦИЯ]
        рек = {**б.to_dict(), "credentials_ref": SecretStore().put(f"{ЛОГИН}:старый-пароль")}
        store.put_binding(б.__class__.from_dict(рек))
        итог = IntegrationsDaemon(store=store).run_once()[0]
    assert итог["ok"] is False and "отказала в доступе" in итог["error"]
    assert "старый-пароль" not in json.dumps(итог, ensure_ascii=False)


def test_охрана_адреса_1с():
    with pytest.raises(BlockedTarget, match="логин и пароль"):
        К.база("http://admin:pass@srv/trade")
    with pytest.raises(BlockedTarget, match="служебный"):
        К._охрана("http://169.254.169.254/x/odata/standard.odata/Catalog_А")
    with pytest.raises(BlockedTarget, match="стандартному интерфейсу OData"):
        К._охрана("http://127.0.0.1/admin/")
    assert К.база("http://srv/trade/") == "http://srv/trade/odata/standard.odata"
    assert К.база("http://srv/trade/odata/standard.odata/Catalog_А") == "http://srv/trade/odata/standard.odata"
    assert К.разобрать("http://srv/УТ/odata/standard.odata/Document_А") == (
        "http://srv/УТ/odata/standard.odata", "Document_А")
    assert К._литерал("2026-10-01T10:00:00") == "datetime'2026-10-01T10:00:00'"
    assert К._литерал("O'Neil") == "'O''Neil'"
    with pytest.raises(ValueError):
        list(К.строки(К.транспорт_1с(fetch_fn=lambda u: "{}"), "http://s/b/odata/standard.odata/Document_А",
                      поле="Date) or (1 eq 1", после="x"))


def test_без_флага_1с_не_видно(среда, monkeypatch):
    monkeypatch.delenv("IKI_1C_ODATA")
    assert "1c_odata" not in {p.key for p in directory.all_platforms()}
    assert directory.get_platform("1c_odata").transport == "odata"   # сохранённые — находятся
    assert К.объявленные_ключи(["b_x"]) == []
    monkeypatch.setenv("IKI_1C_ODATA", "1")
    assert "1c_odata" in {p.key for p in directory.all_platforms()}


def _http(httpd, путь, тело):
    с = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=60)
    с.request("POST", путь, body=json.dumps(тело), headers={"Content-Type": "application/json"})
    о = с.getresponse()
    return о.status, json.loads(о.read())


def test_маршруты_объекты_и_подключение(среда, monkeypatch):
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with Подставная1С() as с1:
            вход = {"address": с1.адрес.replace("/odata/standard.odata", ""), "login": ЛОГИН,
                    "password": ПАРОЛЬ}
            код, о = _http(httpd, "/api/sources/1c/objects", вход)
            assert код == 200 and len(о["объекты"]) == 8
            код, п = _http(httpd, "/api/sources/1c/connect",
                           {**вход, "objects": [РЕАЛИЗАЦИЯ, "Catalog_Контрагенты"]})
            assert код == 200 and len(п["подключено"]) == 2
            # повторное подключение того же объекта — обновление, а не второе подключение
            код, п2 = _http(httpd, "/api/sources/1c/connect", {**вход, "objects": [РЕАЛИЗАЦИЯ]})
            assert п2["подключено"][0]["обновлено"] and len(IntegrationStore().bindings()) == 2
            bid = п["подключено"][0]["binding_id"]
            код, с = _http(httpd, "/api/sources/sync", {"binding_id": bid})
            assert код == 200 and с["ok"] and с["accepted"] == 1200
            код, ош = _http(httpd, "/api/sources/1c/objects", {**вход, "password": "не тот"})
            assert код == 502 and "401" in ош["detail"] and "не тот" not in json.dumps(ош, ensure_ascii=False)
            # кабинет читает «error»: без него неверный пароль выглядел как «HTTP 502»
            assert "отказала в доступе" in ош["error"]
            # кандидат в водяной знак уже предложен (кнопка «подтвердить» этапа 3)
            assert IntegrationStore().состояние_инкремента(bid)["предложено"]["поле"] == "Date"
            monkeypatch.delenv("IKI_1C_ODATA")
            код, _ = _http(httpd, "/api/sources/1c/objects", вход)
            assert код == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
    # пароль — только в secrets.json
    for файл in Path(среда).rglob("*"):
        if файл.is_file() and файл.name != "secrets.json":
            assert ПАРОЛЬ not in файл.read_text(encoding="utf-8", errors="ignore"), файл.name
    assert ПАРОЛЬ in (Path(среда) / "integrations" / "secrets.json").read_text(encoding="utf-8")
