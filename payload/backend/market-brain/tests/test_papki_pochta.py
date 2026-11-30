# -*- coding: utf-8 -*-
"""Наблюдение за папками и приём из почты (этап 5 ТЗ приёма, 09.10.2026).

Держат: положил файл — он принят после того, как перестал меняться, и онтология
пересобрана; тот же файл ещё раз (под любым именем) — дубля нет; другой
структуры — «ждёт подтверждения» с причиной словами, папка красная, человек
принимает или отклоняет; исправленный файл заменяет свою прежнюю версию, новые
копятся; файлы не удаляются и не перемещаются без настройки; недоступная папка —
вслух; DBF старой 1С; почта — только чтение, только разрешённые отправители,
пароль только в secrets.json.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from iki.integrations import папки, почта
from iki.integrations.health import здоровье
from iki.integrations.store import IntegrationStore, сбросить_кэш
from tests._подставная_почта import ЛОГИН, ПАРОЛЬ, ПодставнаяПочта, письмо


@pytest.fixture
def среда(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IKI_FOLDER_WATCH", "1")
    monkeypatch.delenv("IKI_MAIL_INTAKE", raising=False)
    monkeypatch.delenv("IKI_PII_AT_INGEST", raising=False)
    сбросить_кэш()
    п = tmp_path / "Отчёты филиалов"
    п.mkdir()
    return п


def _csv(путь: Path, строк: int = 5, *, филиал: str = "Ташкент", лишняя: bool = False,
         без_суммы: bool = False, сдвиг: int = 0) -> Path:
    шапка = ["Номер договора", "Филиал", "Сумма выдачи", "Дата выдачи"]
    if без_суммы:
        шапка.remove("Сумма выдачи")
    if лишняя:
        шапка.append("Комиссия")
    строки = [";".join(шапка)]
    for i in range(строк):
        знач = {"Номер договора": f"{филиал[:3].upper()}-{i + 1 + сдвиг:04d}", "Филиал": филиал,
                "Сумма выдачи": str(1000 + 10 * i + сдвиг), "Дата выдачи": f"2026-09-{i % 28 + 1:02d}",
                "Комиссия": "12"}
        строки.append(";".join(знач[к] for к in шапка))
    путь.write_text("\n".join(строки) + "\n", encoding="utf-8")
    return путь


class _Онтология:
    def __init__(self):
        self.вызовов = 0

    def __call__(self, store):
        self.вызовов += 1
        return {"объектов": 0}


def _наблюдать(п, **кв):
    store = IntegrationStore()
    итог = папки.создать(store, str(п), **кв)
    онто = _Онтология()
    return store, итог["наблюдение"], папки.Наблюдатель(store, пауза=0, онтология=онто), онто


def _дважды(н):
    """Первый взгляд запоминает размер, второй — принимает (размер не менялся)."""
    return н.пройти() + н.пройти()


def _строки_папки(store, наблюдение):
    return [r for r in store.ingest_log() if r["binding_id"] != наблюдение["binding_id"]
            and store.get_binding(r["binding_id"])["endpoint"].startswith(f"папка://{наблюдение['id']}/")]


def test_положил_файл_принят_и_онтология_пересобрана(среда):
    _csv(среда / "Ташкент сентябрь.csv")
    store, н, наблюдатель, онто = _наблюдать(среда)
    assert наблюдатель.пройти() == [], "первый взгляд — только запомнить размер"
    итоги = наблюдатель.пройти()
    assert [и["статус"] for и in итоги] == ["принят"] and итоги[0]["строк"] == 5
    assert len(_строки_папки(store, н)) == 5 and онто.вызовов == 1
    здор = {и["binding_id"]: и for и in здоровье(store)["источники"]}
    assert здор[н["binding_id"]]["статус"] == "ок" and "последний файл принят" in здор[н["binding_id"]]["сказано"]
    # файловые подключения папки в плашку не выносятся
    assert len(здор) == 1
    assert (среда / "Ташкент сентябрь.csv").exists(), "принятый файл не трогается без настройки"


def test_дописываемый_файл_ждёт_пока_не_перестанет_меняться(среда):
    _csv(среда / "образец.csv", 2)
    store, н, наблюдатель, _ = _наблюдать(среда, только_новые=True)
    ф = _csv(среда / "Самарканд.csv", 3, филиал="Самарканд")
    наблюдатель.пройти()
    _csv(ф, 9, филиал="Самарканд")                 # копирование ещё идёт — файл вырос
    assert наблюдатель.пройти() == []
    итоги = наблюдатель.пройти()
    assert [(и["имя"], и["статус"], и["строк"]) for и in итоги] == [("Самарканд.csv", "принят", 9)]


def test_тот_же_файл_второй_раз_не_принимается(среда):
    ф = _csv(среда / "Фергана.csv", 4, филиал="Фергана")
    store, н, наблюдатель, онто = _наблюдать(среда)
    _дважды(наблюдатель)
    было = len(store.ingest_log())
    for копия in ("Фергана (копия).csv", "Фергана — ещё раз.csv"):
        shutil.copy(ф, среда / копия)
        итоги = _дважды(наблюдатель)
        assert [и["статус"] for и in итоги] == ["повтор"], копия
        assert "уже принят" in итоги[0]["причина"]
    assert len(store.ingest_log()) == было and онто.вызовов == 1
    assert len(store.bindings()) == 2, "папка + один файл; на повторы подключений не заводится"


def test_исправленный_файл_заменяет_свою_версию_новые_копятся(среда):
    ф = _csv(среда / "Андижан.csv", 4, филиал="Андижан")
    store = IntegrationStore()
    н = папки.создать(store, str(среда))["наблюдение"]
    часы = [time.time()]
    наблюдатель = папки.Наблюдатель(store, пауза=0, онтология=_Онтология(), часы=lambda: часы[0])
    _дважды(наблюдатель)
    часы[0] += 3600                                  # исправление пришло через час
    time.sleep(0.01)
    _csv(ф, 4, филиал="Андижан", сдвиг=500)           # исправленный отчёт того же филиала
    _csv(среда / "Бухара.csv", 3, филиал="Бухара")
    итоги = _дважды(наблюдатель)
    assert sorted((и["имя"], и["статус"]) for и in итоги) == [("Андижан.csv", "принят"), ("Бухара.csv", "принят")]
    строки = _строки_папки(store, н)
    андижан = [r for r in строки if r["props"].get("region") == "Андижан" or "АНД" in str(r["pk"])]
    assert len(строки) == 7, "4 строки исправленной версии + 3 Бухары, прежняя версия скрыта"
    assert all("АНД-05" in str(r["pk"]) or "АНД-050" in str(r["pk"]) for r in андижан)


def test_другая_структура_ждёт_подтверждения(среда):
    _csv(среда / "образец.csv", 3)
    store, н, наблюдатель, _ = _наблюдать(среда)
    _дважды(наблюдатель)
    _csv(среда / "Нукус.csv", 3, филиал="Нукус", лишняя=True)
    _csv(среда / "Карши.csv", 3, филиал="Карши", без_суммы=True)
    итоги = {и["имя"]: и for и in _дважды(наблюдатель)}
    assert итоги["Нукус.csv"]["статус"] == "ждёт" and итоги["Нукус.csv"]["причина"] == "появилась колонка «Комиссия»"
    assert итоги["Карши.csv"]["причина"] == "пропала колонка «Сумма выдачи»"
    assert len(_строки_папки(store, н)) == 3, "ждущие не приняты"
    папка_здор = next(и for и in здоровье(store)["источники"] if и["binding_id"] == н["binding_id"])
    assert папка_здор["статус"] == "ждёт_подтверждения" and папка_здор["цвет"] == "красный"
    assert "ждёт подтверждения" in папка_здор["сказано"]
    # человек принимает «Нукус» — новая структура становится нормой
    папки.решить(store, н["id"], итоги["Нукус.csv"]["хеш"], "принять")
    assert len(_строки_папки(store, н)) == 6
    _csv(среда / "Термез.csv", 2, филиал="Термез", лишняя=True)
    assert [и["статус"] for и in _дважды(наблюдатель)] == ["принят"], "та же новая структура — без вопросов"
    папки.решить(store, н["id"], итоги["Карши.csv"]["хеш"], "отклонить")
    assert папки.ожидающие(store, н["id"]) == []
    папка_здор = next(и for и in здоровье(store)["источники"] if и["binding_id"] == н["binding_id"])
    assert папка_здор["статус"] == "ок"


def test_ждущие_той_же_структуры_принимаются_одним_решением(среда):
    _csv(среда / "образец.csv", 3)
    store, н, наблюдатель, _ = _наблюдать(среда)
    _дважды(наблюдатель)
    for ф in ("А.csv", "Б.csv", "В.csv"):
        _csv(среда / ф, 2, филиал=ф[0] * 4, лишняя=True)
    ждут = {и["имя"]: и for и in _дважды(наблюдатель)}
    assert {и["статус"] for и in ждут.values()} == {"ждёт"}
    папки.решить(store, н["id"], ждут["А.csv"]["хеш"], "принять")
    assert папки.ожидающие(store, н["id"]) == [] and len(_строки_папки(store, н)) == 3 + 6


def test_перенос_только_по_настройке_и_без_удаления(среда):
    _csv(среда / "отчёт.csv", 2)
    store, н, наблюдатель, _ = _наблюдать(среда, после_приёма="в_принято")
    _дважды(наблюдатель)
    assert not (среда / "отчёт.csv").exists() and (среда / "Принято" / "отчёт.csv").exists()
    _csv(среда / "отчёт.csv", 3, сдвиг=7)
    _дважды(наблюдатель)
    assert sorted(п.name for п in (среда / "Принято").iterdir()) == ["отчёт (1).csv", "отчёт.csv"]


def test_недоступная_папка_вслух(среда, tmp_path):
    _csv(среда / "отчёт.csv", 2)
    store, н, наблюдатель, _ = _наблюдать(среда)
    _дважды(наблюдатель)
    в_сторону = tmp_path / "переименована"
    среда.rename(в_сторону)
    итог = наблюдатель.пройти()
    assert итог[0]["статус"] == "недоступна" and "недоступна" in итог[0]["причина"]
    здор = next(и for и in здоровье(store)["источники"] if и["binding_id"] == н["binding_id"])
    assert здор["статус"] == "ошибка" and "недоступна" in здор["сказано"]
    в_сторону.rename(среда)
    наблюдатель.пройти()
    здор = next(и for и in здоровье(store)["источники"] if и["binding_id"] == н["binding_id"])
    assert здор["статус"] == "ок"


def test_dbf_старой_1с(среда):
    from tests.test_priyom_lyubogo import _dbf
    _dbf(среда / "ВЫГРУЗКА.DBF")
    store, н, наблюдатель, _ = _наблюдать(среда)
    итоги = _дважды(наблюдатель)
    assert [и["статус"] for и in итоги] == ["принят"] and итоги[0]["строк"] == 2   # удалённая запись не берётся


def test_служебные_и_чужие_файлы_не_берутся(среда):
    _csv(среда / "образец.csv", 2)
    store, н, наблюдатель, _ = _наблюдать(среда, только_новые=True)
    (среда / "~$образец.xlsx").write_bytes(b"lock")
    (среда / "отчёт.csv.part").write_text("a;b\n1;2\n", encoding="utf-8")
    (среда / "фото.jpg").write_bytes(b"\xff\xd8")
    assert _дважды(наблюдатель) == []


def test_через_минуту_в_онтологии(среда):
    """Настоящая самосборка на временном каталоге: от файла в папке до объектов
    онтологии — меньше минуты."""
    from iki.онтология.платформа import открыть
    store = IntegrationStore()
    _csv(среда / "образец.csv", 3)
    н = папки.создать(store, str(среда), только_новые=True)["наблюдение"]
    наблюдатель = папки.Наблюдатель(store, пауза=1.0)
    t0 = time.time()
    _csv(среда / "Наманган.csv", 40, филиал="Наманган")
    итоги = []
    while not итоги and time.time() - t0 < 60:
        итоги = наблюдатель.пройти()
        time.sleep(0.5)
    прошло = time.time() - t0
    assert итоги and итоги[0]["статус"] == "принят" and наблюдатель.последняя_онтология["ok"]
    assert прошло < 60
    о = открыть()
    try:
        по_типам = о.состояние()["по_типам"]
    finally:
        о.закрыть()
    записей = sum(n for т, n in по_типам.items() if т.startswith("АвтоЗапись_") and "Наманган" in т)
    assert записей == 40, по_типам


def test_демон_приёма_и_кнопка_папку_не_трогают(среда, monkeypatch):
    from iki.integrations_daemon import IntegrationsDaemon
    _csv(среда / "отчёт.csv", 2)
    store, н, наблюдатель, _ = _наблюдать(среда)
    _дважды(наблюдатель)
    итоги = IntegrationsDaemon(store=store).run_once()
    assert итоги and all(и["ok"] and not и["accepted"] for и in итоги)
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        с = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=30)
        с.request("POST", "/api/sources/sync", body=json.dumps({"binding_id": н["binding_id"]}),
                  headers={"Content-Type": "application/json"})
        ответ = json.loads(с.getresponse().read())
        с.request("GET", "/api/sources")
        список = json.loads(с.getresponse().read())["sources"]
        с.request("GET", "/api/folders")
        папки_экран = json.loads(с.getresponse().read())
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert ответ["ok"] is False and "наблюдатель" in ответ["detail"]
    assert [s["binding_id"] for s in список] == [н["binding_id"]], "файловые подключения — не в таблице"
    assert папки_экран["папки"][0]["принято_файлов"] == 1


def test_маршруты_папок_и_флаг(среда, monkeypatch):
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    _csv(среда / "образец.csv", 3)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def запрос(метод, путь, тело=None):
        с = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=30)
        с.request(метод, путь, body=json.dumps(тело) if тело is not None else None,
                  headers={"Content-Type": "application/json"})
        о = с.getresponse()
        return о.status, json.loads(о.read())
    try:
        код, итог = запрос("POST", "/api/folders", {"папка": str(среда)})
        assert код == 200 and итог["ok"] and итог["полей"]
        код, ош = запрос("POST", "/api/folders", {"папка": str(среда / "нет такой")})
        assert код == 400 and "не найдена" in ош["error"]
        монитор = папки.Наблюдатель(IntegrationStore(), пауза=0, онтология=_Онтология())
        _csv(среда / "чужой.csv", 2, лишняя=True)
        _дважды(монитор)
        код, экран = запрос("GET", "/api/folders")
        ждёт = экран["папки"][0]["ждут"]
        assert len(ждёт) == 1 and "Комиссия" in ждёт[0]["причина"]
        код, р = запрос("POST", "/api/folders/decide", {"наблюдение": экран["папки"][0]["id"],
                                                        "хеш": ждёт[0]["хеш"], "решение": "принять"})
        assert код == 200 and р["файл"]["статус"] == "принят"
        monkeypatch.delenv("IKI_FOLDER_WATCH")
        код, _ = запрос("GET", "/api/folders")
        assert код == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


# ------------------------------------------------------------------- почта
def _ящик(store, сервер, отправители=("@filial.uz", "boss@firma.uz")):
    return почта.создать(store, сервер="127.0.0.1", порт=сервер.порт, ssl=False, логин=ЛОГИН,
                         пароль=ПАРОЛЬ, отправители=list(отправители))


def test_почта_только_чтение_и_разрешённые_отправители(среда, monkeypatch):
    monkeypatch.setenv("IKI_MAIL_INTAKE", "1")
    отчёт = _csv(среда / "образец.csv", 4, филиал="Хива").read_bytes()
    письма = [письмо("Хива <hiva@filial.uz>", "Отчёт", [("Хива.csv", отчёт), ("фото.jpg", b"\xff\xd8")]),
              письмо("spam@evil.example", "Счёт", [("счёт.csv", отчёт)]),
              письмо("boss@firma.uz", "Сводка", [("..\\..\\сводка.csv", отчёт)])]
    store = IntegrationStore()
    with ПодставнаяПочта(письма) as сервер:
        _ящик(store, сервер)
        итоги = почта.пройти(store)
        assert итоги[0]["ok"] and итоги[0]["писем"] == 3
        assert any("evil.example" in п for п in итоги[0]["пропущено"])
        assert any("фото.jpg" in п and "не таблица" in п for п in итоги[0]["пропущено"])
        повторно = почта.пройти(store)
        команды = list(сервер.команды)
    сохранено = sorted(str(п.relative_to(почта.папка_ящика(store.ящики()[0]["id"])))
                       for п in почта.папка_ящика(store.ящики()[0]["id"]).rglob("*") if п.is_file())
    assert сохранено == [os.path.join("boss@firma.uz", "сводка.csv"), os.path.join("hiva@filial.uz", "Хива.csv")]
    assert повторно[0]["писем"] == 0, "второй заход новых писем не берёт"
    # только чтение: EXAMINE, BODY.PEEK, и ни одной команды, меняющей ящик
    assert any(к.startswith("EXAMINE") for к in команды) and not any(к.startswith("SELECT") for к in команды)
    assert all("BODY.PEEK" in к for к in команды if "FETCH" in к)
    assert not any(к.split()[0] in ("STORE", "COPY", "MOVE", "EXPUNGE", "APPEND", "DELETE") or
                   (к.startswith("UID") and к.split()[1] in ("STORE", "COPY", "MOVE", "EXPUNGE"))
                   for к in команды)
    # папка ящика встала под наблюдение по первому вложению и принимает его
    н = next(x for x in store.наблюдения() if x["источник"].startswith("почта"))
    итоги = _дважды(папки.Наблюдатель(store, пауза=0, онтология=_Онтология()))
    assert sorted(и["статус"] for и in итоги) == ["повтор", "принят"], "одинаковые вложения — один приём"
    # пароль — только в secrets.json
    for файл in Path(os.environ["IKI_DATA_DIR"]).rglob("*"):
        if файл.is_file() and файл.name != "secrets.json" and файл.suffix in (".json", ".ndjson", ".csv"):
            assert ПАРОЛЬ not in файл.read_text(encoding="utf-8", errors="ignore"), файл.name
    assert н["binding_id"]


def test_почта_неверный_пароль_вслух(среда, monkeypatch):
    monkeypatch.setenv("IKI_MAIL_INTAKE", "1")
    store = IntegrationStore()
    with ПодставнаяПочта([]) as сервер:
        почта.создать(store, сервер="127.0.0.1", порт=сервер.порт, ssl=False, логин=ЛОГИН,
                      пароль="не-тот", отправители=["@filial.uz"])
        итог = почта.пройти(store)[0]
    assert итог["ok"] is False and "отказал во входе" in итог["ошибка"] and "не-тот" not in итог["ошибка"]
    assert store.ящики()[0]["ошибка"] == итог["ошибка"]


def test_без_списка_отправителей_ничего_не_берётся(среда, monkeypatch):
    monkeypatch.setenv("IKI_MAIL_INTAKE", "1")
    отчёт = _csv(среда / "образец.csv", 2).read_bytes()
    store = IntegrationStore()
    with ПодставнаяПочта([письмо("hiva@filial.uz", "Отчёт", [("Хива.csv", отчёт)])]) as сервер:
        _ящик(store, сервер, отправители=())
        итог = почта.пройти(store)[0]
    assert итог["сохранено"] == [] and any("не задан список" in п for п in итог["пропущено"])


def test_пароль_ящика_с_кириллицей(среда, monkeypatch):
    """LOGIN в imaplib пропускает только ASCII: пароль «Отчёт2026» ронял вход
    ошибкой кодировки. Такой пароль идёт через AUTHENTICATE PLAIN (UTF-8)."""
    monkeypatch.setenv("IKI_MAIL_INTAKE", "1")
    отчёт = _csv(среда / "образец.csv", 2).read_bytes()
    store = IntegrationStore()
    with ПодставнаяПочта([письмо("hiva@filial.uz", "Отчёт", [("Хива.csv", отчёт)])]) as сервер:
        сервер.пароль = "Отчёт-2026"
        почта.создать(store, сервер="127.0.0.1", порт=сервер.порт, ssl=False, логин=ЛОГИН,
                      пароль="Отчёт-2026", отправители=["@filial.uz"])
        итог = почта.пройти(store)[0]
        assert итог["ok"] and len(итог["сохранено"]) == 1
        assert any(к.startswith("AUTHENTICATE PLAIN") for к in сервер.команды)
