# -*- coding: utf-8 -*-
"""Анализ процессов по журналам систем (этап 6 ТЗ приёма, 09.10.2026).

Держат: на учебных данных с подложенными узким местом, петлёй и пропуском шага
находятся все три и ничего лишнего; на чистых данных ложных находок нет;
нетипичный путь (шаги в обратном порядке) находится; журнал событий
узнаётся в принятых данных по форме и подтверждается человеком; файлы
наблюдаемой папки разбираются одним журналом; итог ложится в онтологию
объектами и связями, выпавшее стирается; отклонения становятся выведенными
действиями; автопривязка под флагом сохраняет время смены этапа, а без флага
разметка прежняя, кроме двух исправленных дефектов.
"""
from __future__ import annotations

import csv
import http.client
import json
import random
import threading
from pathlib import Path

import pytest

from iki.integrations.autobind import infer_binding, infer_field
from iki.integrations.runtime import IntegrationHub
from iki.integrations.store import IntegrationStore, сбросить_кэш
from iki.integrations.transports import file_transport
from iki.процессы import журнал as Ж, разбор as Р, служба
from tests._журнал_процесса import ПЕТЛЯ, ПРОПУСК, УЗКОЕ, журнал


@pytest.fixture
def вкл(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IKI_PROCESS_MINING", "1")
    monkeypatch.delenv("IKI_PII_AT_INGEST", raising=False)
    сбросить_кэш()
    return tmp_path


def _события(строки):
    return [(с["Номер заявки"], с["Этап"], Ж.время(с["Дата изменения статуса"]), с["Филиал"]) for с in строки]


def test_статистика():
    assert Р.медиана([3, 1, 2]) == 2 and Р.перцентиль([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == pytest.approx(9.1)
    assert Р.хвост_бинома(3, 10, 0.1) == pytest.approx(0.0701908, abs=1e-6)
    assert Р.манн_уитни_больше([10, 11, 12, 13, 14, 15], [1, 2, 3, 4, 5, 6]) < 0.01
    assert Р.манн_уитни_больше([1, 2, 3, 4, 5, 6], [10, 11, 12, 13, 14, 15]) > 0.99
    # «дольше в полтора раза»: вдвое дольше — значимо, на четверть — нет
    сеть = [float(i) for i in range(1, 201)]
    assert Р._дольше_в_раз([2.0 * v for v in сеть], сеть, 1.5) < 0.001
    assert Р._дольше_в_раз([1.25 * v for v in сеть], сеть, 1.5) > 0.5


def test_учебные_данные_все_три_и_ничего_лишнего():
    итог = Р.разобрать(_события(журнал(семя=1)))
    найдено = {(о["вид"], о.get("шаг"), о.get("филиал")) for о in итог["отклонения"]}
    assert найдено == {("узкое_место", *УЗКОЕ), ("петля", "Проверка", ПЕТЛЯ), ("пропуск", *ПРОПУСК)}
    узкое = next(о for о in итог["отклонения"] if о["вид"] == "узкое_место")
    assert узкое["раз"] > 3 and узкое["p_с_поправкой"] < 0.01
    assert "узкое место" in узкое["текст"] and "Филиал 7" in узкое["текст"]
    assert итог["порядок"][0] == "Подача документов" and итог["порядок"][-1] == "Выдача"
    assert "Доп. документы" not in итог["обязательные"], "у трети заявок — необязательный шаг"
    assert итог["обязательные"] == ["Подача документов", "Проверка", "Проверка СБ", "Одобрение", "Выдача"]


def test_чистые_данные_без_ложных_находок():
    ложных = sum(len(Р.разобрать(_события(журнал(семя=с, с_бедами=False)))["отклонения"])
                 for с in range(2000, 2010))
    assert ложных == 0


def test_нетипичный_путь_находится():
    r = random.Random(5)
    строки = журнал(семя=3, с_бедами=False)
    по_случаю = {}
    for с in строки:
        по_случаю.setdefault(с["Номер заявки"], []).append(с)
    for сп in по_случаю.values():
        if сп[0]["Филиал"] == "Филиал 9" and r.random() < 0.3:
            сб = next(с for с in сп if с["Этап"] == "Проверка СБ")
            од = next(с for с in сп if с["Этап"] == "Одобрение")
            сб["Этап"], од["Этап"] = "Одобрение", "Проверка СБ"      # одобрили раньше проверки СБ
    итог = Р.разобрать(_события(строки))
    виды = {(о["вид"], о.get("филиал")) for о in итог["отклонения"]}
    assert ("нетипичный_путь", "Филиал 9") in виды
    пример = next(о for о in итог["отклонения"] if о["вид"] == "нетипичный_путь")["пример"]
    assert пример.index("Одобрение") < пример.index("Проверка СБ")


def _принять_csv(store, путь: Path, строки, имя="журнал заявок"):
    with путь.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(строки[0]), delimiter=";")
        w.writeheader()
        w.writerows(строки)
    р = infer_binding(строки[:50], client_id="default", platform_key="custom_file", purpose="t", отрасль="")
    б = р["binding"]
    б.endpoint, б.name = str(путь), имя
    б.consent = б.consent.__class__(client_id="default", purpose="t", granted=True)
    store.put_binding(б)
    отчёт = IntegrationHub(store=store).sync(б, file_transport())
    store.append_sync_log(б.binding_id, ok=True, accepted=отчёт.accepted)
    return б, отчёт


def test_журнал_находится_подтверждается_и_ложится_в_онтологию(вкл):
    from iki.онтология.платформа import Онтология
    store = IntegrationStore()
    б, отчёт = _принять_csv(store, вкл / "заявки.csv", журнал(семя=1))
    assert отчёт.accepted > 5000
    предложения = Ж.найти(store)
    assert len(предложения) == 1
    п = предложения[0]
    assert (п["случай"], п["действие"], п["время"], п["филиал"]) == ("pk", "stage", "event_time", "region")
    Ж.подтвердить(store, п["источник"], случай=п["случай"], действие=п["действие"],
                  время_=п["время"], филиал=п["филиал"])
    assert Ж.найти(store) == [], "подтверждённый журнал не предлагается снова"
    о = Онтология(вкл / "онто")
    try:
        сводки = служба.обновить(store, платформа=о)
        assert сводки[0]["отклонений"] == 3
        типы = о.состояние()["по_типам"]
        assert типы.get("ОтклонениеПроцесса") == 3 and типы.get("ШагПроцесса") == 6
        assert типы.get("ПроцессОрганизации") == 1
        # повторный разбор без узкого места — выпавшее отклонение стирается
        итог = служба.результат(п["источник"])
        итог["отклонения"] = [x for x in итог["отклонения"] if x["вид"] != "узкое_место"]
        from iki.процессы import онтология
        онтология.записать(о, п["источник"], итог["имя"], итог)
        assert о.состояние()["по_типам"].get("ОтклонениеПроцесса") == 2
    finally:
        о.закрыть()
    # выведенные действия — с именами из данных
    действия = служба.действия(store)
    assert len(действия) == 3
    узкое = next(д for д in действия if "«Одобрение»" in д.text)
    assert узкое.move_from == ["Филиал 7"] and узкое.move_to and "Филиал 7" not in узкое.move_to
    from iki.internal_contour import _действия_процессов
    assert len(_действия_процессов()) == 3


def test_журнал_папки_собирается_из_всех_её_файлов(вкл, monkeypatch):
    monkeypatch.setenv("IKI_FOLDER_WATCH", "1")
    from iki.integrations import папки
    строки = журнал(семя=1)
    папка = вкл / "журналы"
    папка.mkdir()
    по_неделям = {}
    for с in строки:
        неделя = Ж.время(с["Дата изменения статуса"]).isocalendar()[1] % 3
        по_неделям.setdefault(неделя, []).append(с)
    for н, сп in по_неделям.items():
        with (папка / f"выгрузка_{н}.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(сп[0]), delimiter=";")
            w.writeheader()
            w.writerows(сп)
    store = IntegrationStore()
    папки.создать(store, str(папка))
    наблюдатель = папки.Наблюдатель(store, пауза=0, онтология=lambda s: {})
    наблюдатель.пройти()
    итоги = наблюдатель.пройти()
    assert sum(1 for и in итоги if и["статус"] == "принят") == 3
    п = next(x for x in Ж.найти(store) if x["источник"].startswith("папка:"))
    Ж.подтвердить(store, п["источник"], случай=п["случай"], действие=п["действие"], время_=п["время"],
                  филиал=п["филиал"])
    итог = служба.обновить(store, в_онтологию=False)[0]
    assert итог["случаев"] == len({с["Номер заявки"] for с in строки}), "случай не рвётся по файлам"
    assert итог["отклонений"] == 3


def test_автопривязка_время_события_под_флагом(monkeypatch):
    monkeypatch.delenv("IKI_PROCESS_MINING", raising=False)
    даты = ["01.09.2026 10:00"] * 20
    assert infer_field("Дата изменения статуса", даты)["target_prop"] == "period"
    assert infer_field("Заказ", [f"ЗК-{i:06d}" for i in range(20)])["target_prop"] is None
    # исправленные дефекты: дата не становится статусом, номер заказа — количеством
    assert infer_field("Дата изменения статуса", даты)["target_prop"] != "loan_status"
    assert infer_field("Количество", [1, 2, 3, 4, 5])["target_prop"] == "units"
    monkeypatch.setenv("IKI_PROCESS_MINING", "1")
    assert infer_field("Дата изменения статуса", даты)["target_prop"] == "event_time"
    assert infer_field("Время смены этапа", ["2026-09-01 10:00"] * 20)["target_prop"] == "event_time"
    assert infer_field("Заказ", [f"ЗК-{i:06d}" for i in range(20)])["target_prop"] == "pk"


def test_маршруты_и_флаг(вкл, monkeypatch):
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    store = IntegrationStore()
    _принять_csv(store, вкл / "заявки.csv", журнал(семя=2))
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def запрос(метод, путь, тело=None):
        с = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=120)
        с.request(метод, путь, body=json.dumps(тело) if тело is not None else None,
                  headers={"Content-Type": "application/json"})
        о = с.getresponse()
        return о.status, json.loads(о.read())
    try:
        код, н = запрос("POST", "/api/processes/find", {})
        assert код == 200 and len(н["предложения"]) == 1
        п = н["предложения"][0]
        код, р = запрос("POST", "/api/processes/confirm", {"источник": п["источник"], "случай": п["случай"],
                                                            "действие": п["действие"], "время": п["время"],
                                                            "филиал": п["филиал"]})
        assert код == 200 and р["разобрано"][0]["отклонений"] == 3
        код, экран = запрос("GET", "/api/processes")
        assert код == 200 and len(экран["процессы"][0]["отклонения"]) == 3
        monkeypatch.delenv("IKI_PROCESS_MINING")
        код, _ = запрос("GET", "/api/processes")
        assert код == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
