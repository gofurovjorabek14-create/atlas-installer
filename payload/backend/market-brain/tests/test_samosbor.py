# -*- coding: utf-8 -*-
"""Zero-Input Bootstrapping: папка с инвойсами → граф → 13 измерений → отчёт.

Синтетические документы трёх форматов (txt, docx, pdf сжатый и несжатый) + «скан»
без текста. Сторожим: документы читаются, инвойс разбирается, страна выводится из
порта, граф и план строятся сами, скан честно считается непрочитанным."""
from __future__ import annotations

import zipfile
import zlib
from pathlib import Path

from atlas_core.чтение_документов import текст_из_файла
from atlas_core.разбор_инвойса import извлечь_инвойс
from atlas_core.самосбор import загрузить_из_папки, собрать_записи
from atlas_core.язык_бизнеса import нашлись_термины


ИНВОЙС_БАТАРЕИ = """COMMERCIAL INVOICE
Invoice No: INV-2026-0042
Date: 15/03/2026
Seller: Ningbo Power Tech Co Ltd
Product: Lithium Battery Pack Type X
Quantity: 5000
Unit price: 12.50 USD
Total: 62500 USD
Country of origin: China
Port of loading: Ningbo
Port of discharge: Tashkent
Incoterms: FOB
"""

ИНВОЙС_ЭЛЕКТРОНИКА = """PROFORMA INVOICE
Contract No: CT-77
Supplier: Shenzhen Gadget Ltd
Product: Smartphone accessories
Quantity: 2000
Unit price: 15 USD
Total: 30000 USD
Port of loading: Shenzhen
Incoterms: CIF
"""


def _docx(path, текст):
    doc = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.'
           'openxmlformats.org/wordprocessingml/2006/main"><w:body>')
    for line in текст.splitlines():
        esc = (line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        doc += ('<w:p><w:r><w:t xml:space="preserve">' + esc + "</w:t></w:r></w:p>")
    doc += "</w:body></w:document>"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", doc)


def _pdf(path, текст, сжать=False):
    ops = "BT /F1 12 Tf 72 720 Td\n"
    for line in текст.splitlines():
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops += f"({esc}) Tj 0 -14 Td\n"
    ops += "ET"
    поток = ops.encode("latin-1", "ignore")
    if сжать:
        поток = zlib.compress(поток)
    pdf = (b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n4 0 obj<</Length "
           + str(len(поток)).encode() + b">>stream\n" + поток
           + b"\nendstream endobj\n%%EOF")
    Path(path).write_bytes(pdf)


def test_chtenie_treh_formatov_i_skan(tmp_path):
    t = tmp_path / "i.txt"; t.write_text(ИНВОЙС_БАТАРЕИ, encoding="utf-8")
    d = tmp_path / "i.docx"; _docx(d, ИНВОЙС_БАТАРЕИ)
    p1 = tmp_path / "u.pdf"; _pdf(p1, ИНВОЙС_БАТАРЕИ, сжать=False)
    p2 = tmp_path / "z.pdf"; _pdf(p2, ИНВОЙС_БАТАРЕИ, сжать=True)
    for f in (t, d, p1, p2):
        r = текст_из_файла(str(f))
        assert r["можно"] is True, f
        assert "Ningbo" in r["текст"] and "Battery" in r["текст"], f
    # «скан» без текста — честный отказ, не пустой текст
    s = tmp_path / "scan.png"; s.write_bytes(b"\x89PNG\r\n")
    rs = текст_из_файла(str(s))
    assert rs["можно"] is False and "скан" in rs["почему"].lower()


def test_izvlech_invojs_vyvodit_stranu_iz_porta():
    з = извлечь_инвойс(ИНВОЙС_БАТАРЕИ, имя="i.txt")
    assert "Battery" in з["товар"] and "Ningbo Power Tech" in з["поставщик"]
    assert з["цена_закупа"] == 12.5 and з["сумма_закупа"] == 62500
    assert з["страна_происхождения"] == "Китай"      # из origin China / порта Ningbo
    assert з["порт_отгрузки"].lower().startswith("ningbo")
    assert з["инкотермс"] == "FOB"


def test_pdf_ne_slipaetsya_polya_chistye(tmp_path):
    # регресс: PDF-строки не должны склеиваться в одну — иначе поставщик
    # проглатывает весь инвойс (поймано живым осмотром демо, тесты молчали)
    p = tmp_path / "inv.pdf"; _pdf(p, ИНВОЙС_БАТАРЕИ, сжать=True)
    текст = str(текст_из_файла(str(p))["текст"])
    з = извлечь_инвойс(текст, имя="inv.pdf")
    assert з["поставщик"] == "Ningbo Power Tech Co Ltd"     # без хвоста Product:…
    assert "Battery" in з["товар"] and "Product" not in з["поставщик"]


def test_bootstrap_odnoj_knopkoj(tmp_path):
    (tmp_path / "bat.txt").write_text(ИНВОЙС_БАТАРЕИ, encoding="utf-8")
    _docx(tmp_path / "el.docx", ИНВОЙС_ЭЛЕКТРОНИКА)
    (tmp_path / "skan.jpg").write_bytes(b"\xff\xd8\xff")   # скан
    (tmp_path / "readme.txt").write_text("просто заметка без сделки",
                                         encoding="utf-8")

    итог = загрузить_из_папки(str(tmp_path), страна_клиента="Узбекистан")
    assert итог["понял"] is True
    assert итог["профиль"]["отрасль"] == "трейдер"
    assert итог["записей"] == 2                       # два инвойса
    # главный товар — батареи (объём 62500 > 30000)
    assert "Battery" in (итог["главный_товар"] or "")
    assert итог["измерений"] == 13
    assert итог["запросы_демону"]                     # демон получил задачи
    # скан посчитан и назван, не проглочен
    assert итог["сбор"]["сканов"] == 1
    # первый отчёт — бизнес-формат владельца, без сисадминских слов
    отчёт = итог["первый_отчёт"]
    assert отчёт.startswith("Анализ цепочки поставок: аккумуляторы")
    assert "Статус обработки:" in отчёт and "Оперативные данные:" in отчёт
    assert "Проанализировано 2 рабочих документа" in отчёт
    assert "порт Нинбо" in отчёт and "Ningbo Power Tech" in отчёт
    assert "Battery" in отчёт                          # позиция названа
    # ни одного сисадминского термина: ни «демон», ни «сканер», ни «измерени»
    assert нашлись_термины(отчёт) == [], нашлись_термины(отчёт)
    assert "демон" not in отчёт.lower() and "измерени" not in отчёт.lower()


def test_pustaya_papka_chestno_govorit(tmp_path):
    (tmp_path / "note.txt").write_text("список покупок: хлеб, молоко",
                                       encoding="utf-8")
    итог = загрузить_из_папки(str(tmp_path))
    assert итог["понял"] is False and "не нашлось" in итог["почему"]


def test_zavod_uzly_polnaya_cepochka(tmp_path):
    (tmp_path / "bat.txt").write_text(ИНВОЙС_БАТАРЕИ, encoding="utf-8")
    итог = загрузить_из_папки(str(tmp_path))          # страна клиента = Узбекистан
    граф = итог["граф"]
    зид = "завод_Ningbo Power Tech Co Ltd"
    assert зид in граф.узлы and граф.узлы[зид].вид == "завод"
    assert граф.узлы[зид].регион == "Китай"
    # полная цепочка завод → провинция → порт → погранпереход → склад
    виды = {у.вид for у in граф.узлы.values()}
    assert "погранпереход" in виды and "склад" in виды
    assert any(i.startswith("провинция_") for i in граф.узлы)     # Чжэцзян по Нинбо
    assert "склад_Узбекистан" in граф.узлы
    из_завода = {п.к for спис in граф.исходящие.values()
                 for п in спис if п.от == зид}
    assert any(ц.startswith("провинция_") for ц in из_завода)     # первое звено
    assert any("Battery" in ц for ц in из_завода)                 # прямой завод→товар
    # последнее звено: склад → товар (груз дошёл до продажи)
    со_склада = {п.к for спис in граф.исходящие.values()
                 for п in спис if п.от == "склад_Узбекистан"}
    assert итог["главный_товар"] in со_склада
    assert "Ningbo Power Tech Co Ltd" in итог["заводы"]


def test_otchyot_pokazyvaet_marshrut_i_pogranperehod(tmp_path):
    (tmp_path / "bat.txt").write_text(ИНВОЙС_БАТАРЕИ, encoding="utf-8")
    отчёт = загрузить_из_папки(str(tmp_path))["первый_отчёт"]
    assert "Маршрут поставки:" in отчёт
    assert "Хоргос" in отчёт and "склад (Узбекистан)" in отчёт
    assert "погранпереход" in отчёт.lower()


def _фейк_собиратель(тексты):
    def собрать(адреса, клиент=None, зеркала=None):
        return [{"ключ_источника": a, "текст": т, "url": a}
                for a in адреса for т in тексты]
    return собрать


def test_knopka_zamykaet_demona(tmp_path):
    from atlas_core.исполнитель_поиска import ИсполнительПоиска
    (tmp_path / "bat.txt").write_text(ИНВОЙС_БАТАРЕИ, encoding="utf-8")
    исп = ИсполнительПоиска(собиратель=_фейк_собиратель(
        ["Дефицит и санкции: спрос на аккумуляторы вырос, поставки сорваны"]))
    итог = загрузить_из_папки(str(tmp_path), исполнитель=исп)
    assert итог["добор"] and итог["добор"]["закрыто"] > 0
    # отчёт остаётся на деловом языке — без сисадминских слов даже при замыкании
    assert нашлись_термины(итог["первый_отчёт"]) == []
    assert "Оперативные данные:" in итог["первый_отчёт"]
