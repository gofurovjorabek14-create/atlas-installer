# -*- coding: utf-8 -*-
"""Обезличивание на входе (этап 2 ТЗ «автоматический приём данных», 09.10.2026).

Готово по ТЗ, когда: (1) учебный файл с ПДн проходит приём, и поиск строк по
ВСЕМУ каталогу данных не находит ни одного исходного значения; (2) сшивка по
отпечаткам даёт те же точность и полноту, что по исходным значениям.

Второе здесь проверяется сильнее, чем «числа совпали»: разбиение записей на
лица по отпечаткам ДОЛЖНО совпасть с разбиением по исходным значениям запись
в запись — отпечаток считается от той же нормализации, что у сшивки.
"""
from __future__ import annotations

import csv
import dataclasses
import os

import pytest

import test_sushchnosti_sshivka as С
from iki import обезличивание as О
from iki.сущности.сшивка import сшить_записи


@pytest.fixture
def вкл(tmp_path, monkeypatch):
    данные = tmp_path / "data"
    monkeypatch.setenv("IKI_DATA_DIR", str(данные))
    monkeypatch.setenv("IKI_PII_AT_INGEST", "1")
    О.забыть_соль()
    yield данные
    О.забыть_соль()


def _обезличить(props):
    виды = {к: О.вид_поля(к) for к in props if О.вид_поля(к)}
    return О.обезличить_поля(props, виды)


def test_флаг_по_умолчанию_атлас_включён_метатрон_нет(monkeypatch):
    """Атлас — обезличивание включено лаунчером; Метатрон — нет: его предмет —
    «что о лице записано» (ТЗ требует обезличивания для Атласа)."""
    from unittest import mock
    import start_pc
    for метатрон, ждём in ((False, "1"), (True, "0")):
        with mock.patch.dict(os.environ):
            os.environ.pop("IKI_PII_AT_INGEST", None)
            monkeypatch.setattr(start_pc, "профиль_метатрона", lambda корень="", м=метатрон: м)
            start_pc._включить_контуры()
            assert os.environ["IKI_PII_AT_INGEST"] == ждём, метатрон


def test_виды_полей():
    личные = {"ФИО": "имя", "Фамилия Имя Отчество": "имя", "client_name": "имя",
              "Заёмщик": "имя", "Телефон": "телефон", "phone": "телефон",
              "Паспорт": "паспорт", "ПИНФЛ": "пинфл", "national_id": "нац_ид",
              "E-mail": "почта", "Адрес проживания": "адрес", "Номер карты": "карта",
              "card": "карта", "Дата рождения": "дата", "dob": "дата"}
    for поле, вид in личные.items():
        assert О.вид_поля(поле) == вид, поле
    for поле in ("company_name", "Наименование", "Номер договора", "Сумма", "Филиал",
                 "год_рожд", "город", "хвост_номера"):
        assert О.вид_поля(поле) is None, поле


def test_значения_уходят_остаётся_нужное_для_анализа(вкл):
    исходное = {"name": "Каримов Шерзод Алишерович", "phone": "+998 90 123-45-67",
                "passport": "AA 1234567", "national_id": "30101901234567",
                "email": "Sher@Mail.uz", "card": "8600 1234 5678 9012", "dob": "12.03.1987",
                "address": "г. Ташкент, Юнусабадский район, ул. Амира Темура, д. 5, кв. 12",
                "сумма": 5_000_000, "company_name": "ООО Барака", "inn": "301234567"}
    вышло = _обезличить(исходное)
    текст = repr(вышло)
    for v in ("Каримов", "Шерзод", "123-45-67", "AA 1234567", "30101901234567", "Sher@",
              "8600 1234", "12.03.1987", "Амира Темура", "кв. 12"):
        assert v not in текст, v
    assert вышло["хвост_номера"] == "9012" and вышло["год_рожд"] == 1987
    assert вышло["город"] == "г. Ташкент, Юнусабадский район"
    assert вышло["сумма"] == 5_000_000 and вышло["company_name"] == "ООО Барака"
    assert вышло["inn"] == "301234567"            # ИНН юрлица — не личное
    assert _обезличить(вышло) == вышло            # второй проход ничего не меняет


def test_соль_одна_на_установку_и_не_угадывается(вкл, tmp_path, monkeypatch):
    первая = О.соль()
    assert len(первая) == 32 and О.путь_соли().is_file()
    assert О.путь_соли().is_relative_to(вкл)          # в data — в установщик не едет
    о1 = О.обезличить_значение("телефон", "901234567")
    О.забыть_соль()
    assert О.соль() == первая and О.обезличить_значение("телефон", "901234567") == о1
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "другая"))
    О.забыть_соль()
    assert О.обезличить_значение("телефон", "901234567") != о1, "без соли клиента отпечаток не воспроизвести"


def test_выключено_значит_как_раньше(tmp_path, monkeypatch):
    from iki.integrations.governance import minimize
    from iki.integrations.schema import ConsentScope, FieldMapping, IntegrationBinding
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("IKI_PII_AT_INGEST", raising=False)
    б = IntegrationBinding(binding_id="b", client_id="t", platform_key="custom_file",
                           credentials_ref="", consent=ConsentScope(client_id="t", purpose="т"),
                           field_map=[FieldMapping(source_field="ФИО", target_prop="full_name", is_pii=True)])
    props, pii = minimize({"ФИО": "Каримов Шерзод"}, б)
    assert props == {"full_name": "Каримов Шерзод"} and pii == ["full_name"]
    monkeypatch.setenv("IKI_PII_AT_INGEST", "1")
    props, pii = minimize({"ФИО": "Каримов Шерзод"}, б)
    assert props["full_name"].startswith("отп:имя:") and pii == ["full_name"]


def _разбиение(с):
    return sorted(sorted(сущ.записи) for сущ in с.сущности())


def test_сшивка_по_отпечаткам_та_же(вкл):
    люди = С._люди(300)
    записи, правда = С._записи_двух_ведомств(люди)
    # Помехи: тёзки с другой датой рождения и общий «семейный» телефон.
    записи.append({"binding_id": "ведБ", "pk": "тёзка1",
                   "props": {"fio": люди[0]["имя_лат"], "dob": "01.01.1999", "Телефон": "977777777"}})
    записи.append({"binding_id": "ведА", "pk": "семья1",
                   "props": {"full_name": "Кодиров Нодир", "phone": люди[0]["телефон"]}})
    до = сшить_записи(записи)
    после = сшить_записи([{**з, "props": _обезличить(з["props"])} for з in записи])
    assert _разбиение(после) == _разбиение(до), "разбиение на лица изменилось"
    истина = С._пары_правды(правда)
    for с in (до, после):
        найдено = С._пары(с)
        верных = len(найдено & истина)
        assert верных / max(1, len(найдено)) == 1.0
        assert верных / max(1, len(истина)) >= 0.95
    assert len(после.конфликты) == len(до.конфликты)
    текст = repr([с.to_dict() for с in после.сущности()])
    assert люди[5]["имя_кир"] not in текст and люди[5]["пинфл"] not in текст


def test_поиск_по_номеру_находит_обезличенное(вкл):
    записи = [{"binding_id": "а", "pk": "1",
               "props": _обезличить({"full_name": "Кодиров Шерзод", "pinfl": "31503870123456",
                                     "phone": "+998 90 123 45 67"})}]
    с = сшить_записи(записи)
    assert с.найти("31503870123456"), "по ПИНФЛ"
    assert с.найти("Кодиров Шерзод"), "по имени — через составной ключ"


@pytest.fixture
def учебный_файл(tmp_path):
    путь = tmp_path / "выгрузки" / "займы_филиала.csv"
    путь.parent.mkdir(parents=True)
    строки = [
        ["Номер договора", "ФИО заёмщика", "ПИНФЛ", "Паспорт", "Телефон", "E-mail",
         "Адрес проживания", "Номер карты", "Дата рождения", "Сумма займа", "Остаток долга", "Филиал"],
        ["Д-1001", "Каримов Шерзод Алишерович", "30101901234567", "AA1234567", "+998901234567",
         "sherzod.karimov@mail.uz", "г. Ташкент, Юнусабадский район, ул. Амира Темура, д. 5, кв. 12",
         "8600123456789012", "12.03.1987", "5000000", "3200000", "Юнусабад"],
        ["Д-1002", "Юсупова Дилноза Бахтиёровна", "41203851234561", "AB7654321", "+998935556677",
         "dilnoza.yusupova@gmail.com", "Самаркандская обл., г. Самарканд, ул. Регистан, д. 17",
         "9860987654321098", "05.11.1992", "12000000", "11500000", "Самарканд"],
        ["Д-1003", "Рахимов Отабек", "30707881239874", "AC1112233", "+998977778899",
         "otabek.r@inbox.uz", "Ферганская обл., Маргилан ш., Тинчлик кўчаси, 44",
         "4278123412341234", "30.07.1988", "8000000", "0", "Фергана"],
    ]
    with open(путь, "w", encoding="utf-8-sig", newline="") as ф:
        csv.writer(ф).writerows(строки)
    сырые = [в for строка in строки[1:] for в in строка[1:9]]
    сырые += ["Каримов", "Шерзод", "Дилноза", "Отабек", "Амира Темура", "Регистан", "Тинчлик",
              "901234567", "935556677", "1234567890", "12.03.1987", "1987-03-12"]
    return путь, сырые


def _принять_и_искать(данные, учебный_файл):
    """Приём настоящим путём (осмотр папки → автопривязка → синхронизация в журнал
    на диске) + сшивка и индекс сущностей на диск — затем поиск строк по ВСЕМУ
    каталогу данных. Возвращает (найденные исходные значения, журнал)."""
    from iki.integrations import directory
    from iki.integrations.runtime import IntegrationHub
    from iki.integrations.store import IntegrationStore, сбросить_кэш
    from iki.integrations.transports import build_transport
    from iki.local_discovery import propose_bindings
    from iki.сущности.индекс import построить_из_журнала
    from iki.сущности.сшивка import сохранить, сшить_журнал
    сбросить_кэш()
    путь, сырые = учебный_файл
    п = propose_bindings(str(путь.parent), "default", "проверка обезличивания", max_files=5)
    б = (п.get("proposals") or [])[0]["binding"]
    б = dataclasses.replace(б, consent=dataclasses.replace(б.consent, granted=True), enabled=True,
                            endpoint=str(путь), name=путь.name, platform_key="custom_file")
    хр = IntegrationStore()
    хр.put_binding(б)
    отчёт = IntegrationHub(store=хр).sync(
        б, build_transport(directory.get_platform("custom_file").transport, secret="", endpoint=str(путь)))
    assert отчёт.accepted == 3, отчёт.note
    сохранить(сшить_журнал(хр), данные / "сущности" / "сущности.ndjson")
    построить_из_журнала(str(данные / "сущности" / "индекс.sqlite"), хр)
    найдено = []
    for корень, _п, файлы in os.walk(данные):
        for имя in файлы:
            содержимое = (open(os.path.join(корень, имя), "rb").read()).decode("utf-8", "replace")
            найдено += [(имя, v) for v in сырые if v in содержимое]
    return найдено, list(хр.stream_ingest())


def test_учебный_файл_на_диске_ни_одного_исходного_значения(вкл, учебный_файл):
    найдено, журнал = _принять_и_искать(вкл, учебный_файл)
    assert not найдено, f"исходные значения на диске: {найдено[:8]}"
    # Проверка не холостая: личные колонки действительно приняты — отпечатками.
    for з in журнал:
        for поле in ("name", "national_id", "passport", "phone", "email", "address", "dob"):
            assert str(з["props"].get(поле, "")).startswith("отп:"), (поле, з["props"].get(поле))
    assert {з["props"].get("город") for з in журнал} >= {"г. Ташкент, Юнусабадский район"}
    assert {з["props"].get("год_рожд") for з in журнал} == {1987, 1992, 1988}


def test_без_флага_тот_же_поиск_находит_исходные(tmp_path, monkeypatch, учебный_файл):
    """Контроль силы проверки выше: без обезличивания она обязана найти ПДн."""
    данные = tmp_path / "data"
    monkeypatch.setenv("IKI_DATA_DIR", str(данные))
    monkeypatch.setenv("IKI_PII_AT_INGEST", "0")
    найдено, _ = _принять_и_искать(данные, учебный_файл)
    assert len({v for _, v in найдено}) >= 10
