# -*- coding: utf-8 -*-
"""Разделы «Книга риска» и «Кто есть кто» в отчёте руководству.

Со снимком реестра книга собирается по факторам и называет фактор за лимитом;
без общего ключа личности отчёт говорит, чем склейку закрыть, а не молчит;
на пустых записях оба раздела есть и называют причину.
"""

import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki.reports.board_report import написать, собрать

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _текст(записи, tmp_path):
    данные = собрать(записи=записи, факторы={}, прогноз={}, отчётность={},
                     связи={}, прочность={}, стена={}, сам=False,
                     организация="Клиент", отрасль="mfi")
    путь = написать(данные, str(tmp_path / "книга.docx"))
    with zipfile.ZipFile(путь) as z:
        корень = ET.fromstring(z.read("word/document.xml"))
    return " ".join(у.text or "" for у in корень.iter(_W + "t"))


def _реестр():
    з = []
    for i in range(10):
        p = {"outstanding_balance": 100.0, "employment": "Наёмный работник",
             "product_ref": "Микрозайм на потребление", "pk": f"D-{i}",
             "name": "Алиев Б." if i < 2 else f"Клиент {i}"}
        if i < 4:
            p["employment"] = "Трудовой мигрант"
        з.append({"binding_id": "file:reestr", "props": p})
    return з


def test_kniga_riska_v_otchyote_nazyvaet_faktor_za_limitom(tmp_path):
    т = _текст(_реестр(), tmp_path)
    assert "Книга риска" in т
    assert "«сбор»" in т and "За лимитом" in т
    assert "не измерен" in т                       # курс и ставка — честно


def test_kto_est_kto_bez_klyucha_nazyvaet_chem_zakryt(tmp_path):
    т = _текст(_реестр(), tmp_path)
    assert "Кто есть кто" in т
    assert "ПИНФЛ" in т and "кандидаты" in т


def test_na_pustyh_zapisyah_razdely_est_i_govoryat_prichinu(tmp_path):
    т = _текст([], tmp_path)
    assert "Книга не собрана" in т
    assert "Выгрузок нет" in т
