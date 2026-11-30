# -*- coding: utf-8 -*-
"""Опознанная отрасль внутри продукта: экран, профиль, потребители.

ЗАЧЕМ (06.10.2026). ``iki/опознание_отрасли.py`` говорит, какую отрасль
Атлас видит в данных клиента. Здесь сторожится, как это доходит до
продукта, не нарушая правила ``test_otrasl_ne_vydumyvaetsya``: угаданная
отрасль хуже неуказанной.

* профилем опознание становится только словом владельца («Да, это мы»),
  и запись помечается «подтверждено владельцем»;
* «Нет» ничего в профиль не пишет, а отрасль, записанную самим Атласом,
  снимает;
* там, где отрасль — ФИЛЬТР (плагин самосбора, темы внешнего контура,
  роли колонок), уверенное опознание лучше пустоты, слово владельца — старше;
* вывод тем внешнего контура больше не склеивает всю выгрузку в одну
  строку: память ограничена при любом объёме.

Результат опознания везде подменён заглушкой: тесты не зависят от его
внутренностей.
"""

from __future__ import annotations

import json
import re
import tracemalloc
from pathlib import Path

import pytest

from iki import client_profile as CP


def _код_и_надгруппа(надгруппа: str = ""):
    from iki.industry_classification import industries
    for i in industries():
        if not надгруппа or i["supergroup"] == надгруппа:
            return i["code"], i["supergroup"], i["name"]
    raise AssertionError("каталог отраслей пуст")


def _опознание(код="", надгруппа="", название="", уверенно=True,
               новая=False):
    return {"есть": True,
            "отрасль": {"код_isic": код, "название": название,
                        "надгруппа": надгруппа},
            "уверенность": 0.82 if уверенно else 0.31, "уверенно": уверенно,
            "альтернативы": [], "почему": ["колонка «Ученик»"],
            "новая_отрасль": новая, "иерархия": [], "масштаб": {},
            "показатели": [], "секунд": 0.1}


@pytest.fixture()
def среда(monkeypatch, tmp_path):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path))
    рез = {"значение": {}}
    monkeypatch.setattr(CP, "опознание_последнее",
                        lambda: dict(рез["значение"]))
    return рез


# ── подтверждение и отказ ─────────────────────────────────────────────────

def test_подтверждение_пишет_профиль_с_источником(среда, tmp_path):
    код, надгр, имя = _код_и_надгруппа("education")
    среда["значение"] = _опознание(код, надгр, имя)
    итог = CP.подтвердить_опознание({"код_isic": код})
    assert итог["ок"], итог
    п = CP.ClientProfileStore(tmp_path / "client_profile").get()
    assert п.industry_code == код
    assert п.business_category == надгр
    assert п.industry_source == CP.ИСТОЧНИК_ПОДТВЕРЖДЕНО == "подтверждено владельцем"
    from iki.отрасль_клиента import отрасль
    assert отрасль() == надгр


def test_подтверждение_надгруппой_и_своим_текстом(среда, tmp_path):
    среда["значение"] = _опознание("", "education", "Школа дронов", новая=True)
    итог = CP.подтвердить_опознание({"свой_текст": "Школа дронов"})
    assert итог["ок"] and not итог["нужна_надгруппа"], итог
    п = CP.ClientProfileStore(tmp_path / "client_profile").get()
    assert п.business_category == "education"
    assert п.industry_label == "Школа дронов"
    assert п.industry_source == CP.ИСТОЧНИК_ПОДТВЕРЖДЕНО


def test_неизвестный_код_отклоняется(среда):
    итог = CP.подтвердить_опознание({"код_isic": "НЕТ-ТАКОГО"})
    assert not итог["ок"] and итог["код"] == 400
    assert not CP.ClientProfileStore().get().industry_code


def test_отказ_профиль_не_пишет_и_прячет_опознание(среда, tmp_path):
    код, надгр, имя = _код_и_надгруппа("education")
    среда["значение"] = _опознание(код, надгр, имя)
    assert CP.опознание_в_силе()["есть"]
    итог = CP.отклонить_опознание()
    assert итог["ок"] and not итог["снято_из_профиля"]
    п = CP.ClientProfileStore(tmp_path / "client_profile").get()
    assert (п.business_category, п.industry_code, п.industry_source) == ("", "", "")
    assert CP.опознание_в_силе() == {}
    # Другой ответ после новой выгрузки — новый вопрос, его показать честно.
    код2, надгр2, имя2 = _код_и_надгруппа("banking_and_finance")
    среда["значение"] = _опознание(код2, надгр2, имя2)
    assert CP.опознание_в_силе()["есть"]


def test_отказ_снимает_записанное_атласом_но_не_слово_владельца(среда, tmp_path):
    код, надгр, имя = _код_и_надгруппа("education")
    среда["значение"] = _опознание(код, надгр, имя)
    store = CP.ClientProfileStore(tmp_path / "client_profile")
    store.update(industry_code=код)                   # так пишет «применить»
    assert store.get().industry_source == ""          # не владелец
    assert CP.отклонить_опознание(store)["снято_из_профиля"]
    assert store.get().industry_code == ""

    store.update(industry_code=код, business_category=надгр,
                 industry_source=CP.ИСТОЧНИК_ВЫБРАНО)
    assert not CP.отклонить_опознание(store)["снято_из_профиля"]
    assert store.get().industry_code == код


def test_смена_отрасли_снимает_старую_пометку(среда, tmp_path):
    store = CP.ClientProfileStore(tmp_path / "client_profile")
    store.update(business_category="education",
                 industry_source=CP.ИСТОЧНИК_ПОДТВЕРЖДЕНО)
    store.update(enabled_products=["x"])               # отрасль та же
    assert store.get().industry_source == CP.ИСТОЧНИК_ПОДТВЕРЖДЕНО
    store.update(business_category="healthcare")       # кто — не сказано
    assert store.get().industry_source == ""


def test_неподтверждённое_опознание_профилем_не_становится(среда):
    """Правило test_otrasl_ne_vydumyvaetsya: отрасль клиента — только его
    слово. Уверенное опознание без подтверждения в ``отрасль()`` не идёт."""
    код, надгр, имя = _код_и_надгруппа("education")
    среда["значение"] = _опознание(код, надгр, имя)
    from iki import отрасль_клиента as ОК
    assert ОК.отрасль() == ""
    assert ОК.опознанная() == надгр
    assert ОК.отрасль_или_опознанная() == (надгр, "опознано Атласом")
    среда["значение"] = _опознание(код, надгр, имя, уверенно=False)
    assert ОК.опознанная() == ""


# ── HTTP ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def сервер(среда, monkeypatch):
    import threading
    import iki.api.server as S
    S.Handler.store = S.ReportStore()
    S.Handler.accounts = S.AccountManager()
    S.Handler.verifier = S.VerificationService()
    S.Handler.access = None
    monkeypatch.setattr(S.Handler, "open_user",
                        type("U", (), {"display_name": "тест"})(), raising=False)
    monkeypatch.setattr(S.Handler, "audit", None, raising=False)
    monkeypatch.setattr(S.Handler, "events_daemon", None, raising=False)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _вызов(port, method, path, тело=None):
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    c.request(method, path,
              body=(json.dumps(тело or {}, ensure_ascii=False).encode("utf-8")
                    if method == "POST" else None),
              headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"{}")


def test_api_подтверждение_и_отказ(сервер, среда):
    код, надгр, имя = _код_и_надгруппа("education")
    среда["значение"] = _опознание(код, надгр, имя)

    s, r = _вызов(сервер, "GET", "/api/client-profile")
    assert s == 200 and r["опознание"]["отрасль"]["код_isic"] == код

    s, r = _вызов(сервер, "POST", "/api/client-profile/recognize/reject")
    assert s == 200 and r["ок"]
    s, r = _вызов(сервер, "GET", "/api/client-profile")
    assert r["business_category"] == "" and r["industry_code"] == ""
    assert r["опознание"] == {}

    s, r = _вызов(сервер, "POST", "/api/client-profile/recognize/confirm",
                  {"код_isic": код})
    assert s == 200 and r["ок"], r
    s, r = _вызов(сервер, "GET", "/api/client-profile")
    assert r["industry_code"] == код and r["business_category"] == надгр
    assert r["industry_source"] == "подтверждено владельцем"

    s, r = _вызов(сервер, "POST", "/api/client-profile/recognize/confirm", {})
    assert s == 400


def test_выбор_вручную_помечается_владельцем(сервер):
    s, r = _вызов(сервер, "POST", "/api/client-profile",
                  {"business_category": "education"})
    assert s == 200 and r["industry_source"] == "выбрано владельцем"


# ── экран ─────────────────────────────────────────────────────────────────

_ЭКРАН = (Path(__file__).resolve().parents[1] / "iki" / "api" / "web"
          / "app_atlas.html")


def _функция(текст: str, имя: str) -> str:
    н = текст.index("function " + имя + "(")
    к = текст.find("\nfunction ", н + 10)
    return текст[н:к]


def test_первый_экран_показывает_опознание():
    т = _ЭКРАН.read_text(encoding="utf-8")
    экран = _функция(т, "экранВыбораОтрасли")
    блок = _функция(т, "_блокОпознания")
    assert "_опознание()" in экран and "_блокОпознания(" in экран
    assert "альтернативы" in экран            # «Нет» — альтернативы первыми
    for слова in ("Атлас понял по вашим данным", "Да, это мы",
                  "Нет, выберу сам", "уверенность"):
        assert слова in блок, слова
    assert "такой отрасли нет в каталоге" in блок.lower()
    assert "_иерархияОп(" in блок and "_показателиОп(" in блок
    assert ".slice(0,3)" in блок               # три строки «почему»
    # Профиль: пометка происхождения и «пересчитать».
    проф = _функция(т, "строкаПроисхожденияОтрасли")
    assert "опознана Атласом" in проф and "подтверждена вами" in проф
    assert "пересчитать" in проф and "data-op-reject" in проф
    assert "строкаПроисхожденияОтрасли(cp)" in _функция(
        т, "renderClientProfilePanel")
    # Кнопки ходят в ручки решения владельца.
    assert "/api/client-profile/recognize/confirm" in т
    assert "/api/client-profile/recognize/reject" in т


def test_текст_опознания_экранируется():
    """Названия колонок и отраслей пишет клиент: всё из ответа сервера идёт
    через esc(). Голая подстановка поля в HTML — дыра."""
    т = _ЭКРАН.read_text(encoding="utf-8")
    голое = re.compile(r"\+\s*(?:о|оп|a|у|x|cp)\.[\wа-яё]+\s*\+")
    for имя in ("_блокОпознания", "_иерархияОп", "_показателиОп",
                "_масштабОп", "строкаПроисхожденияОтрасли",
                "экранВыбораОтрасли"):
        тело = _функция(т, имя)
        assert "esc(" in тело, имя
        assert not голое.search(тело), (имя, голое.search(тело).group(0))


# ── потребители ───────────────────────────────────────────────────────────

def test_самосбор_берёт_подтверждённую_отрасль(monkeypatch):
    from atlas_core import самосбор as СС
    from iki import отрасль_клиента as ОК
    monkeypatch.setattr(ОК, "отрасль", lambda: "education")
    monkeypatch.setattr(ОК, "опознанная", lambda: "banking_and_finance")
    assert СС._ключ_плагина({"отрасль": "трейдер"}) == ("образование", "профиль")
    # Профиль пуст — уверенное опознание.
    monkeypatch.setattr(ОК, "отрасль", lambda: "")
    assert СС._ключ_плагина({"отрасль": "трейдер"}) == ("мфо",
                                                        "опознано Атласом")
    # Ничего нет — прежнее поведение, по колонкам папки.
    monkeypatch.setattr(ОК, "опознанная", lambda: "")
    assert СС._ключ_плагина({"отрасль": "трейдер"}) == ("трейдер", "колонки")
    # Слово владельца без своего плагина опознанием не перебивается.
    monkeypatch.setattr(ОК, "отрасль", lambda: "healthcare")
    monkeypatch.setattr(ОК, "опознанная", lambda: "banking_and_finance")
    assert СС._ключ_плагина({"отрасль": "трейдер"}) == ("трейдер", "колонки")


def test_autobind_берёт_опознанную_при_пустом_профиле(monkeypatch):
    from iki import отрасль_клиента as ОК
    from iki.integrations import autobind as AB
    monkeypatch.setattr(ОК, "отрасль", lambda: "")
    monkeypatch.setattr(ОК, "опознанная", lambda: "education")
    assert AB.отрасль_клиента() == "education"
    monkeypatch.setattr(ОК, "отрасль", lambda: "banking_and_finance")
    assert AB.отрасль_клиента() == "banking_and_finance"


def test_autoscan_тема_по_опознанной_отрасли(monkeypatch):
    from iki import autoscan as A
    from iki import отрасль_клиента as ОК
    import iki.atlas.scenario as SC
    monkeypatch.setattr(SC, "client_supergroup", lambda: None)
    monkeypatch.setattr(ОК, "опознанная", lambda: "education")
    assert A._client_supergroup() == "education"
    темы = A._resolve_priorities([{"сумма": "1"}], "education")
    assert темы[0] == "образование"
    # Маркеры отрасли сами по себе поднимают её тему в счёте.
    строки = [{"описание": "микрозайм выдан, коллектор"}] * 5
    assert A._resolve_priorities(строки, "banking_and_finance")[0] == \
        "финансы/инвестиции"


def test_autoscan_память_не_растёт_с_выгрузкой():
    from iki import autoscan as A

    def поток(n):
        for i in range(n):
            yield {"ученик": f"Студент номер {i} курс английского языка",
                   "оплата": "сумма за обучение в учебном центре " * 3,
                   "филиал": f"филиал {i % 40}"}

    tracemalloc.start()
    try:
        темы = A._resolve_priorities(поток(200_000))
        _, пик = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert "образование" in темы, темы
    # Склейка 200 тыс. строк дала бы сотни мегабайт; выборка — единицы.
    assert пик < 12 * 1024 * 1024, пик


# ── настоящий модуль опознания (если уже в дереве) ────────────────────────

def test_с_настоящим_хранилищем_опознания(monkeypatch, tmp_path):
    О = pytest.importorskip("iki.опознание_отрасли")
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path))
    assert CP.опознание_в_силе() == {}             # ничего не сохранено
    код, надгр, имя = _код_и_надгруппа("education")
    О.сохранить(_опознание(код, надгр, имя))
    assert CP.опознание_в_силе()["отрасль"]["код_isic"] == код
    CP.отклонить_опознание()
    assert CP.опознание_в_силе() == {}
    assert CP.подтвердить_опознание({"код_isic": код})["ок"]
    п = CP.ClientProfileStore().get()
    assert п.industry_source == "подтверждено владельцем"
