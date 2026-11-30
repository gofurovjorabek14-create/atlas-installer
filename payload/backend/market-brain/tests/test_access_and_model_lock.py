# -*- coding: utf-8 -*-
"""Два способа потерять клиента на первой же встрече.

ПЕРВЫЙ — открытый порт. Лаунчер ставил ``ATLAS_OPEN=1`` («вход не
спрашивается»), а ``start_pc.py`` передавал ``host="0.0.0.0"``. Вместе это
означало кабинет со всей отчётностью, журналом аудита и секретами подключений
к CRM клиента, открытый БЕЗ ОПОЗНАНИЯ любому, кто есть в той же сети, —
включая личные телефоны сотрудников в офисной Wi-Fi. Комплаенс банка
заканчивает разговор на этом месте, и правильно заканчивает.

ВТОРОЙ — смерть процесса посреди ответа. llama.cpp держит состояние разговора
в одном контексте и не рассчитан на параллельные вызовы; сервер при этом
``ThreadingHTTPServer``, поток на каждый запрос, а модель зовут из четырёх
независимых мест. Два одновременных обращения роняли не запрос, а весь
``pythonw.exe``: нарушение доступа в ``ggml-cpu.dll``. В журнале Windows на
машине владельца это событие есть трижды.

Здесь проверяется, что оба закрыты — и что закрыты они НЕ ценой работы:
доступ офиса по коду по-прежнему поднимается в сеть, а модель по-прежнему
отвечает.
"""

from __future__ import annotations

import threading
import time

import pytest

from iki import config
from iki.api.access import resolve_access_mode
from iki.hypotheses import runtime

# --------------------------------------------------------------- доступ --

СЕТЬ = "0.0.0.0"
ПЕТЛЯ = "127.0.0.1"


def test_открытый_вход_не_открывает_порт_наружу():
    """Главная проверка: ATLAS_OPEN сам по себе больше не выставляет сеть."""
    открыт, секрет, хост = resolve_access_mode(
        СЕТЬ, None, None, open_flag=True, open_lan_flag=False)

    assert открыт is True                 # вход не спрашивается — как и было
    assert секрет == ""                   # секрет в открытом режиме не поднимаем
    assert хост == ПЕТЛЯ, "кабинет без входа обязан слушать только свою машину"


def test_сеть_без_входа_только_по_отдельному_решению():
    """ATLAS_OPEN_LAN — осознанное «да», и оно должно работать."""
    открыт, _, хост = resolve_access_mode(
        СЕТЬ, None, None, open_flag=True, open_lan_flag=True)

    assert открыт is True
    assert хост == СЕТЬ


def test_доступ_офиса_по_коду_не_сломан():
    """Главный риск правки — запереть кабинет там, где он должен работать.

    Вход по коду (ATLAS_OPEN снят, секрет есть) — это ровно тот способ, каким
    офис работает удалённо. Он обязан по-прежнему подниматься в сеть.
    """
    открыт, секрет, хост = resolve_access_mode(
        СЕТЬ, "СЕКРЕТ123", None, open_flag=False, open_lan_flag=False)

    assert открыт is False
    assert секрет == "СЕКРЕТ123"
    assert хост == СЕТЬ, "с кодом доступа сеть слушать можно и нужно"


def test_предохранитель_на_месте():
    """Сеть без входа и без кода — по-прежнему отказ старта, а не тишина."""
    with pytest.raises(SystemExit):
        resolve_access_mode(СЕТЬ, None, None, open_flag=False,
                            open_lan_flag=False)


def test_петлю_не_трогаем_ни_в_одном_режиме():
    for открыт_фл in (True, False):
        секрет = None if открыт_фл else "КОД"
        _, _, хост = resolve_access_mode(ПЕТЛЯ, секрет, None,
                                         open_flag=открыт_фл)
        assert хост == ПЕТЛЯ


def test_флаг_сети_читается_из_окружения(monkeypatch):
    monkeypatch.delenv("ATLAS_OPEN_LAN", raising=False)
    monkeypatch.delenv("IKI_OPEN_LAN", raising=False)
    assert config.open_lan_default() is False

    monkeypatch.setenv("ATLAS_OPEN_LAN", "1")
    assert config.open_lan_default() is True

    monkeypatch.delenv("ATLAS_OPEN_LAN")
    monkeypatch.setenv("IKI_OPEN_LAN", "yes")
    assert config.open_lan_default() is True, "синоним обязан работать"


# ---------------------------------------------------------------- модель --

class ЛожнаяМодель:
    """Считает, сколько вызовов идёт ОДНОВРЕМЕННО.

    Проверять надо именно это, а не поведение llama.cpp: его нам не починить,
    и падение он даёт не исключением, а смертью процесса. Наша часть работы —
    не пустить в него второй вызов.
    """

    def __init__(self, длительность: float = 0.05) -> None:
        self.длительность = длительность
        self.сейчас = 0
        self.пик = 0
        self.вызовов = 0
        self._счёт = threading.Lock()

    def create_chat_completion(self, **_kw):
        with self._счёт:
            self.сейчас += 1
            self.вызовов += 1
            self.пик = max(self.пик, self.сейчас)
        try:
            time.sleep(self.длительность)
            return {"choices": [{"message": {"content": "{}"}}]}
        finally:
            with self._счёт:
                self.сейчас -= 1


@pytest.fixture()
def модель(monkeypatch):
    """Поднять поддельную модель вместо настоящей.

    Настоящую здесь звать нельзя: два гигабайта веса и десятки секунд на
    загрузку в прогоне тестов — это не проверка, это простой.
    """
    м = ЛожнаяМодель()
    monkeypatch.setattr(runtime, "_load", lambda путь: м)
    monkeypatch.setattr(runtime, "enough_memory_for", lambda путь: (True, ""))
    runtime.reset()
    yield м
    runtime.reset()


def test_два_потока_не_попадают_в_модель_одновременно(модель):
    """Ровно то, от чего умирал процесс."""
    send = runtime.in_process_sender("фиктивный.gguf")
    assert send is not None

    def спросить():
        send("", {"messages": [{"role": "user", "content": "?"}]}, 5.0)

    потоки = [threading.Thread(target=спросить) for _ in range(8)]
    for п in потоки:
        п.start()
    for п in потоки:
        п.join()

    assert модель.вызовов == 8, "все восемь обращений должны дойти до модели"
    assert модель.пик == 1, (
        f"в модель зашло {модель.пик} вызовов одновременно — это и есть "
        f"нарушение доступа в ggml")


def test_не_дождавшийся_очереди_получает_отказ_а_не_ждёт_вечно(модель):
    """Очередь из ждущих хуже отказа: человек у экрана ждал бы чужой ответ.

    Все вызывающие трактуют None как «модель не помогла» и продолжают без
    неё — разбор от этого беднеет, но не исчезает.
    """
    модель.длительность = 1.0
    send = runtime.in_process_sender("фиктивный.gguf")
    держим = threading.Thread(
        target=lambda: send("", {"messages": []}, 5.0), daemon=True)
    держим.start()
    time.sleep(0.15)                      # дать первому занять модель

    начало = time.monotonic()
    ответ = send("", {"messages": []}, 0.2)
    ушло = time.monotonic() - начало

    assert ответ is None, "не дождались очереди — обязан быть честный отказ"
    assert ушло < 0.9, f"ждали {ушло:.2f}с вместо отказа по таймауту"
    держим.join(timeout=5)


def test_модель_не_выгружается_из_под_идущего_ответа(модель):
    """Иначе следующий запрос поднимет ВТОРУЮ копию рядом с работающей.

    Два раза по два гигабайта на восьмигигабайтной машине — это смерть от
    нехватки памяти вместо ответа.
    """
    модель.длительность = 0.6
    send = runtime.in_process_sender("фиктивный.gguf")
    поток = threading.Thread(
        target=lambda: send("", {"messages": []}, 5.0), daemon=True)
    поток.start()
    time.sleep(0.15)

    assert runtime.unload() is False, "выгрузка посреди ответа недопустима"
    assert runtime.is_loaded() is True

    поток.join(timeout=5)
    assert runtime.unload() is True, "после ответа выгрузка обязана пройти"


def test_забыть_модель_сбрасывает_и_отложенную_попытку(monkeypatch):
    """reset() обещает «забыть» — значит и пятиминутную отсрочку по памяти.

    Иначе тест, задевший тесноту по памяти, молча ломает следующие: модель
    «не поднимается без причины» у того, кто прогнал их подряд.
    """
    monkeypatch.setattr(runtime, "enough_memory_for",
                        lambda путь: (False, "тесно"))
    runtime.reset()
    assert runtime.in_process_sender("фиктивный.gguf") is None

    м = ЛожнаяМодель()
    monkeypatch.setattr(runtime, "_load", lambda путь: м)
    monkeypatch.setattr(runtime, "enough_memory_for", lambda путь: (True, ""))
    runtime.reset()

    assert runtime.in_process_sender("фиктивный.gguf") is not None, (
        "память освободилась и reset прошёл — контур обязан включиться")
    runtime.reset()
