# -*- coding: utf-8 -*-
"""Картина мира честна про свежесть и пуста только с причиной.

Сторожится поведение, ради которого модуль построен: протухшее НАЗВАНО
протухшим, отсутствие сборки — состоянием первых минут, а в прогноз
допускаются только факторы с ИЗМЕРЕННЫМ опережением.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import картина_мира as км


def test_bez_snimka_otvet_a_ne_probel(tmp_path, monkeypatch):
    monkeypatch.setattr(км, "_файл",
                        lambda: str(tmp_path / "картина.ndjson"))
    с = км.сводка()
    assert с["есть"] is False
    assert "не собиралась" in с["почему"]


def test_svezhest_nazvana_chislom(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text('{"собрано": %f, "контуры": {"давление": {"ok": true}}}\n'
                    % (момент - 120), encoding="utf-8")
    с = км.сводка(now=момент)
    assert с["есть"] and not с["протухла"]
    assert 100 <= с["собрано_секунд_назад"] <= 140


def test_protuhshee_nazvano_protuhshim(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text('{"собрано": %f, "контуры": {}}\n'
                    % (момент - км.ПРОТУХАЕТ_ЧЕРЕЗ - 300), encoding="utf-8")
    с = км.сводка(now=момент)
    assert с["протухла"] is True
    assert "больше часа" in (с["оговорка"] or "")


def test_mertvyy_kontur_ne_vybroshen_a_nazvan(tmp_path, monkeypatch):
    """Пустое место читается как «в мире тихо» — контур обязан быть в списке."""
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text('{"собрано": %f, "контуры": {"ленты": '
                    '{"ok": false, "почему": "сеть молчит"}}}\n' % момент,
                    encoding="utf-8")
    с = км.сводка(now=момент)
    строки = {x["контур"]: x for x in с["контуры"]}
    assert "ленты" in строки and строки["ленты"]["жив"] is False
    assert "сеть молчит" in строки["ленты"]["словами"]


def test_svezhaya_kartina_ne_peresobiraetsya(tmp_path, monkeypatch):
    """Порог интервала держит: свежий снимок возвращается как есть."""
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text('{"собрано": %f, "контуры": {"метка": {"ok": true}}}\n'
                    % (момент - 10), encoding="utf-8")
    к = км.обновить(now=момент)
    assert "метка" in (к.get("контуры") or {}), \
        "свежий снимок обязан вернуться без пересборки"


def test_faktory_tolko_s_izmerennym_operezheniem(monkeypatch):
    """«Идут вместе» — контекст; в прогноз идёт только измеренный сдвиг."""
    подделка = {"посчитано": True, "пары": [
        {"из": "доход", "в": "остаток кассы", "связаны": True, "сдвиг_мес": 2},
        {"из": "доход", "в": "расход", "связаны": True, "сдвиг_мес": 0},
        {"из": "расход", "в": "остаток кассы", "связаны": False},
    ]}
    import iki.связи_клиента as св
    monkeypatch.setattr(св, "измерить", lambda з: подделка)
    итог = км.факторы_для_прогноза(записи=[])
    assert итог["есть"]
    assert len(итог["допущено"]) == 1
    assert итог["допущено"][0]["сдвиг_мес"] == 2
    assert len(итог["контекст"]) == 1
