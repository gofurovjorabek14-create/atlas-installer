# -*- coding: utf-8 -*-
"""Происхождение числа: файл → колонка → приведение из карт приёма.

Сторожится: родословная берётся из карты полей, а не выдумывается; поле без
карты даёт честное «не найдено», а не пустую строку; личные поля помечены;
фраза для экрана без технических имён приведения.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import происхождение as пр

_ПРИВЯЗКИ = [
    {"binding_id": "file:reestr", "name": "Реестр-договоров.csv",
     "field_map": [
         {"source_field": "Количество просроченных дней",
          "target_prop": "overdue_days", "transform": "to_number"},
         {"source_field": "ФИО", "target_prop": "name", "transform": "hash",
          "is_pii": True},
     ]},
    {"binding_id": "file:platezhi", "name": "Платежи.xlsx",
     "field_map": [
         {"source_field": "Дни просрочки", "target_prop": "overdue_days",
          "transform": "to_number"},
     ]},
]


def test_rodoslovnaya_iz_karty_poley():
    р = пр.родословная("overdue_days", _ПРИВЯЗКИ)
    assert [x["файл"] for x in р] == ["Реестр-договоров.csv", "Платежи.xlsx"]
    assert р[0]["колонка"] == "Количество просроченных дней"
    assert р[0]["приведение"] == "приведено к числу"


def test_pole_bez_karty_chestno_ne_naydeno():
    assert пр.родословная("margin", _ПРИВЯЗКИ) == []
    ф = пр.откуда("margin", привязки=_ПРИВЯЗКИ)
    assert "не найдено" in ф and "margin" in ф


def test_lichnye_pomecheny():
    р = пр.родословная("name", _ПРИВЯЗКИ)
    assert р[0]["личные"] is True and "личные" in р[0]["приведение"]


def test_fraza_dlya_ekrana_bez_tehnicheskih_imen():
    ф = пр.откуда("overdue_days", привязки=_ПРИВЯЗКИ, принято=4200)
    assert "to_number" not in ф and "принято 4200 строк" in ф
    assert "Реестр-договоров.csv" in ф and "Платежи.xlsx" in ф


def test_karta_proishozhdeniya_po_vsem_polyam():
    к = пр.карта_происхождения(_ПРИВЯЗКИ)
    assert set(к) == {"overdue_days", "name"}
    assert len(к["overdue_days"]) == 2
