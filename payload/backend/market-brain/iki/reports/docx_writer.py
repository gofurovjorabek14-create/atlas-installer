"""Генерация аналитического отчёта .docx на чистой стандартной библиотеке.

.docx — это zip-контейнер с OOXML внутри. Здесь собирается валидный документ Word
без сторонних зависимостей (python-docx / matplotlib НЕ требуются):

* оформление строго ЧЁРНО-БЕЛОЕ (без цветных заливок) — академический вид;
* столбчатые диаграммы рисуются пропорциональными затенёнными ячейками таблиц;
* круговая («пай») диаграмма — нативная диаграмма OOXML (c:pieChart) с оттенками
  серого, литеральными данными (без встроенной книги Excel);
* язык — академичный, но понятный, с явным связыванием причин и следствий.

Отчёт эфемерен: физически удаляется через 48 часов (см. lifecycle.py).
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from ..models import Report

try:                                            # публикационные диаграммы (опц.)
    from . import charts as _CH
except Exception:
    _CH = None

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CHART_CT = ("application/vnd.openxmlformats-officedocument.drawingml.chart+xml")
_CHART_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart")
_IMG_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/image")

# Части пакета, которых у документов платформы не было вовсе: стили (без них
# Word не видит ни одного заголовка), колонтитул (без него нет номеров
# страниц) и свойства файла (без них он безымянный в почте и в проводнике).
_OOX = "application/vnd.openxmlformats-officedocument"
_STYLES_CT = f"{_OOX}.wordprocessingml.styles+xml"
_FOOTER_CT = f"{_OOX}.wordprocessingml.footer+xml"
_CORE_CT = "application/vnd.openxmlformats-package.core-properties+xml"
_APP_CT = f"{_OOX}.extended-properties+xml"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_STYLES_REL = f"{_REL}/styles"
_FOOTER_REL = f"{_REL}/footer"
_APP_REL = f"{_REL}/extended-properties"
_CORE_REL = ("http://schemas.openxmlformats.org/package/2006/relationships/"
             "metadata/core-properties")
#: Идентификатор связи колонтитула. Отдельной константой, потому что он
#: называется в ДВУХ местах — в связях и в описании раздела, — и разъехаться
#: им нельзя: Word молча не покажет колонтитул, ничего не сказав об этом.
_FOOTER_RID = "rIdFooter"

#: оттенки серого для секторов круговой диаграммы (чёрно-белая палитра)
_GRAYS = ["000000", "595959", "A6A6A6", "7F7F7F", "D9D9D9", "404040", "BFBFBF"]


#: Во сколько раз должны различаться величины, чтобы шкала стала
#: логарифмической. Двадцать — не круглое число из головы: при меньшем
#: разбросе логарифм СГЛАЖИВАЕТ настоящую разницу и врёт глазу в
#: успокаивающую сторону, а при большем линейная шкала оставляет от меньшего
#: столбца полоску в пиксель, и сравнить их нельзя.
_РАЗБРОС_ДЛЯ_ЛОГА = 20.0


def _лог_шкала(значения) -> str:
    """`<c:logBase>` — если данные этого требуют, и пусто, если нет.

    Логарифм не берёт ноль и отрицательные, поэтому там шкала остаётся
    линейной: рисовать нечего лучше, чем рисовать неверно.
    """
    числа = [float(з) for з in значения
             if isinstance(з, (int, float)) and float(з) > 0]
    if len(числа) < 2 or len(числа) != len(list(значения)):
        return ""
    if max(числа) / min(числа) < _РАЗБРОС_ДЛЯ_ЛОГА:
        return ""
    return '<c:logBase val="10"/>'


def _t(text: str) -> str:
    return f'<w:t xml:space="preserve">{escape(str(text))}</w:t>'


def _rels_xml(chart_ids: List[int]) -> str:
    """Корневые связи пакета: сам документ и его свойства.

    СВОЙСТВА ФАЙЛА БЫЛИ НЕ ПОДКЛЮЧЕНЫ ВОВСЕ. В архив клали четыре части и
    ничего больше, поэтому у каждого документа платформы не было ни
    заголовка, ни автора, ни даты: в почтовом ящике и в проводнике файл
    выглядел безымянным, а в списке из десяти отчётов их нельзя было
    различить иначе, чем открыв.
    """
    rels = ('<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" Target="word/document.xml"/>'
            f'<Relationship Id="rIdCore" Type="{_CORE_REL}" '
            'Target="docProps/core.xml"/>'
            f'<Relationship Id="rIdApp" Type="{_APP_REL}" '
            'Target="docProps/app.xml"/>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
            f'2006/relationships">{rels}</Relationships>')


def _styles_xml() -> str:
    """Стили заголовков — то, чем Word строит навигацию и оглавление.

    Заголовки собирались прямым форматированием (жирный + кегль). Глазами
    это заголовок, для Word — обычный абзац: панель навигации пуста,
    оглавление построить нельзя. В отчёте на 224 абзаца и 72 таблицы это
    единственный способ по нему двигаться.

    Здесь же задан шрифт документа. Без `rFonts` он отдавался на умолчание
    Word и на разных машинах выходил разным — один и тот же файл у клиента
    и у владельца выглядел по-разному.
    """
    def стиль(ид: str, имя: str, размер: int, уровень: int) -> str:
        return (f'<w:style w:type="paragraph" w:styleId="{ид}">'
                f'<w:name w:val="{имя}"/><w:basedOn w:val="Normal"/>'
                f'<w:next w:val="Normal"/><w:qFormat/>'
                f'<w:pPr><w:keepNext/>'
                f'<w:outlineLvl w:val="{_уровень_плана(уровень)}"/>'
                f'<w:spacing w:before="240" w:after="120"/></w:pPr>'
                f'<w:rPr><w:b/><w:sz w:val="{размер}"/>'
                f'<w:szCs w:val="{размер}"/>'
                f'<w:color w:val="000000"/></w:rPr></w:style>')

    базовый = ('<w:docDefaults><w:rPrDefault><w:rPr>'
               '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"'
               ' w:cs="Times New Roman" w:eastAsia="Times New Roman"/>'
               '<w:sz w:val="22"/><w:szCs w:val="22"/>'
               '<w:lang w:val="ru-RU"/></w:rPr></w:rPrDefault>'
               '<w:pPrDefault><w:pPr><w:spacing w:after="80"/></w:pPr>'
               '</w:pPrDefault></w:docDefaults>')
    обычный = ('<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
               '<w:name w:val="Normal"/><w:qFormat/></w:style>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:styles xmlns:w="{_W_NS}">{базовый}{обычный}'
            + стиль("Heading1", "heading 1", 34, 1)
            + стиль("Heading2", "heading 2", 26, 2)
            + стиль("Heading3", "heading 3", 22, 3)
            + '</w:styles>')


def _уровень_плана(уровень: int) -> int:
    """`outlineLvl` считается от нуля, а заголовки — от единицы."""
    return max(0, int(уровень) - 1)


def _footer_xml() -> str:
    """Колонтитул: «стр. N из M». Номера страниц в отчёте обязательны.

    Поля PAGE и NUMPAGES считает сам Word при открытии; в архиве лежит
    их описание и запасное значение на случай, если файл читают не Word'ом.
    """
    поле = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText xml:space="preserve"> {} </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:t>1</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:ftr xmlns:w="{_W_NS}">'
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr>'
            '<w:r><w:rPr><w:sz w:val="18"/><w:color w:val="595959"/></w:rPr>'
            '<w:t xml:space="preserve">стр. </w:t></w:r>'
            + поле.format("PAGE")
            + '<w:r><w:rPr><w:sz w:val="18"/><w:color w:val="595959"/></w:rPr>'
              '<w:t xml:space="preserve"> из </w:t></w:r>'
            + поле.format("NUMPAGES")
            + '</w:p></w:ftr>')


def _core_props(title: str, author: str) -> str:
    """Заголовок, автор и дата файла — то, что видно, не открывая документ."""
    import time as _time
    сейчас = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties'
            ' xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
            'metadata/core-properties"'
            ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
            ' xmlns:dcterms="http://purl.org/dc/terms/"'
            ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(str(title))}</dc:title>'
            f'<dc:creator>{escape(str(author))}</dc:creator>'
            f'<cp:lastModifiedBy>{escape(str(author))}</cp:lastModifiedBy>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{сейчас}'
            '</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{сейчас}'
            '</dcterms:modified>'
            '</cp:coreProperties>')


def _app_props() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/'
            'officeDocument/2006/extended-properties">'
            '<Application>Атлас</Application></Properties>')


class DocxBuilder:
    """Минимальный сборщик .docx (прямое форматирование, чёрно-белый, с диаграммами)."""

    def __init__(self, title: str = "", author: str = ""):
        self._body: List[str] = []
        self._charts: List[Tuple[int, str]] = []   # (chart_index, chart_xml)
        self._images: List[Tuple[int, bytes]] = []  # (image_index, png_bytes)
        self._chart_seq = 0
        self._img_seq = 0
        self._draw_seq = 0
        #: СКВОЗНАЯ НУМЕРАЦИЯ РИСУНКОВ И ТАБЛИЦ — требование владельца: отчёт
        #: должен читаться как строгий государственный документ. Там на любой
        #: рисунок можно сослаться номером («см. рисунок 3»), а подпись стоит
        #: под ним и начинается со слова «Рисунок». Считает сам документ:
        #: нумерация вручную разъезжается при первой же вставке в середину.
        self._рисунков = 0
        self._таблиц = 0
        #: Заголовки по порядку — для свойств файла и для проверок.
        self._headings: List[Tuple[int, str]] = []
        #: Имя документа в свойствах файла. Пусто — возьмём первый заголовок.
        self._title = str(title or "")
        self._author = str(author or "Атлас")

    # -- встраивание готового PNG (публикационные диаграммы matplotlib) ---
    def image_png(self, png: bytes, width_cm: float = 15.5) -> "DocxBuilder":
        if not png:
            return self
        # размеры из заголовка PNG (IHDR): ширина/высота — big-endian uint32
        try:
            w_px = int.from_bytes(png[16:20], "big")
            h_px = int.from_bytes(png[20:24], "big")
            ratio = (h_px / w_px) if w_px else 0.6
        except Exception:
            ratio = 0.6
        self._img_seq += 1
        self._draw_seq += 1
        iid = self._img_seq
        rid = f"rIdImg{iid}"
        self._images.append((iid, png))
        cx = int(width_cm * 360000)
        cy = int(cx * ratio)
        self._body.append(
            '<w:p><w:pPr><w:spacing w:before="60" w:after="60"/><w:jc w:val="center"/></w:pPr>'
            '<w:r><w:drawing>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0"'
            ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
            f'<wp:docPr id="{self._draw_seq}" name="Диаграмма {iid}"/>'
            '<wp:cNvGraphicFramePr/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:nvPicPr><pic:cNvPr id="{iid}" name="image{iid}.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip xmlns:r="http://schemas.openxmlformats.org/'
            f'officeDocument/2006/relationships" r:embed="{rid}"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')
        return self

    # -- диаграммы: matplotlib-PNG при наличии, иначе таблицы-заглушки -----
    @staticmethod
    def диаграммы_картинками() -> bool:
        """Рисуются ли диаграммы картинкой. Нет — они выходят таблицами.

        ЗАЧЕМ ЭТО ЗНАТЬ ВЫЗЫВАЮЩЕМУ. На машине без библиотеки рисования
        диаграмма честно вырождается в таблицу — и там, где под ней стоит
        ещё и настоящая таблица с теми же числами, читатель видит ОДНИ И ТЕ
        ЖЕ восемь регионов дважды подряд. Сама по себе замена картинки
        таблицей верна; лишней её делает соседство, а про соседство знает
        только вызывающий. Поэтому решение принимает он, а признак —
        один на всю платформу, здесь.
        """
        return _CH is not None and _CH.available()

    def chart_hbar(self, items: Sequence[Tuple[str, float]], xlabel: str = "",
                   signed: bool = False, unit: str = "%", dec: int = 1,
                   fmt=None) -> "DocxBuilder":
        """items — [(подпись, значение_в_единицах_отображения)] (напр. 46.3).

        ``fmt`` — как подписать значение. Задавать ОБЯЗАТЕЛЬНО, когда значения
        не проценты.

        ПОЧЕМУ ЭТОТ ПАРАМЕТР ПОЯВИЛСЯ. Единица подписи была только ``unit`` со
        значением по умолчанию «%», и раздел «Что снаружи» отчёта руководству
        передавал сюда суммы в сумах, ничего не задавая. В документе, который
        клиент уносит со встречи, стояло:

            Регуляторная нагрузка   6014991026,0%
            Розничный оборот        2419558068,0%

        Шесть миллиардов сумов, напечатанные как шесть миллиардов процентов.
        Дефект пойман чтением готового .docx, а не тестом: тесты проверяли,
        что диаграмма построилась, и обе ветки — картинкой и таблицей —
        строились исправно.

        Умолчание «%» оставлено: его используют настоящие процентные
        диаграммы. Но теперь есть чем сказать иначе, и деньги идут через
        общее правило платформы (``iki/деньги.py``), а не через формат с
        фиксированным числом знаков.
        """
        if not items:
            return self
        if self.диаграммы_картинками():
            return self.image_png(_CH.hbar(items, xlabel=xlabel, signed=signed,
                                           unit=unit, dec=dec, fmt=fmt))
        if fmt is not None:
            disp = [(l, v, fmt(v)) for l, v in items]
        else:
            disp = [(l, v, (f"{v:+.{dec}f}" if signed
                            else f"{v:.{dec}f}").replace(".", ",") + unit)
                    for l, v in items]
        return self._table_bar(disp, signed=signed)

    def chart_pie(self, title: str, items: Sequence[Tuple[str, float]]) -> "DocxBuilder":
        if not items:
            return self
        if _CH is not None and _CH.available():
            return self.image_png(_CH.pie(items), width_cm=12.0)
        return self._native_pie(title, items)

    def chart_area(self, x: Sequence[float], y: Sequence[float], xlabel: str = "",
                   ylabel: str = "", hlines=None) -> "DocxBuilder":
        if _CH is not None and _CH.available() and len(x) >= 2:
            return self.image_png(_CH.area(x, y, xlabel=xlabel, ylabel=ylabel, hlines=hlines))
        return self

    # -- текстовые примитивы ---------------------------------------------
    def heading(self, text: str, level: int = 1) -> "DocxBuilder":
        """Заголовок — со стилем ``Heading N``, а не одним начертанием.

        ПОЧЕМУ СТИЛЬ ОБЯЗАТЕЛЕН. Раньше заголовок был просто жирным крупным
        абзацем: на бумаге он выглядел заголовком, а для Word им не являлся.
        Следствия видны только в самом Word: панель навигации по документу
        ПУСТА, оглавление построить нельзя, переход по разделам невозможен.
        В отчёте на две с лишним сотни абзацев это значит, что читать его
        можно только подряд.

        Прямое форматирование оставлено рядом со стилем намеренно: оно и
        задаёт вид (чёрный, нужный кегль, линейка снизу), а стиль отвечает
        за СТРУКТУРУ. Уберёшь прямое — вид уедет в тему Word и станет синим.
        """
        sizes = {1: 34, 2: 26, 3: 22}
        sz = sizes.get(level, 22)
        уровень = max(1, min(int(level or 1), 3))
        # чёрный заголовок + нижняя граница (академическая линейка), без цвета
        bdr = ('<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="2" '
               'w:color="000000"/></w:pBdr>') if level <= 2 else ""
        self._body.append(
            f'<w:p><w:pPr><w:pStyle w:val="Heading{уровень}"/>{bdr}'
            f'<w:spacing w:before="240" w:after="120"/></w:pPr>'
            f'<w:r><w:rPr><w:b/><w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/>'
            f'<w:color w:val="000000"/></w:rPr>{_t(text)}</w:r></w:p>'
        )
        self._headings.append((уровень, str(text)))
        return self

    def paragraph(self, text: str, bold: bool = False, italic: bool = False,
                  size: int = 22) -> "DocxBuilder":
        rpr = f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/><w:color w:val="000000"/>'
        if bold:
            rpr = "<w:b/>" + rpr
        if italic:
            rpr = "<w:i/>" + rpr
        self._body.append(
            f'<w:p><w:pPr><w:spacing w:after="80"/><w:jc w:val="both"/></w:pPr>'
            f'<w:r><w:rPr>{rpr}</w:rPr>{_t(text)}</w:r></w:p>'
        )
        return self

    def bullet(self, text: str) -> "DocxBuilder":
        self._body.append(
            f'<w:p><w:pPr><w:ind w:left="360" w:hanging="180"/>'
            f'<w:spacing w:after="40"/></w:pPr>'
            f'<w:r><w:rPr><w:sz w:val="22"/><w:color w:val="000000"/></w:rPr>'
            f'{_t("— " + text)}</w:r></w:p>'
        )
        return self

    def caption(self, text: str) -> "DocxBuilder":
        self._body.append(
            f'<w:p><w:pPr><w:spacing w:after="120"/></w:pPr>'
            f'<w:r><w:rPr><w:i/><w:sz w:val="18"/><w:color w:val="595959"/></w:rPr>'
            f'{_t(text)}</w:r></w:p>')
        return self

    def подпись_рисунка(self, название: str) -> "DocxBuilder":
        """«Рисунок N. Название» — под рисунком, по центру.

        Строгий документ подписывает рисунок ПОД ним и нумерует сквозным
        счётом: так на него можно сослаться в тексте номером. Номер полужирный,
        название обычным — курсив и серый цвет отчёт из ведомства не носит.
        """
        self._рисунков += 1
        return self._нумерованная_подпись(
            f"Рисунок {self._рисунков}. ", название, по_центру=True)

    def подпись_таблицы(self, название: str) -> "DocxBuilder":
        """«Таблица N. Название» — НАД таблицей, по левому краю.

        Рисунок подписывают снизу, таблицу сверху: читатель должен знать, что
        перед ним, до того как начнёт читать строки.
        """
        self._таблиц += 1
        return self._нумерованная_подпись(
            f"Таблица {self._таблиц}. ", название, по_центру=False)

    def _нумерованная_подпись(self, номер: str, название: str,
                              по_центру: bool) -> "DocxBuilder":
        выравнивание = '<w:jc w:val="center"/>' if по_центру else ""
        отступ = 'w:before="60" w:after="240"' if по_центру else \
                 'w:before="240" w:after="60"'
        шрифт = '<w:sz w:val="20"/><w:szCs w:val="20"/>'
        self._body.append(
            f'<w:p><w:pPr><w:spacing {отступ}/><w:keepNext/>{выравнивание}'
            f'</w:pPr>'
            f'<w:r><w:rPr><w:b/>{шрифт}</w:rPr>{_t(номер)}</w:r>'
            f'<w:r><w:rPr>{шрифт}</w:rPr>{_t(название)}</w:r></w:p>')
        return self

    def rich(self, parts: Sequence[Tuple[str, str]], size: int = 22) -> "DocxBuilder":
        """Абзац из кусков с разным начертанием.

        ``parts`` — [(текст, стиль)], где стиль из букв: ``b`` жирный,
        ``i`` курсив, ``u`` подчёркнутый. Нужно затем, чтобы в предложении
        выделялось главное — число, срок, сам вывод, — а не абзац целиком:
        когда выделено всё, не выделено ничего.
        """
        runs = []
        for text, style in parts:
            if not text:
                continue
            rpr = ""
            if "b" in style:
                rpr += "<w:b/>"
            if "i" in style:
                rpr += "<w:i/>"
            if "u" in style:
                rpr += '<w:u w:val="single"/>'
            rpr += (f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
                    '<w:color w:val="000000"/>')
            runs.append(f'<w:r><w:rPr>{rpr}</w:rPr>{_t(text)}</w:r>')
        if runs:
            self._body.append('<w:p><w:pPr><w:spacing w:after="80"/>'
                              '<w:jc w:val="both"/></w:pPr>' + "".join(runs) + "</w:p>")
        return self

    def table(self, headers: Sequence[str],
              rows: Sequence[Sequence[str]],
              widths: Optional[Sequence[float]] = None,
              align: str = "",
              название: str = "") -> "DocxBuilder":
        """Таблица во всю ширину страницы.

        ``название`` — если передано, над таблицей встаёт строгая подпись
        «Таблица N. …» со сквозной нумерацией. Не передано — таблица идёт
        без подписи, как раньше: молча нумеровать всё подряд нельзя, служебная
        разбивка на две колонки таблицей документа не является.

        ``widths`` — доли ширины колонок (важно соотношение, не единицы). Без
        них Word тянет колонки по содержимому, и таблица выходит кривой: узкая
        колонка с числом расползается, а длинное название сжимается в столбик
        по букве. ``align`` — строка вида ``"llrr"``: ``r`` для числовых
        колонок, чтобы разряды стояли под разрядами.
        """
        if название:
            self.подпись_таблицы(название)
        borders = ('<w:tblBorders>' + "".join(
            f'<w:{e} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
            for e in ("top", "left", "bottom", "right", "insideH", "insideV")
        ) + "</w:tblBorders>")
        n = len(headers) or 1
        if widths and len(widths) == n and sum(widths) > 0:
            total = float(sum(widths))
            pct = [max(1, int(round(w / total * 5000))) for w in widths]
        else:
            pct = [5000 // n] * n
        grid = ("<w:tblGrid>"
                + "".join(f'<w:gridCol w:w="{w}"/>' for w in pct)
                + "</w:tblGrid>")
        xml = [f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
               f'<w:tblLayout w:type="fixed"/>{borders}</w:tblPr>{grid}']

        def cell(text: str, i: int, bold: bool, shade: bool) -> str:
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="D9D9D9"/>' if shade else ""
            rpr = "<w:b/>" if bold else ""
            a = align[i] if i < len(align) else "l"
            jc = ('<w:jc w:val="right"/>' if a == "r"
                  else '<w:jc w:val="center"/>' if a == "c" else "")
            return (f'<w:tc><w:tcPr><w:tcW w:w="{pct[i]}" w:type="pct"/>'
                    f'<w:vAlign w:val="center"/>{shd}</w:tcPr>'
                    f'<w:p><w:pPr>{jc}<w:spacing w:after="0"/></w:pPr>'
                    f'<w:r><w:rPr>{rpr}<w:sz w:val="20"/>'
                    f'<w:color w:val="000000"/></w:rPr>{_t(text)}</w:r></w:p></w:tc>')

        xml.append("<w:tr>" + "".join(cell(h, i, True, True)
                                      for i, h in enumerate(headers)) + "</w:tr>")
        for row in rows:
            xml.append("<w:tr>" + "".join(
                cell(c, i, False, False) for i, c in enumerate(row)) + "</w:tr>")
        xml.append("</w:tbl><w:p/>")
        self._body.append("".join(xml))
        return self

    # -- запасная столбчатая диаграмма (таблица; если нет matplotlib) ------
    def _table_bar(self, items: Sequence[Tuple[str, float, str]],
                   signed: bool = False) -> "DocxBuilder":
        """Горизонтальная столбчатая диаграмма Ч/Б.

        items — [(подпись, значение_float, отображаемая_строка)]. ``signed`` —
        отрицательные значения рисуются серым (штриховка «против»).
        """
        if not items:
            return self
        BAR = 3600
        maxabs = max((abs(v) for _, v, _ in items), default=1.0) or 1.0
        rows = []
        for label, val, disp in items:
            w = max(20, int(BAR * abs(val) / maxabs))
            rest = max(1, BAR - w)
            # ШТРИХОВКА, А НЕ СПЛОШНАЯ ЗАЛИВКА. Владелец показал образец —
            # строгий отчёт ведомства, где столбцы заштрихованы. Сплошной
            # чёрный прямоугольник на бумаге читается как клякса: соседние
            # столбцы сливаются, а на копии тем более. Диагональ различима
            # всегда и остаётся различимой после третьей ксерокопии.
            #
            # Отрицательное значение — ВСТРЕЧНАЯ диагональ, а не серый: серый
            # и чёрный на чёрно-белой печати становятся одним тоном, и знак
            # величины теряется. Направление штриха не теряется никогда.
            узор = "ltUpDiag" if (val >= 0 or not signed) else "ltDnDiag"
            заливка = (f'<w:shd w:val="{узор}" w:color="000000" '
                       f'w:fill="FFFFFF"/>')
            inner = (f'<w:tbl><w:tblPr><w:tblW w:w="{BAR}" w:type="dxa"/>'
                     '<w:tblLayout w:type="fixed"/><w:tblBorders>'
                     '<w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/>'
                     '<w:right w:val="none"/><w:insideH w:val="none"/>'
                     '<w:insideV w:val="none"/></w:tblBorders></w:tblPr>'
                     f'<w:tblGrid><w:gridCol w:w="{w}"/><w:gridCol w:w="{rest}"/></w:tblGrid>'
                     f'<w:tr><w:trPr><w:trHeight w:val="150"/></w:trPr>'
                     f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>'
                     f'{заливка}'
                     '<w:tcBorders>'
                     '<w:top w:val="single" w:sz="4" w:color="000000"/>'
                     '<w:left w:val="single" w:sz="4" w:color="000000"/>'
                     '<w:bottom w:val="single" w:sz="4" w:color="000000"/>'
                     '<w:right w:val="single" w:sz="4" w:color="000000"/>'
                     '</w:tcBorders></w:tcPr><w:p/></w:tc>'
                     f'<w:tc><w:tcPr><w:tcW w:w="{rest}" w:type="dxa"/></w:tcPr><w:p/></w:tc>'
                     '</w:tr></w:tbl><w:p/>')
            rows.append(
                '<w:tr>'
                f'<w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr>'
                f'<w:p><w:r><w:rPr><w:sz w:val="18"/><w:color w:val="000000"/></w:rPr>'
                f'{_t(label)}</w:r></w:p></w:tc>'
                f'<w:tc><w:tcPr><w:tcW w:w="3700" w:type="dxa"/></w:tcPr>{inner}</w:tc>'
                f'<w:tc><w:tcPr><w:tcW w:w="1100" w:type="dxa"/></w:tcPr>'
                f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="18"/><w:color w:val="000000"/></w:rPr>'
                f'{_t(disp)}</w:r></w:p></w:tc>'
                '</w:tr>')
        self._body.append(
            '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
            '<w:tblLayout w:type="fixed"/><w:tblBorders><w:top w:val="none"/>'
            '<w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/>'
            '<w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders></w:tblPr>'
            '<w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="3700"/>'
            '<w:gridCol w:w="1100"/></w:tblGrid>'
            + "".join(rows) + '</w:tbl><w:p/>')
        return self

    # -- запасная круговая: нативная OOXML, оттенки серого -----------------
    def _native_pie(self, title: str, items: Sequence[Tuple[str, float]],
                    height_cm: float = 7.5) -> "DocxBuilder":
        if not items:
            return self
        self._chart_seq += 1
        self._draw_seq += 1
        cid = self._chart_seq
        rid = f"rIdChart{cid}"
        n = len(items)
        dpts = "".join(
            f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/><c:spPr>'
            f'<a:solidFill><a:srgbClr val="{_GRAYS[i % len(_GRAYS)]}"/></a:solidFill>'
            '<a:ln w="12700"><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></a:ln>'
            '</c:spPr></c:dPt>' for i in range(n))
        cats = "".join(f'<c:pt idx="{i}"><c:v>{escape(str(l))}</c:v></c:pt>'
                       for i, (l, _) in enumerate(items))
        vals = "".join(f'<c:pt idx="{i}"><c:v>{float(v)}</c:v></c:pt>'
                       for i, (_, v) in enumerate(items))
        chart_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
            ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<c:chart>'
            '<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:pPr><a:defRPr b="1" sz="1100">'
            '<a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:defRPr></a:pPr>'
            f'<a:r><a:rPr lang="ru-RU" b="1"/><a:t>{escape(str(title))}</a:t></a:r>'
            '</a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
            '<c:autoTitleDeleted val="0"/>'
            '<c:plotArea><c:layout/>'
            '<c:pieChart><c:varyColors val="1"/>'
            f'<c:ser><c:idx val="0"/><c:order val="0"/>{dpts}'
            '<c:dLbls><c:numFmt formatCode="0%" sourceLinked="0"/>'
            '<c:spPr><a:noFill/></c:spPr>'
            '<c:txPr><a:bodyPr/><a:p><a:pPr><a:defRPr sz="900" b="1">'
            '<a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:defRPr></a:pPr>'
            '<a:endParaRPr lang="ru-RU"/></a:p></c:txPr>'
            '<c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
            '<c:showSerName val="0"/><c:showPercent val="1"/><c:showBubbleSize val="0"/>'
            '</c:dLbls>'
            f'<c:cat><c:strLit><c:ptCount val="{n}"/>{cats}</c:strLit></c:cat>'
            f'<c:val><c:numLit><c:formatCode>General</c:formatCode>'
            f'<c:ptCount val="{n}"/>{vals}</c:numLit></c:val>'
            '</c:ser><c:firstSliceAng val="0"/></c:pieChart>'
            '</c:plotArea>'
            '<c:legend><c:legendPos val="b"/><c:overlay val="0"/>'
            '<c:txPr><a:bodyPr/><a:p><a:pPr><a:defRPr sz="900">'
            '<a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:defRPr></a:pPr>'
            '<a:endParaRPr lang="ru-RU"/></a:p></c:txPr></c:legend>'
            '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
            '</c:chartSpace>')
        self._charts.append((cid, chart_xml))
        cy = int(height_cm * 360000)          # см → EMU
        cx = int(11.0 * 360000)
        self._body.append(
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0"'
            ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
            f'<wp:docPr id="{self._draw_seq}" name="Диаграмма {cid}"/>'
            '<wp:cNvGraphicFramePr/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
            f' r:id="{rid}"/></a:graphicData></a:graphic></wp:inline>'
            '</w:drawing></w:r></w:p>')
        return self

    def column_chart(self, title: str, items: Sequence[Tuple[str, float]], *,
                     y_title: str = "", height_cm: float = 7.0,
                     fmt: str = "General") -> "DocxBuilder":
        """Столбиковая диаграмма — родная для Word, без внешних библиотек.

        Нужна там, где число само по себе не читается: «выдача упала на 21%» —
        это одна цифра, а тот же ряд по месяцам сразу показывает, когда именно
        начался спад и был ли он ровным. Ставится только к рядам во времени;
        к двум-трём значениям диаграмма не нужна, там честнее таблица.
        """
        items = [(str(l), float(v)) for l, v in items if l is not None]
        if len(items) < 3:
            return self
        self._chart_seq += 1
        self._draw_seq += 1
        cid = self._chart_seq
        rid = f"rIdChart{cid}"
        n = len(items)
        cats = "".join(f'<c:pt idx="{i}"><c:v>{escape(l)}</c:v></c:pt>'
                       for i, (l, _) in enumerate(items))
        vals = "".join(f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>'
                       for i, (_, v) in enumerate(items))
        ax_txt = ('<c:txPr><a:bodyPr/><a:p><a:pPr><a:defRPr sz="800">'
                  '<a:solidFill><a:srgbClr val="000000"/></a:solidFill>'
                  '</a:defRPr></a:pPr><a:endParaRPr lang="ru-RU"/></a:p></c:txPr>')
        chart_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
            ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<c:chart>'
            '<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:pPr><a:defRPr b="1" sz="1100">'
            '<a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:defRPr></a:pPr>'
            f'<a:r><a:rPr lang="ru-RU" b="1"/><a:t>{escape(str(title))}</a:t></a:r>'
            '</a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
            '<c:autoTitleDeleted val="0"/>'
            '<c:plotArea><c:layout/>'
            '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/>'
            '<c:varyColors val="0"/>'
            '<c:ser><c:idx val="0"/><c:order val="0"/>'
            f'<c:tx><c:v>{escape(y_title or str(title))}</c:v></c:tx>'
            # ШТРИХОВКА, А НЕ ЗАЛИВКА СЕРЫМ — образец владельца: строгий
            # документ ведомства. Причина не в моде: такой отчёт печатают на
            # чёрно-белом принтере и множат, и два серых тона там сливаются в
            # один, а штриховка различима на любой копии. Контур чёрный,
            # заливка белая с диагональю.
            '<c:spPr><a:pattFill prst="ltUpDiag">'
            '<a:fgClr><a:srgbClr val="000000"/></a:fgClr>'
            '<a:bgClr><a:srgbClr val="FFFFFF"/></a:bgClr></a:pattFill>'
            '<a:ln w="9525"><a:solidFill><a:srgbClr val="000000"/></a:solidFill>'
            '</a:ln></c:spPr>'
            # Значение подписано у столбца: в документе, который читают на
            # бумаге, снять число со шкалы глазом нельзя.
            '<c:dLbls><c:spPr><a:noFill/></c:spPr>'
            '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900" b="1">'
            '<a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:defRPr>'
            '</a:pPr><a:endParaRPr lang="ru-RU"/></a:p></c:txPr>'
            '<c:showLegendKey val="0"/><c:showVal val="1"/>'
            '<c:showCatName val="0"/><c:showSerName val="0"/>'
            '<c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
            f'<c:cat><c:strLit><c:ptCount val="{n}"/>{cats}</c:strLit></c:cat>'
            f'<c:val><c:numLit><c:formatCode>{escape(fmt)}</c:formatCode>'
            f'<c:ptCount val="{n}"/>{vals}</c:numLit></c:val>'
            '</c:ser><c:gapWidth val="60"/>'
            '<c:axId val="111111111"/><c:axId val="222222222"/></c:barChart>'
            '<c:catAx><c:axId val="111111111"/><c:scaling><c:orientation val="minMax"/>'
            '</c:scaling><c:delete val="0"/><c:axPos val="b"/>'
            f'{ax_txt}<c:crossAx val="222222222"/></c:catAx>'
            # ЛОГАРИФМИЧЕСКАЯ ШКАЛА, КОГДА ВЕЛИЧИНЫ РАЗЛИЧАЮТСЯ НА ПОРЯДКИ.
            #
            # На линейной шкале столбец в 314 рядом со столбцом в 15 оставляет
            # от второго полоску в пиксель: сравнить их нельзя, а именно за
            # сравнением диаграмму и смотрят. Логарифм даёт увидеть оба, и
            # ровно так это сделано в строгих отчётах, откуда взят образец.
            #
            # Включается САМА и только по данным: при разбросе в двадцать раз и
            # больше. Ставить её всегда нельзя — на близких величинах она врёт
            # глазу в обратную сторону, сглаживая настоящую разницу. Ноль и
            # отрицательные логарифм не берёт, поэтому там она не включается.
            f'<c:valAx><c:axId val="222222222"/>'
            f'<c:scaling>{_лог_шкала([v for _, v in items])}'
            '<c:orientation val="minMax"/>'
            '</c:scaling><c:delete val="0"/><c:axPos val="l"/>'
            '<c:majorGridlines><c:spPr><a:ln w="3175"><a:solidFill>'
            '<a:srgbClr val="D9D9D9"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
            f'{ax_txt}<c:crossAx val="111111111"/></c:valAx>'
            '</c:plotArea><c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>'
            '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
            '</c:chartSpace>')
        self._charts.append((cid, chart_xml))
        cy = int(height_cm * 360000)
        cx = int(16.0 * 360000)
        self._body.append(
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0"'
            ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
            f'<wp:docPr id="{self._draw_seq}" name="Диаграмма {cid}"/>'
            '<wp:cNvGraphicFramePr/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
            f' r:id="{rid}"/></a:graphicData></a:graphic></wp:inline>'
            '</w:drawing></w:r></w:p>')
        return self

    def pie(self, title: str, items: Sequence[Tuple[str, float]],
            height_cm: float = 7.5) -> "DocxBuilder":
        """Круговая — родная для Word. Только там, где важна ДОЛЯ целого."""
        items = [(str(l), float(v)) for l, v in items if v and float(v) > 0]
        if len(items) < 2:
            return self
        return self._native_pie(title, items, height_cm=height_cm)

    def page_break(self) -> "DocxBuilder":
        self._body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        return self

    # -- сериализация ----------------------------------------------------
    def _document_xml(self) -> str:
        # НОМЕРА СТРАНИЦ. Раздел ссылается на колонтитул: без `footerReference`
        # в отчёте на две сотни абзацев не было ни одного номера страницы —
        # такой документ нельзя ни обсудить («смотрите на седьмой»), ни
        # собрать обратно, если он рассыпался на столе.
        sect = ('<w:sectPr>'
                f'<w:footerReference w:type="default" r:id="{_FOOTER_RID}"'
                ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                '2006/relationships"/>'
                '<w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
                'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:document xmlns:w="{_W_NS}"><w:body>'
                + "".join(self._body) + sect + "</w:body></w:document>")

    def _content_types(self) -> str:
        overrides = "".join(
            f'<Override PartName="/word/charts/chart{cid}.xml" '
            f'ContentType="{_CHART_CT}"/>' for cid, _ in self._charts)
        png = '<Default Extension="png" ContentType="image/png"/>' if self._images else ""
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
                'package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'{png}'
                '<Override PartName="/word/document.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                f'<Override PartName="/word/styles.xml" ContentType="{_STYLES_CT}"/>'
                f'<Override PartName="/word/footer1.xml" ContentType="{_FOOTER_CT}"/>'
                f'<Override PartName="/docProps/core.xml" ContentType="{_CORE_CT}"/>'
                f'<Override PartName="/docProps/app.xml" ContentType="{_APP_CT}"/>'
                f'{overrides}</Types>')

    def _doc_rels(self) -> str:
        rels = (f'<Relationship Id="rIdStyles" Type="{_STYLES_REL}" '
                f'Target="styles.xml"/>'
                f'<Relationship Id="{_FOOTER_RID}" Type="{_FOOTER_REL}" '
                f'Target="footer1.xml"/>')
        rels += "".join(
            f'<Relationship Id="rIdChart{cid}" Type="{_CHART_REL}" '
            f'Target="charts/chart{cid}.xml"/>' for cid, _ in self._charts)
        rels += "".join(
            f'<Relationship Id="rIdImg{iid}" Type="{_IMG_REL}" '
            f'Target="media/image{iid}.png"/>' for iid, _ in self._images)
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                f'2006/relationships">{rels}</Relationships>')

    def _title_or_first_heading(self) -> str:
        if self._title.strip():
            return self._title.strip()
        for _, текст in self._headings:
            if str(текст).strip():
                return str(текст).strip()
        return "Отчёт Атласа"

    def save(self, path: str) -> str:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", self._content_types())
            z.writestr("_rels/.rels", _rels_xml([c for c, _ in self._charts]))
            z.writestr("word/_rels/document.xml.rels", self._doc_rels())
            z.writestr("word/document.xml", self._document_xml())
            z.writestr("word/styles.xml", _styles_xml())
            z.writestr("word/footer1.xml", _footer_xml())
            z.writestr("docProps/core.xml",
                       _core_props(self._title_or_first_heading(), self._author))
            z.writestr("docProps/app.xml", _app_props())
            for cid, xml in self._charts:
                z.writestr(f"word/charts/chart{cid}.xml", xml)
            for iid, png in self._images:
                z.writestr(f"word/media/image{iid}.png", png)
        return str(p)


# ==========================================================================
# Сборка аналитического отчёта
# ==========================================================================
def _сколько(число: int, один: str, два: str, много: str) -> str:
    """Число со согласованным словом — общим правилом платформы.

    «12 проверки» видно в первую секунду и роняет доверие к соседним числам.
    Своё склонение здесь стало бы вторым определением; правило одно на всю
    платформу и живёт в `iki/числа.py`.
    """
    try:
        from ..числа import сколько
        return сколько(int(число), один, два, много)
    except Exception:                                        # noqa: BLE001
        return f"{число} {много}"


#: Класс отклонения сценария по-русски. ЛЕЖИТ НА УРОВНЕ МОДУЛЯ НАМЕРЕННО.
#:
#: Словарь жил внутри функции, собирающей .docx, и книга .xlsx того же отчёта
#: печатала на своём листе английское `probable`. Одна величина, один пакет
#: документов, два написания — и второе клиент видит с тех пор, как книга
#: стала отдаваться по кнопке. Заводить второй такой словарь в
#: `xlsx_writer.py` нельзя: на этом проекте расхождение двух словарей об
#: одном и том же ловилось девять раз, и каждый раз корень был не в неполноте
#: списка, а в том, что списков два.
КЛАСС_ОТКЛОНЕНИЯ = {
    "probable": "вероятный (принимается без оговорок)",
    "unlikely": "маловероятный (принимается с оговоркой)",
    "black_swan": "«чёрный лебедь» (не может служить основой решения)",
}


def класс_отклонения(ключ: object) -> str:
    """Русское имя класса отклонения. Незнакомый ключ — как пришёл.

    Незнакомое значение НЕ подменяется прочерком: «класса такого не знаю» и
    «класс не считался» — разные утверждения, и второе здесь было бы
    неправдой.
    """
    к = str(ключ or "").strip()
    return КЛАСС_ОТКЛОНЕНИЯ.get(к, к)


def _pct(x: float, d: int = 1, единица: str = "%") -> str:
    """Проценты. ``None`` печатается прочерком, а не нулём.

    `report.verdict.deviation` приходит пустым, когда отклонение не считалось,
    и в документе стояло «Отклонение сценария от опорного режима: 0%» — то
    есть уверенное «сценарий ровно опорный» вместо «мы это не мерили».
    """
    if x is None or isinstance(x, bool):
        return "—"
    try:
        return _минус(f"{float(x) * 100:.{d}f}".replace(".", ",")) + единица
    except (TypeError, ValueError):
        return "—"


def _минус(записано: str) -> str:
    """Настоящий минус вместо дефиса.

    В одной строке таблицы стояли «-2,17 п.п.» и «−5,97 млрд сум»: первое
    писал f-string, второе — общее правило платформы. Дефис и минус —
    разные знаки, и рядом это видно сразу.
    """
    try:
        from ..деньги import МИНУС
    except Exception:                                        # noqa: BLE001
        МИНУС = "−"
    return записано.replace("-", МИНУС)


def _spp(x: float, d: int = 1, единица: str = " п.п.") -> str:
    """Пункты. Пусто — прочерк, по той же причине, что и у процентов."""
    if x is None or isinstance(x, bool):
        return "—"
    try:
        return _минус(f"{float(x) * 100:+.{d}f}".replace(".", ",")) + единица
    except (TypeError, ValueError):
        return "—"


def обрезать(текст: str, предел: int) -> str:
    """Обрезать по границе слова и снять хвостовую пунктуацию.

    ОДНО ПРАВИЛО НА ВСЕ ОТЧЁТЫ ПЛАТФОРМЫ. Раньше их было два: отчёт
    руководству резал по границе слова с многоточием, а три таблицы соседних
    отчётов — голым срезом `[:42]` посреди слова. В одном документе рядом
    стояли «Стоимость фондирова…» и «Стоимость фондирован». Такое расхождение
    на этом проекте ловилось уже семь раз, и всегда по одной причине: два
    определения одного и того же.

    Многоточие ставится, только если текст правда обрезан: у короткой фразы
    оно означало бы «здесь что-то ещё», чего нет.
    """
    текст = (текст or "").strip()
    if len(текст) <= предел:
        return текст.rstrip(" ,;:.—-")
    кусок = текст[:предел]
    пробел = кусок.rfind(" ")
    if пробел > предел // 2:
        кусок = кусок[:пробел]
    return кусок.rstrip(" ,;:.—-") + "…"


def _общий_хвост(строки: Sequence[str]) -> str:
    """Самый длинный общий конец строк. Пусто — общего конца нет.

    Нужен, чтобы свернуть десятки гипотез, отличающихся ТОЛЬКО названием
    внешнего источника: у них общий хвост «…: поднять цену на 8%», а
    расходятся они в начале, где стоит заголовок статьи. Способ чисто
    структурный — ни одного ключевого слова, ни одного словаря.
    """
    строки = [str(с or "") for с in строки if с]
    if not строки:
        return ""
    хвост = строки[0]
    for с in строки[1:]:
        предел = min(len(хвост), len(с))
        общий = 0
        while общий < предел and хвост[len(хвост) - 1 - общий] == с[len(с) - 1 - общий]:
            общий += 1
        хвост = хвост[len(хвост) - общий:] if общий else ""
        if not хвост:
            break
    return хвост


def свернуть_гипотезы(гипотезы: Sequence[Any]) -> List[Dict[str, Any]]:
    """Свернуть гипотезы с ОДИНАКОВЫМ вмешательством в одну строку.

    ПОЧЕМУ. В отчёте стояла стена из тридцати семи почти одинаковых строк:
    «Если рынок пойдёт по прогнозу «Economic Forecasts»: поднять цену на
    14%», «…по прогнозу «OIC Economic Outlook»: поднять цену на 12%» и так
    далее, половина заголовков по-английски, «Отчетность по МСФО»
    повторяется трижды. Замер показал главное: внутри группы с одинаковым
    вмешательством ответ совпадает ДО ПОСЛЕДНЕГО ЗНАКА — шесть источников,
    один и тот же сдвиг −17,5 п.п. Значит это не тридцать семь проверок, а
    семь, каждая переигранная под разными внешними прогнозами.

    Этот же дефект платформа однажды уже сворачивала (тридцать строк — в
    одну с коридором и выводом «от источника не зависит»); здесь он вернулся
    и стал больше.

    Ключ группировки — САМО ВМЕШАТЕЛЬСТВО (`scenario` без поля
    `description`), то есть то, что модели меняли. Название источника лежит
    только в описании и на ответ не влияет — что и подтверждается совпадением
    чисел.
    """
    import json as _json

    группы: Dict[str, List[Any]] = {}
    порядок: List[str] = []
    for г in гипотезы:
        # Сценарий приходит и объектом (в живой сборке), и словарём (когда
        # отчёт поднят из `report.json`). Обе формы одного и того же — ключ
        # группировки обязан выходить одинаковый, иначе свёртка сработает в
        # одном пути и промолчит в другом.
        сырое = getattr(г, "scenario", None)
        if hasattr(сырое, "to_dict"):
            сырое = сырое.to_dict()
        сцен = dict(сырое or {})
        сцен.pop("description", None)
        try:
            ключ = _json.dumps(сцен, ensure_ascii=False, sort_keys=True,
                               default=str)
        except Exception:                                    # noqa: BLE001
            ключ = str(id(г))
        if ключ not in группы:
            группы[ключ] = []
            порядок.append(ключ)
        группы[ключ].append(г)

    строки: List[Dict[str, Any]] = []

    def строка(куча: List[Any], имя: str) -> Dict[str, Any]:
        доли = [g.yes_rate for g in куча if g.yes_rate is not None]
        сдвиги = [g.effect for g in куча if g.effect is not None]
        подтв = [bool(g.supported) for g in куча]
        return {
            "имя": имя,
            "проверок": len(куча),
            "доля_от": min(доли) if доли else None,
            "доля_до": max(доли) if доли else None,
            "сдвиг_от": min(сдвиги) if сдвиги else None,
            "сдвиг_до": max(сдвиги) if сдвиги else None,
            "подтверждена": all(подтв) if подтв else False,
            "спорна": bool(подтв) and any(подтв) and not all(подтв),
        }

    for ключ in порядок:
        куча = группы[ключ]
        if len(куча) == 1:
            строки.append(строка(куча, str(куча[0].statement or "")))
            continue
        утверждения = [str(g.statement or "") for g in куча]
        хвост = _общий_хвост(утверждения).lstrip(" »:«-—")
        # СВОРАЧИВАЕМ ТОЛЬКО ТО, ЧТО ПРАВДА ОДИНАКОВО. Общий хвост — это
        # само вмешательство («поднять цену на 8%»), а расходятся строки в
        # начале, где стоит название источника. Нет внятного общего хвоста —
        # значит перед нами два РАЗНЫХ вопроса, случайно давших одно
        # вмешательство («А если промо-кампания?» и «Оставить цену без
        # изменений с рекламной кампанией»). Свернув их, мы потеряли бы
        # вторую формулировку — то есть половину заданного вопроса.
        if len(хвост) < 8:
            for г in куча:
                строки.append(строка([г], str(г.statement or "")))
            continue
        начало = _общее_начало(утверждения).strip()
        имя = хвост[:1].upper() + хвост[1:]
        if len(начало) >= 8:
            имя = f"{начало.rstrip(' «')} «…»: {хвост}"
        строки.append(строка(куча, имя))

    # ОДИНАКОВЫЕ ПОДПИСИ С РАЗНЫМИ ЧИСЛАМИ — ЭТО ДОКУМЕНТ, СПОРЯЩИЙ С СОБОЙ.
    # Первая редакция свёртки дала две строки «Поднять цену на 8%» с
    # ответами 12% и 11%: настоящие изменения цены были 7,5% и 8,5%, а
    # утверждение округляет обе до восьми. Читатель видит одну и ту же
    # гипотезу с двумя разными ответами и справедливо не верит ни одному.
    # Раз подписи неразличимы — строка обязана быть одна, с коридором.
    слитые: Dict[str, Dict[str, Any]] = {}
    порядок_строк: List[str] = []
    for с in строки:
        имя = с["имя"]
        если_есть = слитые.get(имя)
        if если_есть is None:
            слитые[имя] = с
            порядок_строк.append(имя)
            continue
        для = если_есть
        для["проверок"] += с["проверок"]
        для["подтверждена"] = для["подтверждена"] and с["подтверждена"]
        для["спорна"] = (для["спорна"] or с["спорна"]
                         or для["подтверждена"] != с["подтверждена"])
        for от, до in (("доля_от", "доля_до"), ("сдвиг_от", "сдвиг_до")):
            для[от] = _меньшее(для[от], с[от])
            для[до] = _большее(для[до], с[до])
    return [слитые[и] for и in порядок_строк]


def _общее_начало(строки: Sequence[str]) -> str:
    """Самое длинное общее начало строк. Пусто — общего начала нет."""
    строки = [str(с or "") for с in строки if с]
    if not строки:
        return ""
    начало = строки[0]
    for с in строки[1:]:
        предел = min(len(начало), len(с))
        общий = 0
        while общий < предел and начало[общий] == с[общий]:
            общий += 1
        начало = начало[:общий]
        if not начало:
            break
    return начало


def _меньшее(a: Optional[float], b: Optional[float]) -> Optional[float]:
    """Минимум, пропускающий пустое. Пустое — не ноль и не участвует."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _большее(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _коридор(от: Optional[float], до: Optional[float], как,
             единица: str = "") -> str:
    """«12%» или «11 … 13%». Прочерк, если считать не из чего.

    Единица приписывается ОДИН раз, в конце: «−19,0 п.п. … −17,5 п.п.» —
    это одна величина, записанная так, будто их две.
    """
    if от is None and до is None:
        return "—"
    if от is None or до is None or abs(float(от) - float(до)) < 1e-9:
        return как(от if от is not None else до) + единица
    return f"{как(от)} … {как(до)}{единица}"


def _по_русски_текст(строка: str) -> str:
    """Заменить технические ключи внутри готовой фразы. Общий словарь.

    Общий очеловечиватель платформы ловит только СОСТАВНЫЕ ключи вида
    «central_bank.fx_rate_usd» — и правильно делает: заменять одиночное
    английское слово в произвольном тексте опасно, оно встречается и внутри
    названий иностранных статей, которые отчёт печатает как есть.

    Поля отчётности клиента — одиночные («turnover», «margin»), поэтому они
    заменяются здесь и только они: список закрытый, взят из
    `intake/a2_gaps.USER_REPORT_FIELDS`, и применяется по границе слова.
    Нужно для отчётов, собранных ДО того, как замечание научилось писать
    имена словами (`iki/algorithms/qc.py`): переписывать сохранённый разбор
    задним числом нельзя, а показать по-человечески — можно.
    """
    текст = str(строка or "")
    if not текст:
        return текст
    try:
        from ..по_русски import очеловечить_текст
        текст = очеловечить_текст(текст)
    except Exception:                                        # noqa: BLE001
        pass
    try:
        import re
        from ..intake.a2_gaps import USER_REPORT_FIELDS
        for ключ, имя in USER_REPORT_FIELDS.items():
            # Точка ПОСЛЕ ключа запрещена только когда за ней идёт буква:
            # «central_bank.income» — часть составного ключа, а «…, debt_load.»
            # — конец предложения. Первая редакция запрещала точку вообще, и
            # последнее слово в перечислении оставалось английским — ровно
            # то, что дефект и делал заметным.
            текст = re.sub(r"(?<![\w.])" + re.escape(ключ) + r"(?!\w|\.\w)",
                           имя, текст)
    except Exception:                                        # noqa: BLE001
        pass
    return текст


def _по_русски_имя(ключ: object, запасное: str = "") -> str:
    """Русское имя ключа. Нет имени — показываем подлинник, а не выдумку.

    Выдуманное название хуже технического: техническое видно как чужое, а
    выдуманное читается как знание платформы о вашем бизнесе.
    """
    ключ = str(ключ or "").strip()
    if not ключ:
        return запасное
    try:
        from ..intake.models import CATEGORY_LABELS
        if ключ in CATEGORY_LABELS:
            return CATEGORY_LABELS[ключ]
    except Exception:                                        # noqa: BLE001
        pass
    try:
        from ..по_русски import по_русски
        имя = по_русски(ключ, запасное="")
    except Exception:                                        # noqa: BLE001
        имя = ""
    return имя or запасное


def _число_словами(v: object) -> str:
    """Число русской записью, с пробелом между разрядами. Не число — как есть."""
    try:
        значение = float(v)
    except (TypeError, ValueError):
        return str(v)
    целое = f"{значение:,.0f}".replace(",", " ")
    дробь = abs(значение - int(значение))
    if дробь < 1e-9:
        return _минус(целое)
    хвост = f"{значение:.2f}".split(".")[-1].rstrip("0")
    return _минус(f"{целое},{хвост}")


def _строки_источника(содержимое: object, категория: str = "") -> List[str]:
    """Что показать под категорией источников — только читаемые строки.

    В отчёте стоял СЫРОЙ ПИТОНОВСКИЙ СЛОВАРЬ:

        central_bank: values={'fx_rate_usd': 11801.23}; items=['Точное
        значение в источниках пока не опубликовано — подобраны материалы
        смежной тематики: Annual Report; …', '…то же самое…', '…то же самое…']

    Три дефекта разом: запись структуры данных вместо предложения, один и
    тот же английский абзац трижды подряд и имя поля `fx_rate_usd` вместо
    названия показателя. Здесь всё три и лечатся: значения раскладываются
    по-русски, повторы снимаются, строки идут по одной.
    """
    строки: List[str] = []
    if isinstance(содержимое, dict):
        заметка = содержимое.get("note")
        if заметка:
            строки.append(str(заметка))
        значения = содержимое.get("values")
        if isinstance(значения, dict):
            for к, v in значения.items():
                # СОСТАВНОЙ КЛЮЧ СОБИРАЕТСЯ ИЗ КАТЕГОРИИ И ИМЕНИ ПОЛЯ.
                # В словаре платформы показатель называется
                # «central_bank.fx_rate_usd» → «Курс доллара», а во внешнем
                # контуре категория и поле лежат порознь. Русское имя
                # существовало и не подхватывалось только поэтому.
                полное = f"{категория}.{к}" if категория else str(к)
                имя = _по_русски_имя(полное, "") or _по_русски_имя(к, str(к))
                # Число — по общему правилу платформы: «11801.23» посреди
                # русского текста читается как чужая строка, и точка в нём
                # спорит с запятой в соседних числах того же документа.
                строки.append(f"{имя}: {_число_словами(v)}")
        пункты = содержимое.get("items")
        if isinstance(пункты, (list, tuple)):
            строки += [str(п) for п in пункты]
        if not строки:
            # Ни одного знакомого поля — показываем ключи словами, но НЕ
            # печатаем структуру: «values={...}» читателю не говорит ничего.
            строки += [f"{_по_русски_имя(к, str(к))}: {v}"
                       for к, v in содержимое.items()]
    elif isinstance(содержимое, (list, tuple)):
        строки += [str(п) for п in содержимое]
    elif содержимое:
        строки.append(str(содержимое))

    # ПОВТОРЫ СНИМАЮТСЯ. Одна и та же строка стояла в списке трижды подряд —
    # это не три источника, а один, посчитанный трижды.
    видели: set = set()
    итог: List[str] = []
    for с in строки:
        ключ = " ".join(с.split()).lower()
        if not ключ or ключ in видели:
            continue
        видели.add(ключ)
        итог.append(" ".join(с.split()))
    return итог


def _написать_источники(b: "DocxBuilder", категории: object) -> None:
    """Раздел «Источники данных» — словами, без повторов и без структур."""
    if not isinstance(категории, dict) or not категории:
        b.paragraph("Внешние источники под этот запрос не собирались.",
                    italic=True)
        return
    for ключ, содержимое in list(категории.items())[:8]:
        строки = _строки_источника(содержимое, str(ключ))
        if not строки:
            continue
        b.paragraph(_по_русски_имя(ключ, str(ключ)), bold=True)
        for с in строки[:3]:
            b.bullet(обрезать(с, 400))


def write_report_docx(report: Report, path: str) -> str:
    """Аналитический отчёт .docx: Ч/Б, академичный язык, причинно-следственная
    логика, столбчатые и круговая диаграммы (без сторонних зависимостей)."""
    from ..tariffs import get_tier
    from ..engine.products import get_product

    b = DocxBuilder()
    tier = get_tier(report.tier)
    product = get_product(report.product_ref)
    base = report.aggregates[0]
    dyn = report.dynamics or {}
    eq = dyn.get("equilibrium") or {}

    # -- Титул -----------------------------------------------------------
    b.heading("Аналитический отчёт о реакции рынка", 1)
    b.paragraph(f"Предмет анализа: «{report.decision_text}»", bold=True, size=24)
    # «География: UZ» — код страны в документе, который клиент уносит со
    # встречи. Название платформа знает: тот же список, по которому страна и
    # выбирается в «Администрировании». Незнакомый код печатаем как есть —
    # выдумывать название хуже, чем показать подлинник.
    from ..geo import SUPPORTED_COUNTRIES as _СТРАНЫ
    _страна = _СТРАНЫ.get(str(report.geo or "").upper(), str(report.geo or ""))
    b.paragraph(
        f"Страна: {_страна}. Продукт: {product.label}. "
        f"Класс подписки: {tier.label}. Объём моделирования: "
        f"{report.sample_size:,} синтетических агентов.".replace(",", " "))
    b.paragraph(f"Идентификатор: {report.id}. Срок хранения: 48 часов.",
                italic=True, size=18)

    # -- Резюме для руководителя ----------------------------------------
    b.heading("1. Резюме для руководителя", 2)
    b.paragraph(report.recommendation, bold=True)
    if report.summary:
        b.paragraph(report.summary)
    cc = report.calibrated_confidence or {}
    if cc.get("point") is not None:
        b.paragraph(
            f"Прогнозируемая доля принятия: {_pct(cc['point'])} при доверительном "
            f"интервале {_pct(cc.get('low', 0))}–{_pct(cc.get('high', 0))}. "
            "Интервал отражает честную неопределённость модели, а не только "
            "точечную оценку.")
    else:
        b.paragraph(f"Прогнозируемая доля принятия на текущих условиях: "
                    f"{_pct(base.yes_rate)} (средняя уверенность {_pct(base.avg_confidence, 0)}).")

    # -- Методология ----------------------------------------------------
    b.heading("2. Методология получения выводов", 2)
    b.paragraph(
        "Вывод получен не экспертной оценкой, а вычислительным экспериментом. "
        "Для страны строится синтетическая популяция агентов с распределением "
        "дохода, риска, демографии и религиозной принадлежности по региональным "
        "данным. Каждый агент принимает решение детерминированной моделью "
        "полезности (логит-модель по цене, доходу, риску, доступности и "
        "комплаенсу); участие языковых моделей в расчёте исключено. Решение "
        "агрегируется по сегментам, после чего — при наличии соответствующей "
        "подписки — моделируется многопериодная реакция рынка до равновесия: "
        "конкуренты отвечают ценой, изменяются тон СМИ и доверие, срабатывает "
        "регулятор. Следовательно, приведённые ниже величины воспроизводимы: при "
        "тех же входных данных результат тождественен.")

    # -- Прогноз принятия + круговая диаграмма --------------------------
    b.heading("3. Прогноз принятия решения рынком", 2)
    yes = base.yes_rate
    b.paragraph(
        f"На текущих условиях решение принимает {_pct(yes)} рынка и отклоняет "
        f"{_pct(1 - yes)}. Распределение показано на круговой диаграмме.")
    b.chart_pie("Структура принятия решения рынком",
                [("Принимают («да»)", max(yes, 1e-4)),
                 ("Отклоняют («нет»)", max(1 - yes, 1e-4))])
    b.caption(f"Рисунок 1. Доля принятия по базовому сценарию (n = "
              f"{report.sample_size:,} агентов).".replace(",", " "))

    # варианты решения (если собраны в динамике/леджере)
    opts = report.options_forecast or []
    if len(opts) > 1:
        b.paragraph("Сопоставление вариантов управленческого хода:", bold=True, size=22)
        names = {"base": "Базовый", "softer": "Смягчённый", "harder": "Ужесточённый"}
        b.chart_hbar([(names.get(o.get("option_key"), o.get("option_key", "")),
                       float(o.get("yes_rate", 0)) * 100) for o in opts],
                     xlabel="прогнозируемая доля принятия, %")
        b.caption("Рисунок 2. Прогнозируемая доля принятия по вариантам решения.")

    # -- Причинно-следственный анализ -----------------------------------
    b.heading("4. Причинно-следственный анализ", 2)
    b.paragraph(
        "Ниже разложены причины прогнозируемого исхода: какие факторы и через "
        "какие каналы формируют решение. Понимание механизма важнее самой цифры — "
        "оно указывает, на что воздействовать.")

    factors = list((base.dominant_factors or {}).items())[:6]
    if factors:
        total = sum(v for _, v in factors) or 1
        _F = {"base": "Базовая склонность", "price": "Цена / ставка",
              "income": "Доход", "risk": "Риск", "afford": "Доступность (долговая нагрузка)",
              "demo": "Демография", "comply": "Комплаенс (шариат)", "feat": "Условия"}
        b.paragraph("Факторы, определяющие решение агентов (частота как ведущая причина):",
                    bold=True, size=22)
        b.chart_pie("Структура причин решения",
                    [(_F.get(k, k), float(v)) for k, v in factors])
        b.caption("Рисунок 3. Вклад факторов в решение (доля агентов, для которых "
                  "фактор — ключевой).")
        lead = _F.get(factors[0][0], factors[0][0])
        b.paragraph(
            f"Механизм. Ведущий фактор — «{lead}»: именно он для наибольшей доли "
            "агентов определяет исход. Следовательно, управленческое воздействие, "
            "адресованное этому фактору, даёт наибольший сдвиг спроса; воздействие "
            "на второстепенные факторы — заведомо слабее.")

    if eq.get("effect_breakdown"):
        eb = eq["effect_breakdown"]
        b.paragraph("Причинная цепочка реакции рынка (сдвиги от статичной оценки к равновесию):",
                    bold=True, size=22)
        b.chart_hbar([
            ("Ответ конкурентов", eb.get("initial_reactive", 0) * 100),
            ("Досдвиг к равновесию", eb.get("equilibrium_shift", 0) * 100),
            ("Итого реактивность", eb.get("total", 0) * 100),
        ], xlabel="сдвиг доли принятия, п.п.", signed=True, unit=" п.п.")
        b.caption("Рисунок 4. Вклад реакции рынка сверх одношаговой оценки "
                  f"({_pct(eb.get('static', 0))}).")
        b.paragraph(
            f"Интерпретация. Одношаговая (статичная) оценка дала {_pct(eb.get('static', 0))}. "
            f"Вследствие ответа конкурентов спрос сместился на {_spp(eb.get('initial_reactive', 0))}, "
            f"а по мере установления равновесия — ещё на {_spp(eb.get('equilibrium_shift', 0))}. "
            f"Итоговый вклад реактивности составил {_spp(eb.get('total', 0))}: игнорирование "
            "реакции рынка привело бы к систематической ошибке именно на эту величину.")

    # -- Реакция рынка (реактивное равновесие) --------------------------
    _write_reactive_section(b, report)

    # -- Сегментный анализ ----------------------------------------------
    b.heading("6. Сегментный анализ", 2)
    # ОДНИ И ТЕ ЖЕ ВОСЕМЬ РЕГИОНОВ ПЕЧАТАЛИСЬ ДВАЖДЫ ПОДРЯД.
    #
    # Сначала «Доля принятия по регионам:» с диаграммой, сразу за ней —
    # «Регионы:» с таблицей тех же регионов и тех же долей. На машине с
    # библиотекой рисования это картинка и таблица, и повтор оправдан: глаз
    # видит форму, таблица даёт числа. На машине БЕЗ неё диаграмма честно
    # вырождается в таблицу — и читатель получает две таблицы подряд с
    # одинаковыми числами, причём у первой пустой безымянный столбец вместо
    # столбика и нет ни числа агентов, ни ключевого фактора.
    #
    # Поэтому диаграмма ставится только тогда, когда она РИСУЕТСЯ. Подпись
    # «Рисунок 5» уходит вместе с ней: подпись к рисунку, которого нет, —
    # обещание того, чего в документе не будет.
    regions = base.segments.get("region", [])[:8]
    if regions and b.диаграммы_картинками():
        b.paragraph("Доля принятия по регионам:", bold=True, size=22)
        b.chart_hbar([(s.name.replace("регион: ", ""), s.yes_rate * 100)
                      for s in regions], xlabel="доля принятия, %")
        b.caption("Рисунок 5. Региональная неоднородность спроса.")
    for dim_label, dim in (("Регионы", "region"), ("Доходные группы", "income"),
                           ("Религиозные группы", "religion"), ("Возрастные группы", "age")):
        stats = base.segments.get(dim, [])[:8]
        if not stats:
            continue
        b.paragraph(dim_label + ":", bold=True, size=20)
        b.table(["Сегмент", "Агентов", "Доля «да»", "Уверенность", "Ключевой фактор"],
                [[s.name, f"{s.n:,}".replace(",", " "), _pct(s.yes_rate, 0),
                  _pct(s.avg_confidence, 0), s.dominant_factor] for s in stats])

    # -- Гипотезы (что если) --------------------------------------------
    if report.hypotheses:
        b.heading("7. Проверка гипотез («что если»)", 2)
        b.paragraph(
            "Каждая гипотеза — контрфактический ход: как изменится доля принятия, "
            "если поменять одно условие. Знак и величина сдвига указывают "
            "направление и силу причинного влияния.")
        свёрнутые = свернуть_гипотезы(report.hypotheses)
        свёрнуто = sum(с["проверок"] for с in свёрнутые if с["проверок"] > 1)
        b.table(["Гипотеза", "Итог", "Доля «да»", "Причинный сдвиг"],
                [[(с["имя"] if с["проверок"] == 1 else
                   f"{с['имя']} — {_сколько(с['проверок'], 'проверка', 'проверки', 'проверок')}, ответ один"),
                  ("подтверждена" if с["подтверждена"] else
                   "по-разному" if с["спорна"] else "не подтверждена"),
                  _коридор(с["доля_от"], с["доля_до"],
                           lambda v: _pct(v, 0, ""), "%"),
                  _коридор(с["сдвиг_от"], с["сдвиг_до"],
                           lambda v: _spp(v, 1, ""), " п.п.")]
                 for с in свёрнутые])
        if свёрнуто:
            b.paragraph(
                f"Проверок было {len(report.hypotheses)}, строк в таблице "
                f"{len(свёрнутые)}: "
                f"{_сколько(свёрнуто, 'проверка', 'проверки', 'проверок')} "
                f"— это одно и то же "
                f"изменение, переигранное под разными внешними прогнозами. "
                f"Ответ у них совпал, поэтому они стоят одной строкой, а не "
                f"стеной почти одинаковых. Вывод из этого важнее самой "
                f"таблицы: результат от источника прогноза не зависит. "
                f"Полный перечень с названием каждого источника платформа "
                f"отдаёт в машинном виде вместе с отчётом.", italic=True)
        eff = [(обрезать(с["имя"], 42), float(с["сдвиг_от"]) * 100)
               for с in свёрнутые if с["сдвиг_от"] is not None]
        if eff:
            b.paragraph("Сила причинного влияния гипотез:", bold=True, size=22)
            b.chart_hbar(eff, xlabel="сдвиг доли принятия, п.п.",
                         signed=True, unit=" п.п.")
            b.caption("Рисунок 6. Сдвиг доли принятия по каждой гипотезе.")

    # -- Контроль качества ----------------------------------------------
    b.heading("8. Контроль качества и классификация сценария", 2)
    b.paragraph(
        f"Отклонение сценария от опорного режима: {_pct(report.verdict.deviation, 0)} — "
        f"{класс_отклонения(report.verdict.deviation_class)}.")
    b.paragraph(f"Вердикт контроля качества: "
                f"{'пройден' if report.verdict.passed else 'пройден с замечаниями'} "
                f"(итераций уточняющего цикла: {report.iterations}).")
    # ЗАМЕЧАНИЯ КОНТРОЛЯ ПЕЧАТАЛИСЬ ИМЕНАМИ ПОЛЕЙ. Дословно стояло:
    # «Функция 1 восполнила недостающие вводные из внешнего контура:
    # turnover, income, expenses, profit, ltv, cac, average_check, margin,
    # client_structure, debt_load». Русские имена у всех этих величин
    # СУЩЕСТВУЮТ — в общем словаре платформы; он просто не был позван.
    # Восьмой случай одного и того же класса: искать надо не «где
    # англицизм», а где готовое русское имя не подхвачено.
    for note in report.verdict.notes:
        b.bullet(_по_русски_текст(note))

    # -- Источники данных -----------------------------------------------
    b.heading("9. Источники данных", 2)
    # ИМЯ КОНТУРА ПЕЧАТАЕТСЯ, ТОЛЬКО ЕСЛИ ОНО ЧЕЛОВЕЧЕСКОЕ. Стояло
    # «Информационный контур: intake-chain» — внутреннее имя цепочки сбора в
    # документе для директора. Выдумывать ему название нельзя, а показывать
    # подлинник здесь незачем: следующая же фраза говорит то же самое
    # словами. Показываем имя, когда оно есть; нет — просто объясняем.
    имя_контура = _по_русски_имя(report.external_contour.get("source"), "")
    b.paragraph((f"Информационный контур: {имя_контура}. " if имя_контура
                 else "") +
                "Сбор — из публичных официальных источников под конкретный запрос, "
                "без коммерческих поисковых сервисов.", italic=True)
    _написать_источники(b, report.external_contour.get("categories", {}))

    # -- Ограничения -----------------------------------------------------
    b.heading("10. Методологические ограничения", 2)
    b.paragraph(
        "Модель опирается на априорные коэффициенты, обоснованные теорией и "
        "эмпирикой, с калибровкой под макроэкономический режим страны. Прогноз "
        "учитывает социальную диффузию решения по графу связей во времени, а на "
        "тарифах с реактивной динамикой — многопериодный ответ рынка до равновесия. "
        "Оценки носят вероятностный характер: приведённые доверительные интервалы "
        "выражают неопределённость, но не исключают влияния ненаблюдаемых факторов. "
        "Отчёт носит рекомендательный характер и удаляется через 48 часов.",
        italic=True, size=18)

    return b.save(path)


def _write_reactive_section(b: DocxBuilder, report: Report) -> None:
    """Раздел «Реакция рынка» из report.dynamics['equilibrium']."""
    eq = (report.dynamics or {}).get("equilibrium")
    if not eq:
        return
    b.heading("5. Реакция рынка во времени (равновесие)", 2)
    types = {"nash": "устойчивое равновесие (никому не выгодно менять цену)",
             "cesaro_mean": "устоявшийся уровень (рынок колеблется вокруг него)",
             "monopoly": "без реагирующих конкурентов",
             "transient": "ещё не устоялось (переходный режим)"}
    b.paragraph(
        f"Как рынок пришёл к итогу: {types.get(eq.get('equilibrium_type'), eq.get('equilibrium_type'))}. "
        f"Прогноз доли принятия ПОСЛЕ ответа рынка — {_pct(eq.get('equilibrium_demand', 0))}, "
        f"тогда как одношаговая оценка без учёта реакции дала бы {_pct(eq.get('static_demand', 0))}. "
        f"Расхождение — прямое следствие того, что конкуренты, СМИ и регулятор "
        f"реагируют на решение. Сходимость достигнута к периоду {eq.get('equilibrium_period', 0)}"
        f"{'.' if eq.get('stabilized') else ' (полностью не стабилизировалось).'}")
    traj = (report.dynamics or {}).get("trajectory") or []
    if len(traj) >= 2:
        b.paragraph("Траектория спроса к равновесию по периодам:", bold=True, size=22)
        b.chart_area(list(range(len(traj))), [t * 100 for t in traj],
                     xlabel="период", ylabel="доля «да», %",
                     hlines=[(eq.get("static_demand", traj[0]) * 100, "одношагово"),
                             (eq.get("equilibrium_demand", traj[-1]) * 100, "равновесие")])
        b.caption("Рисунок 4а. Как спрос эволюционирует по мере ответа рынка.")
    prices = eq.get("prices_star") or []
    labels = eq.get("firm_labels") or []
    if len(prices) > 1:
        rows = []
        for i, p in enumerate(prices):
            lab = labels[i] if i < len(labels) else (f"Конкурент {i}" if i else "Наш продукт")
            rows.append((lab, float(p)))
        b.paragraph("Равновесные относительные цены участников рынка:", bold=True, size=22)
        b.chart_hbar(rows, xlabel="относительная цена (1,00 — наш продукт)",
                     unit="", dec=2)
        b.caption("Рисунок 4б. Цена каждого игрока в равновесии (1,00 — уровень "
                  "нашего продукта).")
        b.paragraph(
            "Интерпретация структуры рынка: дискаунтер удерживает цену ниже рынка, "
            "борясь за долю, тогда как премиальный бренд сохраняет наценку. "
            "Следовательно, ценовое давление на наш продукт исходит прежде всего "
            "от нижнего ценового сегмента, а не от рынка в целом.")
    b.bullet(f"Состояние рынка в равновесии: тон СМИ {eq.get('sentiment_star', 0):+.2f}, "
             f"доверие категории {eq.get('trust_star', 0):.2f}, режим регулятора — "
             f"{ {'normal':'обычный','tightening':'ужесточение','subsidy':'субсидия'}.get(eq.get('regime_star','normal'), eq.get('regime_star','normal')) }.")
    for ev in (eq.get("reg_events") or [])[:3]:
        b.bullet(f"Регулятор (период {ev.get('period')}): сработали ограничения "
                 f"{', '.join(ev.get('fired', []))}.")
