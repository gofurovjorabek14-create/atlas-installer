# -*- coding: utf-8 -*-
"""Чтение Excel: все листы книги, а не первый.

НАЙДЕНО ЗАМЕРОМ на вопросе владельца «весь учёт МФО на Excel». Читатель брал
только первый лист; реестр, платежи и касса на разных вкладках одной книги
терялись молча — тот же класс, что метка BOM, съедавшая первую колонку.
"""
from __future__ import annotations

import os
import tempfile
import zipfile

from iki.local_discovery import _parse_xlsx


def _книга(листы):
    """Собрать .xlsx с несколькими листами. listы = {имя: [[строки]]}."""
    def лист_xml(строки):
        рядки = []
        for i, р in enumerate(строки, 1):
            яч = []
            for j, з in enumerate(р):
                к = chr(ord("A") + j)
                if isinstance(з, (int, float)):
                    яч.append(f'<c r="{к}{i}"><v>{з}</v></c>')
                else:
                    яч.append(f'<c r="{к}{i}" t="inlineStr"><is><t>{з}'
                              f"</t></is></c>")
            рядки.append(f'<row r="{i}">{"".join(яч)}</row>')
        return ('<?xml version="1.0"?><worksheet xmlns="http://schemas.'
                'openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                f'{"".join(рядки)}</sheetData></worksheet>')

    путь = os.path.join(tempfile.mkdtemp(), "книга.xlsx")
    имена = list(листы)
    with zipfile.ZipFile(путь, "w") as z:
        ov = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i+1}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>' for i in range(len(имена)))
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.'
                   'openxmlformats-package.relationships+xml"/><Default '
                   'Extension="xml" ContentType="application/xml"/><Override '
                   'PartName="/xl/workbook.xml" ContentType="application/vnd.'
                   'openxmlformats-officedocument.spreadsheetml.sheet.main'
                   f'+xml"/>{ov}</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.'
                   'openxmlformats.org/officeDocument/2006/relationships/'
                   'officeDocument" Target="xl/workbook.xml"/></Relationships>')
        sh = "".join(f'<sheet name="{имена[i]}" sheetId="{i+1}" '
                     f'r:id="rId{i+1}"/>' for i in range(len(имена)))
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0"?><workbook xmlns="http://schemas.'
                   'openxmlformats.org/spreadsheetml/2006/main" xmlns:r='
                   '"http://schemas.openxmlformats.org/officeDocument/2006/'
                   f'relationships"><sheets>{sh}</sheets></workbook>')
        rel = "".join(f'<Relationship Id="rId{i+1}" Type="http://schemas.'
                      'openxmlformats.org/officeDocument/2006/relationships/'
                      f'worksheet" Target="worksheets/sheet{i+1}.xml"/>'
                      for i in range(len(имена)))
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/relationships">'
                   f"{rel}</Relationships>")
        for i, имя in enumerate(имена):
            z.writestr(f"xl/worksheets/sheet{i+1}.xml", лист_xml(листы[имя]))
    return путь


def test_vse_listy_knigi_chitayutsya():
    """Реестр, платежи, касса на трёх вкладках — все три доходят."""
    книга = _книга({
        "Реестр": [["Номер договора", "Остаток", "Дней просрочки"],
                   ["NM-1", 1_000_000, 0], ["NM-2", 2_000_000, 45]],
        "Платежи": [["Номер договора", "Дата платежа", "Сумма"],
                    ["NM-1", "01.03.2026", 150_000]],
        "Касса": [["Месяц", "Остаток кассы"], ["2026-03", 3_600_000_000]],
    })
    строки = _parse_xlsx(книга)
    assert len(строки) == 4, f"прочитано {len(строки)}, а листов на 4 строки"
    # У каждого листа своя шапка: колонки не перемешаны.
    поля = {к for р in строки for к in р}
    assert "Остаток кассы" in поля and "Дата платежа" in поля


def test_u_kazhdogo_lista_svoya_shapka():
    """Шапка второго листа НЕ берётся от первого."""
    книга = _книга({
        "А": [["Номер договора", "Остаток"], ["NM-1", 100]],
        "Б": [["Совсем", "Другие", "Колонки"], ["x", "y", "z"]],
    })
    строки = _parse_xlsx(книга)
    assert any("Другие" in р for р in строки), "шапка второго листа потеряна"
    assert any("Остаток" in р for р in строки), "первый лист потерян"


def test_pustoy_list_ne_lomaet_knigu():
    книга = _книга({
        "Данные": [["Номер договора", "Остаток"], ["NM-1", 100]],
        "Пустой": [],
    })
    строки = _parse_xlsx(книга)
    assert len(строки) == 1 and строки[0]["Номер договора"] == "NM-1"
