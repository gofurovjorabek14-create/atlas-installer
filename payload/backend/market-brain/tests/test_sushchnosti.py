# -*- coding: utf-8 -*-
"""Сущности: склейка людей — только по сильному ключу; без него — отказ с именем колонки.

Сторожится поведение: две системы без общего ПИНФЛ не дают перекрёстных
займов, а называют, чем закрыть; с общим ПИНФЛ — считаются и помечены
ТОЖДЕСТВОМ; тёзки по имени — КАНДИДАТ, не склейка; отпечаток воспроизводим.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import сущности as с


def _без_ключа():
    return [
        {"binding_id": "crm", "props": {"name": "Алиев Б.", "phone": "998901"}},
        {"binding_id": "crm", "props": {"name": "Алиев Б.", "phone": "998901"}},
        {"binding_id": "reestr", "props": {"pk": "D-1", "name": "Алиев Б."}},
        {"binding_id": "reestr", "props": {"pk": "D-2", "name": "Каримов А."}},
    ]


def _с_ключом():
    return [
        {"binding_id": "crm", "props": {"pinfl": "111", "name": "Алиев Б."}},
        {"binding_id": "reestr", "props": {"pk": "D-1", "pinfl": "111"}},
        {"binding_id": "reestr", "props": {"pk": "D-2", "pinfl": "111"}},
        {"binding_id": "reestr", "props": {"pk": "D-3", "pinfl": "222"}},
    ]


def test_bez_silnogo_klyucha_skleyka_nevozmozhna_i_nazvano_chem_zakryt():
    к = с.карта_личности(_без_ключа())
    assert к["есть"] and not к["склейка_людей_возможна"]
    assert "ПИНФЛ" in к["чем_закрыть"]
    п = с.перекрёстные(_без_ключа())
    assert p_otkaz(п)
    assert п["кандидаты_по_имени"] == 1          # Алиев — тёзка в двух системах


def p_otkaz(п):
    return п["есть"] is False and п["обеспечение"] == "ОТКАЗ"


def test_s_obshchim_pinfl_schitaetsya_tozhdestvom():
    п = с.перекрёстные(_с_ключом())
    assert п["есть"] and п["ключ"] == "pinfl"
    assert п["людей"] == 2 and п["с_двумя_и_более_договорами"] == 1
    assert п["обеспечение"] == "ТОЖДЕСТВО"


def test_dubli_po_imeni_kandidat_a_ne_fakt():
    д = с.дубли_внутри(_без_ключа(), "name")
    assert д["кандидатов"] == 1
    assert д["кандидаты"][0]["обеспечение"] == "КАНДИДАТ"
    assert "не склейка" in д["оговорка"]


def test_otpechatok_vosproizvodim_i_ne_zavisit_ot_probelov():
    # Внутренний помощник переехал в `iki/сущности/личность.py` вместе со
    # всей картой личности: пакет сшивки заслонил прежний модуль того же
    # имени. Открытые имена остались на месте, внутреннее спрашивается там,
    # где оно живёт.
    from iki.сущности import личность as л
    assert л._отпечаток("  Алиев   Б. ") == л._отпечаток("алиев б.")
    assert л._отпечаток("") == ""


def test_pusto_otkaz():
    assert с.перекрёстные([])["есть"] is False
