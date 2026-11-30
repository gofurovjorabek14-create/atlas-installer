# -*- coding: utf-8 -*-
"""Приём любого формата: каждый читатель — на файле с известным ответом.

Файлы строятся здесь же, руками, байт в байт: DBF в кодировке DOS (старая
1С, FoxPro), SQLite с двумя таблицами, XML обмена, ODS, HTML-таблица под
именем .xls (так «экспортируют в Excel» сайты), отчёт с колонками
фиксированной ширины, NDJSON, архив с CSV внутри, XLSX под чужим расширением.
Сторожится и честный отказ: двоичный XLS без Excel, документ Word, скан.
"""

import json
import sqlite3
import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import приём_любого as пл
from iki.local_discovery import read_file_rows, read_header, DEFAULT_EXTENSIONS


# ── строители файлов ─────────────────────────────────────────────────────────

def _dbf(path: Path, кодировка: str = "cp866") -> None:
    """dBase III: три поля — номер (C), сумма (N), дата (D); две живые записи
    и одна удалённая."""
    поля = [(b"NOMER", b"C", 10, 0), (b"SUMMA", b"N", 12, 2), (b"DATA", b"D", 8, 0),
            ("ФИЛИАЛ".encode(кодировка), b"C", 12, 0)]
    описатели = b""
    for имя, тип, длина, дробных in поля:
        описатели += имя.ljust(11, b"\x00") + тип + b"\x00" * 4 + bytes([длина, дробных]) + b"\x00" * 14
    длина_записи = 1 + sum(п[2] for п in поля)
    записи = [
        (b" ", b"D-001", b"1250.50", b"20260901", "Фергана".encode(кодировка)),
        (b"*", b"D-002", b"999.00", b"20260902", "Ташкент".encode(кодировка)),
        (b" ", b"D-003", b"10.00", b"20260903", "Андижан".encode(кодировка)),
    ]
    длина_заголовка = 32 + len(описатели) + 1
    шапка = bytes([0x03, 126, 9, 5]) + struct.pack("<IHH", len(записи), длина_заголовка, длина_записи)
    шапка += b"\x00" * 17 + bytes([0x65 if кодировка == "cp866" else 0xC9]) + b"\x00\x00"
    тело = b""
    for флаг, н, с, д, ф in записи:
        тело += флаг + н.ljust(10) + с.rjust(12) + д + ф.ljust(12)
    path.write_bytes(шапка + описатели + b"\x0d" + тело + b"\x1a")


def _sqlite(path: Path) -> None:
    с = sqlite3.connect(str(path))
    с.execute("CREATE TABLE договоры (номер TEXT, остаток REAL)")
    с.execute("CREATE TABLE платежи (номер TEXT, сумма REAL)")
    с.executemany("INSERT INTO договоры VALUES (?, ?)", [("D-1", 100.0), ("D-2", 200.0)])
    с.executemany("INSERT INTO платежи VALUES (?, ?)", [("D-1", 10.0)])
    с.commit()
    с.close()


def _xml(path: Path) -> None:
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<Выгрузка Дата="2026-09-01">\n'
        '  <Договор Номер="D-1"><Остаток>100</Остаток><Контрагент><ИНН>123</ИНН></Контрагент></Договор>\n'
        '  <Договор Номер="D-2"><Остаток>200</Остаток><Контрагент><ИНН>456</ИНН></Контрагент></Договор>\n'
        '</Выгрузка>\n', encoding="utf-8")


def _ods(path: Path) -> None:
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        '<office:body><office:spreadsheet><table:table table:name="Лист1">'
        '<table:table-row><table:table-cell office:value-type="string"><text:p>Номер</text:p></table:table-cell>'
        '<table:table-cell office:value-type="string"><text:p>Остаток</text:p></table:table-cell></table:table-row>'
        '<table:table-row><table:table-cell office:value-type="string"><text:p>D-1</text:p></table:table-cell>'
        '<table:table-cell office:value-type="float" office:value="100"><text:p>100</text:p></table:table-cell></table:table-row>'
        '<table:table-row><table:table-cell office:value-type="string"><text:p>D-2</text:p></table:table-cell>'
        '<table:table-cell office:value-type="float" office:value="200"><text:p>200</text:p></table:table-cell></table:table-row>'
        '</table:table></office:spreadsheet></office:body></office:document-content>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", content)


def _html_xls(path: Path) -> None:
    path.write_text(
        "<html><body><table><tr><td>меню</td></tr></table>"
        "<table><tr><th>Номер</th><th>Остаток</th></tr>"
        "<tr><td>D-1</td><td>100</td></tr><tr><td>D-2</td><td>200</td></tr></table>"
        "</body></html>", encoding="cp1251")


def _фикс(path: Path) -> None:
    path.write_bytes(
        ("НОМЕР     ОСТАТОК     ФИЛИАЛ\n"
         "--------- ----------- ----------\n"
         "D-1           100.00  Фергана\n"
         "D-2           200.00  Ташкент\n").encode("cp866"))


def _ndjson(path: Path) -> None:
    path.write_text('{"номер": "D-1", "остаток": 100, "адрес": {"город": "Фергана"}}\n'
                    '\n{"номер": "D-2", "остаток": 200, "адрес": {"город": "Ташкент"}}\n',
                    encoding="utf-8")


# ── проверки ─────────────────────────────────────────────────────────────────

def test_dbf_v_kodirovke_dos_s_udalyonnoy_zapisyu(tmp_path):
    f = tmp_path / "REESTR.DBF"
    _dbf(f, "cp866")
    assert пл.опознать(str(f))["формат"] == "dbf"
    строки = list(пл.строки(str(f)))
    assert [с["NOMER"] for с in строки] == ["D-001", "D-003"]      # удалённая пропущена
    assert строки[0]["SUMMA"] == 1250.5 and строки[0]["DATA"] == "2026-09-01"
    assert строки[0]["ФИЛИАЛ"] == "Фергана" and строки[1]["ФИЛИАЛ"] == "Андижан"


def test_dbf_kodirovka_opredelyaetsya_bez_bayta_yazyka(tmp_path):
    """Байт языка обнулён (так делают старые программы) — кодировка по
    читаемости: «Фергана» должна выйти русским словом, не псевдографикой."""
    f = tmp_path / "old.dbf"
    _dbf(f, "cp866")
    б = bytearray(f.read_bytes())
    б[29] = 0
    f.write_bytes(bytes(б))
    строки = list(пл.строки(str(f)))
    assert строки[0]["ФИЛИАЛ"] == "Фергана"


def test_sqlite_vse_tablicy_s_imenem_tablicy(tmp_path):
    f = tmp_path / "учёт.db"
    _sqlite(f)
    assert пл.опознать(str(f))["формат"] == "sqlite"
    строки = list(пл.строки(str(f)))
    assert {с["таблица"] for с in строки} == {"договоры", "платежи"}
    assert sum(1 for с in строки if с["таблица"] == "договоры") == 2


def test_xml_povtoryayushchiysya_element_s_atributami_i_vlozhennym(tmp_path):
    f = tmp_path / "обмен.xml"
    _xml(f)
    строки = list(пл.строки(str(f)))
    assert строки == [{"Номер": "D-1", "Остаток": "100", "Контрагент.ИНН": "123"},
                      {"Номер": "D-2", "Остаток": "200", "Контрагент.ИНН": "456"}]


def test_ods(tmp_path):
    f = tmp_path / "книга.ods"
    _ods(f)
    assert пл.опознать(str(f))["формат"] == "ods"
    строки = list(пл.строки(str(f)))
    assert строки == [{"Номер": "D-1", "Остаток": "100"}, {"Номер": "D-2", "Остаток": "200"}]


def test_html_pod_imenem_xls_chitaetsya_kak_tablica(tmp_path):
    f = tmp_path / "экспорт.xls"
    _html_xls(f)
    о = пл.опознать(str(f))
    assert о["формат"] == "html" and о["как"] == "сигнатура"
    строки = read_file_rows(str(f), max_rows=10)
    assert строки == [{"Номер": "D-1", "Остаток": "100"}, {"Номер": "D-2", "Остаток": "200"}]


def test_tekst_fiksirovannoy_shiriny_v_dos(tmp_path):
    f = tmp_path / "otchet.txt"
    _фикс(f)
    assert пл.опознать(str(f))["формат"] == "текст_фикс"
    строки = list(пл.строки(str(f)))
    assert строки[0]["НОМЕР"] == "D-1" and строки[0]["ФИЛИАЛ"] == "Фергана"
    assert строки[1]["ОСТАТОК"] == "200.00"


def test_ndjson_ploskim_slovaryom(tmp_path):
    f = tmp_path / "поток.ndjson"
    _ndjson(f)
    строки = list(пл.строки(str(f)))
    assert строки[1] == {"номер": "D-2", "остаток": 200, "адрес.город": "Ташкент"}


def test_arhiv_chitaetsya_iznutri(tmp_path):
    csv_ = tmp_path / "реестр.csv"
    csv_.write_text("номер;остаток\nD-1;100\nD-2;200\n", encoding="cp1251")
    z = tmp_path / "выгрузка.zip"
    with zipfile.ZipFile(z, "w") as zz:
        zz.write(csv_, "реестр.csv")
        zz.writestr("readme.txt", "просто текст")
    строки = list(пл.строки(str(z)))
    assert [с["номер"] for с in строки] == ["D-1", "D-2"]
    assert all(с["файл_в_архиве"] == "реестр.csv" for с in строки)


def test_xlsx_pod_chuzhim_rasshireniem(tmp_path):
    """Файл .csv, внутри которого настоящий xlsx: расширение врёт, байты нет."""
    from iki.local_discovery import _parse_xlsx  # noqa: F401  (чтение есть)
    xlsx = tmp_path / "правда.csv"
    with zipfile.ZipFile(xlsx, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Л" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Номер</t></is></c><c r="B1" t="inlineStr"><is><t>Остаток</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>D-1</t></is></c><c r="B2"><v>100</v></c></row></sheetData></worksheet>')
    assert пл.опознать(str(xlsx))["формат"] == "xlsx"
    строки = read_file_rows(str(xlsx), max_rows=5)
    assert строки and строки[0]["Номер"] == "D-1"


def test_chestnye_otkazy(tmp_path, monkeypatch):
    monkeypatch.setattr(пл, "_есть_excel", lambda: False)
    xls = tmp_path / "старый.xls"
    xls.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    о = пл.опознать(str(xls))
    assert о["формат"] == "xls" and not о["читается"] and ".xlsx" in о["почему"]
    docx = tmp_path / "договор.docx"
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml", "<w/>")
    assert not пл.опознать(str(docx))["читается"]
    скан = tmp_path / "скан.jpg"
    скан.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
    assert not пл.опознать(str(скан))["читается"]
    пусто = tmp_path / "пусто.csv"
    пусто.write_bytes(b"")
    assert пл.опознать(str(пусто))["формат"] == "пусто"


def test_osmotr_ne_zovyot_excel_a_podklyuchenie_zovyot(tmp_path, monkeypatch):
    """Фоновый обход открывал каждый старый .xls через Excel с мигающим
    окном. Осмотр теперь откладывает такой файл до подключения."""
    monkeypatch.setattr(пл, "_есть_excel", lambda: True)
    звали = []
    monkeypatch.setattr(пл, "_строки_xls", lambda p: (звали.append(p) or iter([{"a": 1}])))
    xls = tmp_path / "старый.xls"
    xls.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    assert пл.опознать(str(xls))["читается"]
    try:
        read_file_rows(str(xls), max_rows=5)
        assert False, "осмотр не должен звать Excel"
    except ValueError as e:
        assert "при подключении" in str(e)
    assert not звали
    assert list(пл.строки(str(xls))) == [{"a": 1}] and звали


def test_osmotr_chitaet_tolko_nachalo_bolshogo_teksta(tmp_path):
    f = tmp_path / "журнал.csv"
    with open(f, "w", encoding="utf-8") as w:
        w.write("номер;остаток\n")
        for i in range(200_000):
            w.write(f"D-{i};{i}\n")
    assert f.stat().st_size > пл._ПРЕДЕЛ_ОСМОТРА
    import time
    t0 = time.time()
    строки = list(пл.строки(str(f), max_rows=5))
    assert len(строки) == 5 and строки[0]["номер"] == "D-0"
    assert time.time() - t0 < 2.0


def test_zagolovok_dlya_gruppirovki_i_rasshireniya_obhoda(tmp_path):
    f = tmp_path / "REESTR.DBF"
    _dbf(f)
    assert read_header(str(f)) == ("NOMER", "SUMMA", "DATA", "ФИЛИАЛ")
    for р in (".dbf", ".xml", ".ods", ".sqlite", ".html", ".txt", ".zip", ".xls"):
        assert р in DEFAULT_EXTENSIONS


def test_priyom_cherez_soedinitel(tmp_path):
    """FileConnector отдаёт строки DBF тем же потоком, что и приём."""
    from iki.integrations.base import FileConnector
    from iki.integrations.schema import ConsentScope, IntegrationBinding
    from iki.integrations.transports import file_transport
    f = tmp_path / "REESTR.DBF"
    _dbf(f)
    b = IntegrationBinding(client_id="t", platform_key="local_file", credentials_ref="",
                           consent=ConsentScope(client_id="t", purpose="scan"), endpoint=str(f))
    строки = list(FileConnector().pull(b, file_transport()))
    assert [с["NOMER"] for с in строки] == ["D-001", "D-003"]


def test_luchshaya_kodirovka():
    assert пл.лучшая_кодировка("Фергана, остаток".encode("cp866"), ("cp866", "cp1251")) == "cp866"
    assert пл.лучшая_кодировка("Фергана, остаток".encode("cp1251"), ("cp866", "cp1251")) == "cp1251"
    assert пл.лучшая_кодировка("Фергана".encode("utf-8")) == "utf-8"
