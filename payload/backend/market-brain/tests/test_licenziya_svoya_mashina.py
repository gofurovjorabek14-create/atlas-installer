# -*- coding: utf-8 -*-
"""На машине владельца лицензия ничего не ограничивает.

ЗАЧЕМ. Лицензия ограничивает того, КОМУ продукт передали. На машине, где его
делают, ограничивать нечего и некого — а демонстрационный режим там мешал
работать: резал выборку расчёта до двадцати тысяч и держал на каждом экране
полосу о законченной бесплатной лицензии.

ЧТО СДЕЛАНО И ЧЕГО НЕ СДЕЛАНО. Подпись не подделывается и проверка не
обходится: на своей машине её просто не спрашивают. Признак явный
(``ATLAS_OWN_MACHINE``), ставится при запуске и снимается так же явно —
``ATLAS_OWN_MACHINE=0`` возвращает обычную проверку целиком.
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture()
def своя(monkeypatch):
    monkeypatch.setitem(os.environ, "ATLAS_OWN_MACHINE", "1")
    from iki import license_state
    license_state.reset()
    return license_state


@pytest.fixture()
def чужая(monkeypatch):
    monkeypatch.setitem(os.environ, "ATLAS_OWN_MACHINE", "0")
    from iki import license_state
    license_state.reset()
    return license_state


def test_na_svoey_mashine_rezhim_polnyy(своя):
    assert своя.current().full is True
    assert своя.is_full() is True


def test_vyborka_ne_rezhetsya(своя):
    """Единственное место, где лицензия влияла на РАСЧЁТ, а не на надписи."""
    assert своя.cap_sample(250_000) == 250_000
    assert своя.cap_sample(1_000_000) == 1_000_000


def test_vodyanoy_znak_govorit_pravdu(своя):
    """«Не для принятия решений» на своей машине было бы неправдой, но и
    чужим именем подписываться нечем: подпись честная."""
    знак = своя.current().watermark

    assert "ДЕМОНСТРАЦИОННЫЙ" not in знак.upper()
    assert "Машина владельца" in знак


def test_yavnyy_otkaz_vozvrashchaet_obychnuyu_proverku(чужая):
    """Флаг снимается так же явно, как ставится: «0» — это решение того, кто
    запускает, и платформа его не перебивает."""
    состояние = чужая.current()

    assert состояние.state != "valid" or состояние.licensee != "Машина владельца"


def test_flag_stoit_v_tochke_zapuska():
    """Прошлый раз флаг лёг в run_atlas.bat и не сделал бы ничего: Atlas.exe
    запускает start_pc.py. Урок записан тестом."""
    from start_pc import ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ

    assert ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ.get("ATLAS_OWN_MACHINE") == "1"
