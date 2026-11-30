# -*- coding: utf-8 -*-
"""Четвёртый автономный контур обязан запускаться, а не лежать написанным.

НАЙДЕНО СКАНОМ ФЛАГОВ. У платформы четыре автономных контура: мировые
новости, синхронизация систем клиента, конкурентная разведка и автосигналы
(``iki/alerts_daemon.py``). Первые три лаунчер поднимает, у каждого рядом
объяснение. Четвёртого в лаунчере не было вовсе — ни строки, ни упоминания.

При этом контур написан целиком, снабжён исправлением, найденным живой
проверкой, и полностью подключён в ``serve()``. Более того, на экране
«Решения» стоит счётчик «Черновиков от автосигналов» — он структурно не мог
стать ненулевым, потому что производить их было некому.

Это пропуск, а не решение: намеренно выключенный контур в лаунчере описан
словами (так сделано с ``IKI_MORPH``).

Тест держит две вещи: флаг в лаунчере и умение платформы его прочитать.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ЛАУНЧЕР = Path(r"C:\Users\User\AppData\Local\Atlas\run_atlas.bat")


@pytest.fixture(scope="module")
def лаунчер() -> str:
    if not ЛАУНЧЕР.exists():
        pytest.skip("лаунчер лежит рядом с установленной платформой, не в коде")
    return ЛАУНЧЕР.read_text(encoding="utf-8", errors="ignore")


def _поднятые(текст: str) -> set:
    поднято = set()
    for строка in текст.splitlines():
        ч = строка.strip()
        if ч.lower().startswith("rem"):
            continue
        м = re.match(r"set\s+(IKI_[A-Z_]+|ATLAS_[A-Z_]+)\s*=\s*1\s*$", ч, re.I)
        if м:
            поднято.add(м.group(1).upper())
    return поднято


def test_flag_stoit_v_nastoyashchey_tochke_zapuska():
    """ГЛАВНАЯ ПРОВЕРКА — И ОНА НЕ ПРО ЛАУНЧЕР.

    Первая правка легла в run_atlas.bat и не сделала бы ничего: Atlas.exe
    запускает не его, а start_pc.py, и двадцать три флага несёт в себе сам.
    Поймано сверкой процессов, а не рассуждением — пришлось посмотреть, чем
    на самом деле порождён работающий сервер.

    Значит флаг обязан стоять там, где его прочитают при ЛЮБОМ запуске: в
    start_pc.py, через setdefault — чтобы явное «0» в окружении оставалось
    решением того, кто запускает.
    """
    from start_pc import ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ

    assert ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ.get("IKI_ALERTS_DAEMON") == "1"


def test_yavnyy_otkaz_vladelca_ne_perebivaetsya(monkeypatch):
    """Если владелец поставил «0», платформа не вправе его перебить."""
    import os

    import start_pc
    from iki import config

    monkeypatch.setitem(os.environ, "IKI_ALERTS_DAEMON", "0")
    start_pc._включить_контуры()

    assert os.environ["IKI_ALERTS_DAEMON"] == "0"
    assert config.alerts_daemon_default() is False


def test_vse_chetyre_avtonomnyh_kontura_podnyaty(лаунчер):
    """Четыре контура — четыре флага. Три из четырёх это не «почти все», это
    молчащий четвёртый. Проверяем и лаунчер: он остаётся в поставке для
    запуска без Atlas.exe, и расходиться с ним нельзя."""
    поднято = _поднятые(лаунчер)

    for флаг in ("IKI_EVENTS_DAEMON", "IKI_INTEGRATIONS_DAEMON",
                 "IKI_COMPETITOR_INTEL", "IKI_ALERTS_DAEMON"):
        assert флаг in поднято, флаг


def test_platforma_umeet_prochitat_flag():
    """Флаг в лаунчере без читателя бесполезен ровно так же, как читатель без
    флага."""
    import os

    from iki import config

    прежнее = os.environ.get("IKI_ALERTS_DAEMON")
    try:
        os.environ["IKI_ALERTS_DAEMON"] = "1"
        assert config.alerts_daemon_default() is True
        os.environ["IKI_ALERTS_DAEMON"] = "0"
        assert config.alerts_daemon_default() is False
    finally:
        if прежнее is None:
            os.environ.pop("IKI_ALERTS_DAEMON", None)
        else:
            os.environ["IKI_ALERTS_DAEMON"] = прежнее


def test_kontur_podklyuchyon_v_servere():
    """Он был подключён и до этой правки — не хватало только флага. Проверка
    держит связку целиком, чтобы её не разорвали с другой стороны."""
    сервер = (Path(__file__).resolve().parents[1] / "iki" / "api"
              / "server.py").read_text(encoding="utf-8")

    assert "from ..alerts_daemon import AlertsDaemon" in сервер
    assert "alerts_daemon.start(" in сервер


def test_pervyy_prohod_ne_podnimaet_alertov(tmp_path, monkeypatch):
    """Проверяем ПОВЕДЕНИЕ, а не обещание в комментарии.

    Первый проход обязан только зафиксировать базу сравнения. Иначе каждый
    перезапуск платформы заново «открывал» бы уже известные проблемы, и лента
    превращалась бы в шум при первом же рестарте — а владелец переставал бы
    её читать, вместе с настоящими алертами.
    """
    from iki.alerts_daemon import AlertsDaemon

    поднятые = []
    прогноз = {"forecast": {"trend": "растёт", "confidence": "high",
                            "forecast": [{"period_ahead": 1, "value": 100.0}]}}

    демон = AlertsDaemon(
        event_store=_ПустаяЛента(), decision_store=_ПустойРеестр(),
        forecast_fn=lambda: прогноз,
        dominance_fn=lambda: None, resilience_fn=lambda: None,
        autoscan_fn=lambda: None,
        on_alert=поднятые.append, clock=lambda: 1_000_000.0)

    первый = демон.run_once()

    assert not поднятые, поднятые
    assert (первый.get("alerts") or 0) == 0 or not поднятые


class _ПустаяЛента:
    """Лента, которая ничего не помнит: демону хватает, тесту не мешает."""

    def add(self, *_а, **_кв):
        return None

    def recent(self, *_а, **_кв):
        return []


class _ПустойРеестр:
    """Реестр решений без диска: черновик здесь никуда не пишется."""

    def load_decisions(self, *_а, **_кв):
        return []

    def save_decision(self, *_а, **_кв):
        return None

    def find_decision(self, *_а, **_кв):
        return None
