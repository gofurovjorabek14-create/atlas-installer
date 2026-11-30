# -*- coding: utf-8 -*-
"""Здоровье источников: тихий отказ становится громким.

ЗАЧЕМ (09.10.2026, ТЗ «автоматический приём данных», этап 1). Если источник
перестал отвечать, демон не поднят или тип источника пропал из каталога, экран
«Ваши системы» показывал последний зелёный значок, и устаревшие данные считались
свежими. Здесь проверяется, что каждый такой случай КРАСНЫЙ — в ответе
``/api/sources/health``, на экране и строкой журнала сервера, — а исправный
источник зелёный. Порог — двойной интервал синхронизации категории
(``custom_file`` — «storage», 6 ч, порог 12 ч).
"""
from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from iki.integrations import health
from iki.integrations.schema import ConsentScope, FieldMapping, IntegrationBinding
from iki.integrations.store import IntegrationStore, сбросить_кэш

ЧАС = 3600.0


def _подключить(хр, bid, *, платформа="custom_file", вкл=True, endpoint="C:/выгрузки/филиал.csv"):
    б = IntegrationBinding(
        binding_id=bid, client_id="t", platform_key=платформа, credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="тест"), endpoint=endpoint,
        name=f"Филиал {bid}", enabled=вкл,
        field_map=[FieldMapping(source_field="Остаток", target_prop="outstanding_balance")])
    хр.put_binding(б)


@pytest.fixture
def хр(tmp_path):
    сбросить_кэш()
    return IntegrationStore(root=tmp_path / "журналы")


def _по_id(итог):
    return {и["binding_id"]: и for и in итог["источники"]}


def test_статусы_по_журналу_заходов(хр):
    сейчас = time.time()
    for bid in ("свежий", "устарел", "ошибка", "ни_разу", "ждёт", "выключен"):
        _подключить(хр, bid, вкл=(bid != "выключен"))
    _подключить(хр, "пропал", платформа="нет_такой_платформы")
    _подключить(хр, "встроенный", endpoint="reference://банк")
    хр.append_sync_log("свежий", ok=True, accepted=120, at=сейчас - 1 * ЧАС)
    хр.append_sync_log("устарел", ok=True, accepted=50, at=сейчас - 13 * ЧАС)
    хр.append_sync_log("ошибка", ok=True, accepted=80, at=сейчас - 2 * ЧАС)
    хр.append_sync_log("ошибка", ok=False, error="нет доступа к \\\\srv\\выгрузки", at=сейчас - 1 * ЧАС)
    # «ни разу»: подключён 20 ч назад — время подключения в записи сдвигаем вручную
    записи = (хр.root / "bindings.ndjson").read_text(encoding="utf-8").splitlines()
    правка = []
    for с in записи:
        р = json.loads(с)
        if р["binding_id"] == "ни_разу":
            р["подключено_at"] = сейчас - 20 * ЧАС
        правка.append(json.dumps(р, ensure_ascii=False))
    (хр.root / "bindings.ndjson").write_text("\n".join(правка) + "\n", encoding="utf-8")
    сбросить_кэш()                     # журнал правлен извне — хранилище дочитывает только дописанное

    и = _по_id(health.здоровье(хр, сейчас=сейчас, демон_включён=False))
    assert (и["свежий"]["статус"], и["свежий"]["цвет"]) == ("ок", "зелёный")
    assert и["свежий"]["строк_в_последний_раз"] == 120 and и["свежий"]["порог_ч"] == 12
    assert (и["устарел"]["статус"], и["устарел"]["цвет"]) == ("устарел", "красный")
    assert "двойного интервала (12 ч)" in и["устарел"]["сказано"]
    assert "фоновая синхронизация выключена" in и["устарел"]["сказано"]
    assert (и["ошибка"]["статус"], и["ошибка"]["цвет"]) == ("ошибка", "красный")
    assert "нет доступа" in и["ошибка"]["сказано"] and "последний удачный приём 2 ч назад" in и["ошибка"]["сказано"]
    assert и["ошибка"]["последняя_ошибка"]["текст"].startswith("нет доступа")
    assert (и["ни_разу"]["статус"], и["ни_разу"]["цвет"]) == ("ни_разу", "красный")
    assert (и["ждёт"]["статус"], и["ждёт"]["цвет"]) == ("ждёт", "серый")
    assert (и["выключен"]["статус"], и["выключен"]["цвет"]) == ("выключен", "серый")
    assert (и["пропал"]["статус"], и["пропал"]["цвет"]) == ("нет_в_каталоге", "красный")
    assert и["встроенный"]["статус"] == "ок"


def test_починился_значит_снова_зелёный(хр):
    сейчас = time.time()
    _подключить(хр, "а")
    хр.append_sync_log("а", ok=False, error="таймаут", at=сейчас - 2 * ЧАС)
    assert _по_id(health.здоровье(хр, сейчас=сейчас))["а"]["цвет"] == "красный"
    хр.append_sync_log("а", ok=True, accepted=0, at=сейчас - 1 * ЧАС)   # «файл не менялся» — тоже успех
    assert _по_id(health.здоровье(хр, сейчас=сейчас))["а"]["статус"] == "ок"


def test_время_подключения_не_сдвигается_при_перезаписи(хр):
    _подключить(хр, "а")
    первое = хр.bindings()[0]["подключено_at"]
    time.sleep(0.02)
    _подключить(хр, "а")
    assert хр.bindings()[0]["подключено_at"] == первое


def test_сторож_пишет_переход_один_раз(хр):
    сейчас = time.time()
    _подключить(хр, "а")
    с = health.Сторож()
    хр.append_sync_log("а", ok=False, error="сервер не отвечает", at=сейчас)
    первые = с.новые_строки(health.здоровье(хр, сейчас=сейчас))
    assert len(первые) == 1 and "«Филиал а»" in первые[0] and "сервер не отвечает" in первые[0]
    assert с.новые_строки(health.здоровье(хр, сейчас=сейчас + 60)) == [], "повтор на каждом проходе — шум"
    хр.append_sync_log("а", ok=True, accepted=3, at=сейчас + 120)
    вернулся = с.новые_строки(health.здоровье(хр, сейчас=сейчас + 130))
    assert len(вернулся) == 1 and "снова в порядке" in вернулся[0]


def test_демон_зовёт_сводку_после_каждого_прохода(хр):
    from iki.integrations_daemon import IntegrationsDaemon
    позвали = threading.Event()
    д = IntegrationsDaemon(store=хр, после_прохода=позвали.set)
    д.start(wake_interval=0.05)
    try:
        assert позвали.wait(5.0)
    finally:
        д.stop()


@pytest.fixture
def сервер(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    сбросить_кэш()
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_маршрут_отдаёт_красный_источник_с_причиной(сервер):
    хр = IntegrationStore()
    _подключить(хр, "искусственная_ошибка")
    хр.append_sync_log("искусственная_ошибка", ok=False,
                       error="искусственная ошибка: файл выгрузки не найден", at=time.time())
    с = http.client.HTTPConnection("127.0.0.1", сервер, timeout=30)
    с.request("GET", "/api/sources/health")
    о = с.getresponse()
    тело = json.loads(о.read())
    assert о.status == 200 and тело["красных"] == 1
    и = тело["источники"][0]
    assert и["цвет"] == "красный" and "искусственная ошибка" in и["сказано"]


def test_экран_показывает_свежесть_и_плашку():
    from pathlib import Path
    т = (Path(__file__).resolve().parents[1] / "iki" / "api" / "web" / "app_atlas.html").read_text(encoding="utf-8")
    assert "/api/sources/health" in т
    assert "function полосаИсточников" in т and 'data-nav="integrations"' in т
    assert "<th" in т and ">Свежесть</th>" in т
