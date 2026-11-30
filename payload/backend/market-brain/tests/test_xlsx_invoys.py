# -*- coding: utf-8 -*-
"""xlsx/csv-инвойс через ТОТ ЖЕ экстрактор: строка таблицы сделок → запись.

Инвойс в экселе (форма или таблица) и pdf/docx-инвойс должны давать одну и ту же
запись. Сторожим: колонки маппятся ролевым словарём, страна выводится из порта,
граф и отчёт строятся так же, как из pdf."""
from __future__ import annotations

import zipfile

from atlas_core.разбор_инвойса import из_табличной_строки
from atlas_core.самосбор import загрузить_из_папки


def _xlsx(path, строки):
    def лист(строки):
        rs = []
        for i, r in enumerate(строки, 1):
            cs = []
            for j, z in enumerate(r):
                k = chr(ord("A") + j)
                if isinstance(z, (int, float)):
                    cs.append(f'<c r="{k}{i}"><v>{z}</v></c>')
                else:
                    cs.append(f'<c r="{k}{i}" t="inlineStr"><is><t>{z}'
                              f"</t></is></c>")
            rs.append(f'<row r="{i}">{"".join(cs)}</row>')
        return ('<?xml version="1.0"?><worksheet xmlns="http://schemas.'
                'openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                + "".join(rs) + "</sheetData></worksheet>")

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.'
                   'openxmlformats-package.relationships+xml"/><Default '
                   'Extension="xml" ContentType="application/xml"/><Override '
                   'PartName="/xl/workbook.xml" ContentType="application/vnd.'
                   'openxmlformats-officedocument.spreadsheetml.sheet.main'
                   '+xml"/><Override PartName="/xl/worksheets/sheet1.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.'
                   'spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/relationships"><Relationship '
                   'Id="rId1" Type="http://schemas.openxmlformats.org/'
                   'officeDocument/2006/relationships/officeDocument" '
                   'Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0"?><workbook xmlns="http://schemas.'
                   'openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://'
                   'schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
                   "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/relationships"><Relationship '
                   'Id="rId1" Type="http://schemas.openxmlformats.org/'
                   'officeDocument/2006/relationships/worksheet" '
                   'Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", лист(строки))


ШАПКА = ["Товар", "Поставщик", "Страна происхождения", "Цена закупа",
         "Количество", "Порт отгрузки"]


def test_iz_tablichnoj_stroki_edinyj_format():
    з = из_табличной_строки({"Товар": "Lithium Battery Pack",
                             "Поставщик": "Ningbo Power Tech",
                             "Страна происхождения": "China",
                             "Цена закупа": "12.5", "Количество": "5000",
                             "Порт отгрузки": "Ningbo"})
    assert з["товар"] == "Lithium Battery Pack"
    assert з["сумма_закупа"] == 62500.0             # цена × количество
    assert з["страна_происхождения"] == "Китай"     # из China / порта Ningbo
    assert з["порт_отгрузки"] == "Ningbo"


def test_stroka_bez_tovara_i_postavshchika_none():
    assert из_табличной_строки({"Договор": "77", "Остаток": "1000"}) is None


def test_xlsx_tablica_sdelok_do_otchyota(tmp_path):
    _xlsx(str(tmp_path / "сделки.xlsx"), [
        ШАПКА,
        ["Lithium Battery Pack Type X", "Ningbo Power Tech", "China",
         12.5, 5000, "Ningbo"],
        ["Smartphone accessories", "Shenzhen Gadget", "China", 2.0, 10000,
         "Shenzhen"],
    ])
    итог = загрузить_из_папки(str(tmp_path))
    assert итог["понял"] is True and итог["профиль"]["отрасль"] == "трейдер"
    assert итог["записей"] == 2
    assert "Battery" in (итог["главный_товар"] or "")
    отчёт = итог["первый_отчёт"]
    assert отчёт.startswith("Анализ цепочки поставок: аккумуляторы")
    assert "порт Нинбо" in отчёт


def test_csv_invoys(tmp_path):
    (tmp_path / "invoice.csv").write_text(
        "Товар,Поставщик,Страна происхождения,Цена закупа,Количество,Порт отгрузки\n"
        "Wheat batch,AgroRus,Russia,100,1000,Novorossiysk\n",
        encoding="utf-8")
    итог = загрузить_из_папки(str(tmp_path))
    assert итог["понял"] is True and итог["записей"] == 1
    з = итог["сбор"]["записей"][0]
    assert з["товар"] == "Wheat batch" and з["страна_происхождения"] == "Россия"
