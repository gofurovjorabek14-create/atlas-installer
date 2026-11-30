# -*- coding: utf-8 -*-
"""Приём любого формата: один вход для сотен программ, старых и новых.

ЗАЧЕМ. У клиента данные лежат в том, что выдают его программы: старая 1С 7.7 и
FoxPro пишут DBF, АБС выгружает XML и DBF, бухгалтерия — XLS девяностых и
ODS, сайт «экспортирует в Excel» HTML-таблицу с расширением .xls, приложения
держат SQLite, интеграции шлют NDJSON, а старые отчёты — текст с колонками
фиксированной ширины в кодировке DOS. До этого модуля платформа искала и
читала только csv/tsv/json/xlsx: всё остальное для неё не существовало.

УСТРОЙСТВО. Опознание — ПО СИГНАТУРЕ БАЙТОВ, а не по расширению: «.xls» с сайта
на деле HTML, «.csv» из архиватора — zip, «.dat» из АБС — DBF. Каждый формат
превращается в один и тот же поток строк-словарей, который дальше идёт в
обычный приём (`integrations`), где автосопоставитель находит номер договора,
остаток и просрочку. Читатели — на стандартной библиотеке: у клиента нет и
не будет pandas, а установщик должен пролезать в Телеграм.

ЧЕСТНЫЕ ГРАНИЦЫ, названные прямо, а не спрятанные:
  * двоичный XLS (BIFF) и Access (MDB/ACCDB) читаются ТОЛЬКО через
    установленный на машине Excel/драйвер Access; без них — отказ с
    подсказкой «сохраните как .xlsx/.csv», а не молчание;
  * поле-заметка DBF (тип M) хранится в отдельном файле и не читается —
    в строке оно пустое, и это сказано;
  * документы (docx/pdf/txt без таблицы) — не таблицы: их читает контур
    документов (`atlas_core/чтение_документов.py`), здесь они не подменяются
    строками из воздуха;
  * сканы и картинки текста не содержат — отказ.

Кодировка НЕ НАЗНАЧАЕТСЯ, а определяется: DBF старых программ — cp866 (DOS),
выгрузки 1С — cp1251, новые — UTF-8. Выбирается та, при которой текст
получается русским (доля букв и знаков против мусора), — а не первая, что
не упала.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import struct
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET

#: Расширения, которые обход папок теперь считает данными. Порядок не важен;
#: важно, что каждое из них здесь либо читается, либо получает честный отказ.
РАСШИРЕНИЯ_ТАБЛИЦ: Tuple[str, ...] = (
    ".csv", ".tsv", ".json", ".ndjson", ".xlsx", ".xlsm", ".xls", ".ods",
    ".dbf", ".sqlite", ".sqlite3", ".db", ".xml", ".html", ".htm", ".txt",
    ".dat", ".mdb", ".accdb", ".zip",
)

_ГОЛОВА = 256 * 1024
_МАКС_СТРОК_БЕЗ_ПРЕДЕЛА = 0


# --------------------------------------------------------------------------
# Опознание по сигнатуре
# --------------------------------------------------------------------------

def опознать(path: str) -> Dict[str, Any]:
    """Формат файла по первым байтам; расширение — только подсказка.

    Возвращает формат, чем опознан (сигнатура или расширение), читается ли
    здесь и почему нет, если нет.
    """
    p = Path(path)
    расширение = p.suffix.lower()
    try:
        with open(path, "rb") as f:
            голова = f.read(4096)
    except OSError as e:
        return {"формат": "недоступен", "как": "ошибка", "читается": False,
                "почему": f"файл не открывается: {type(e).__name__}"}
    if not голова:
        return {"формат": "пусто", "как": "сигнатура", "читается": False,
                "почему": "файл пустой"}

    def _ответ(формат: str, как: str = "сигнатура", читается: bool = True,
               почему: str = "") -> Dict[str, Any]:
        return {"формат": формат, "как": как, "читается": читается,
                "почему": почему, "расширение": расширение}

    if голова.startswith(b"SQLite format 3\x00"):
        return _ответ("sqlite")
    if голова.startswith(b"PK\x03\x04"):
        return _по_содержимому_zip(path, _ответ)
    if голова.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        # Составной документ OLE: старый Excel, Word или база Access.
        if расширение in (".doc",):
            return _ответ("doc", читается=False,
                          почему="документ Word, не таблица — читается контуром документов")
        return _ответ("xls", читается=_есть_excel(),
                      почему="" if _есть_excel() else
                      "старый двоичный Excel читается только через установленный "
                      "Excel; сохраните файл как .xlsx или .csv")
    if голова[:20].find(b"Standard Jet DB") >= 0 or голова[:20].find(b"Standard ACE DB") >= 0:
        return _ответ("mdb", читается=_есть_access(),
                      почему="" if _есть_access() else
                      "база Access читается только через установленный драйвер "
                      "Access; выгрузите таблицы в .csv или .xlsx")
    if голова.startswith(b"%PDF"):
        return _ответ("pdf", читается=False,
                      почему="документ, не таблица — читается контуром документов")
    if _похоже_на_dbf(голова):
        return _ответ("dbf")
    текст = _раскодировать(голова)
    низ = текст.lstrip().lower()
    if низ.startswith("<?xml") or низ.startswith("<"):
        if "<html" in низ[:2000] or "<table" in низ[:2000] or "<!doctype html" in низ[:200]:
            return _ответ("html")
        return _ответ("xml")
    if низ.startswith("{") or низ.startswith("["):
        return _ответ("ndjson" if "\n{" in текст[:4000] and низ.startswith("{") else "json")
    if расширение in (".csv", ".tsv"):
        return _ответ("csv", как="расширение")
    if _есть_разделитель(текст):
        return _ответ("csv")
    if _похоже_на_фиксированную_ширину(текст):
        return _ответ("текст_фикс")
    if расширение in (".txt", ".dat"):
        return _ответ("текст", читается=False,
                      почему="текст без табличной структуры — колонок не найдено")
    return _ответ("неизвестно", читается=False,
                  почему=f"формат не опознан ни по байтам, ни по расширению «{расширение}»")


def _по_содержимому_zip(path: str, _ответ) -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as z:
            имена = set(z.namelist())
    except zipfile.BadZipFile:
        return _ответ("zip", читается=False, почему="архив повреждён")
    if "xl/workbook.xml" in имена:
        return _ответ("xlsx")
    if "content.xml" in имена and "mimetype" in имена:
        return _ответ("ods")
    if "word/document.xml" in имена:
        return _ответ("docx", читается=False,
                      почему="документ Word, не таблица — читается контуром документов")
    return _ответ("zip")


def _похоже_на_dbf(голова: bytes) -> bool:
    """DBF: байт версии, число записей, длина заголовка, длина записи — и
    заголовок делится на 32 с остатком 1 (терминатор 0x0D)."""
    if len(голова) < 32:
        return False
    версия = голова[0]
    if версия not in (0x02, 0x03, 0x04, 0x05, 0x30, 0x31, 0x32, 0x43, 0x63,
                      0x83, 0x8B, 0x8E, 0xCB, 0xE5, 0xF5, 0xFB):
        return False
    записей, длина_заголовка, длина_записи = struct.unpack_from("<IHH", голова, 4)
    if длина_заголовка < 33 or длина_записи < 1:
        return False
    if (длина_заголовка - 1) % 32 != 0 and (длина_заголовка - 1 - 263) % 32 != 0:
        return False
    return True


# --------------------------------------------------------------------------
# Кодировка: определяется по тексту, а не назначается
# --------------------------------------------------------------------------

_КИРИЛЛИЦА = re.compile(r"[А-Яа-яЁё]")
#: Псевдографика и знак замены — то, во что превращается cp866 при чтении как
#: cp1251 и наоборот; по их доле и выбирается кодировка.
_МУСОР = re.compile(r"[■□▒░▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀�]")


def _счёт_читаемости(текст: str) -> float:
    """Чем больше русских букв, цифр и обычных знаков и чем меньше
    псевдографики и «�», тем читаемее. Кодировка выбирается по этому счёту."""
    if not текст:
        return 0.0
    хорошие = sum(1 for ч in текст if ч.isalnum() or ч in " .,;:-_()/%№«»\"'\n\t\r")
    кириллица = len(_КИРИЛЛИЦА.findall(текст))
    мусор = len(_МУСОР.findall(текст))
    # Верхний регистр подряд («ФИЛИАЛ ВЫДАЧА») — норма для DOS-выгрузок;
    # штрафуем только мусор и нечитаемые символы.
    return (хорошие + 0.5 * кириллица - 3.0 * мусор) / max(1, len(текст))


def лучшая_кодировка(сырьё: bytes, кандидаты: Sequence[str] = ("utf-8", "cp1251", "cp866")) -> str:
    """Кодировка, при которой текст читаем. UTF-8 берётся, если байты ему
    подчиняются строго (ложных срабатываний у него нет); между cp1251 и
    cp866 выбирает счёт читаемости — у DBF старых программ и текстов DOS это
    cp866, и «ФИЛИАЛ» в cp1251 читался бы как «ЊђЋђЌЂ»."""
    if сырьё[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    for срез in range(0, 4):
        try:
            сырьё[:len(сырьё) - срез].decode("utf-8")
            return "utf-8"
        except UnicodeDecodeError:
            continue
    лучший, лучший_счёт = "cp1251", float("-inf")
    for к in кандидаты:
        if к == "utf-8":
            continue
        try:
            т = сырьё.decode(к)
        except UnicodeDecodeError:
            continue
        с = _счёт_читаемости(т[:4000])
        if с > лучший_счёт:
            лучший, лучший_счёт = к, с
    return лучший


def _раскодировать(сырьё: bytes) -> str:
    к = лучшая_кодировка(сырьё)
    return сырьё.decode(к, "replace")


# --------------------------------------------------------------------------
# Читатели: каждый отдаёт строки-словари, ленивым потоком
# --------------------------------------------------------------------------

#: Форматы, которые читаются ТОЛЬКО ВНЕШНЕЙ ПРОГРАММОЙ (Excel, драйвер Access).
#: На фоновом осмотре они не открываются: осмотр домашней папки владельца
#: с семнадцатью старыми .xls в «Загрузках» поднимал Excel семнадцать раз и
#: мигал окном PowerShell при каждом — «терминал сам включается и
#: выключается». Внешняя программа зовётся один раз, когда файл подключают.
_ЧЕРЕЗ_ВНЕШНЮЮ = ("xls", "mdb")

#: Сколько байт текста читается при ОСМОТРЕ (выборка строк): журнал на
#: полгигабайта в .txt не имеет права класть обход ради восьмидесяти строк.
_ПРЕДЕЛ_ОСМОТРА = 2 * 1024 * 1024
#: Архив крупнее этого при осмотре не распаковывается вовсе.
_ПРЕДЕЛ_АРХИВА_ОСМОТР = 50 * 1024 * 1024


def строки(path: str, max_rows: int = 0, *, внешние_программы: bool = True
           ) -> Iterator[Dict[str, Any]]:
    """Строки файла любого поддерживаемого формата. Неподдерживаемый —
    `ValueError` с причиной словами (её и покажет экран).

    ``max_rows`` > 0 — это осмотр: текстовые форматы читаются по началу файла,
    большие архивы не распаковываются. ``внешние_программы=False`` — Excel и
    Access не зовутся, файл откладывается до подключения.
    """
    о = опознать(path)
    if not о.get("читается"):
        raise ValueError(о.get("почему") or f"формат {о.get('почему')} не читается")
    формат = о["формат"]
    if формат in _ЧЕРЕЗ_ВНЕШНЮЮ and not внешние_программы:
        raise ValueError({"xls": "старый двоичный Excel: откроется через Excel при "
                                 "подключении файла, при осмотре не читается",
                          "mdb": "база Access: откроется через драйвер Access при "
                                 "подключении, при осмотре не читается"}[формат])
    предел = _ПРЕДЕЛ_ОСМОТРА if max_rows and max_rows > 0 else None
    if формат == "zip" and предел and os.path.getsize(path) > _ПРЕДЕЛ_АРХИВА_ОСМОТР:
        raise ValueError("архив крупнее 50 МБ при осмотре не распаковывается — "
                         "подключите его явно")
    читатель = {
        "dbf": _строки_dbf, "sqlite": _строки_sqlite, "xml": _строки_xml,
        "ods": _строки_ods, "html": _строки_html, "csv": _строки_csv,
        "текст_фикс": _строки_фикс, "json": _строки_json, "ndjson": _строки_ndjson,
        "xlsx": _строки_xlsx, "zip": _строки_zip, "xls": _строки_xls,
        "mdb": _строки_mdb,
    }.get(формат)
    if читатель is None:
        raise ValueError(f"для формата {формат} читателя нет")
    поток = (читатель(path, предел) if формат in ("csv", "текст_фикс", "html", "xml", "json")
             else читатель(path))
    n = 0
    for строка in поток:
        yield строка
        n += 1
        if max_rows and n >= max_rows:
            return


def _прочитать(path: str, предел: Optional[int]) -> bytes:
    """Файл целиком или его начало (осмотр), обрезанное по границе строки."""
    with open(path, "rb") as f:
        сырьё = f.read(предел) if предел else f.read()
    if предел and len(сырьё) >= предел and b"\n" in сырьё:
        сырьё = сырьё[:сырьё.rindex(b"\n")]
    return сырьё


# ── DBF (dBase III/IV, FoxPro, Clipper) ──────────────────────────────────────

_DBF_КОДОВЫЕ = {0x01: "cp437", 0x02: "cp850", 0x64: "cp852", 0x65: "cp866",
                0x66: "cp865", 0x67: "cp861", 0xC8: "cp1250", 0xC9: "cp1251",
                0x03: "cp1252", 0x57: "cp1252"}


def _строки_dbf(path: str) -> Iterator[Dict[str, Any]]:
    with open(path, "rb") as f:
        заголовок = f.read(32)
        версия = заголовок[0]
        записей, длина_заголовка, длина_записи = struct.unpack_from("<IHH", заголовок, 4)
        ldid = заголовок[29]
        описатели = f.read(длина_заголовка - 32)
        поля: List[Tuple[str, str, int, int]] = []
        сырые_имена: List[bytes] = []
        i = 0
        while i + 32 <= len(описатели) and описатели[i] != 0x0D:
            оп = описатели[i:i + 32]
            имя_сырое = оп[:11].split(b"\x00", 1)[0]
            тип = chr(оп[11])
            длина = оп[16]
            дробных = оп[17]
            сырые_имена.append(имя_сырое)
            поля.append((имя_сырое.decode("ascii", "replace"), тип, длина, дробных))
            i += 32
        # Кодировка: по байту языка, если он известен, иначе — по читаемости
        # первых записей (имена полей у DBF часто латиницей, по ним не судить).
        кодировка = _DBF_КОДОВЫЕ.get(ldid)
        f.seek(длина_заголовка)
        проба = f.read(min(длина_записи * 50, 64 * 1024))
        if кодировка is None:
            кодировка = лучшая_кодировка(проба, ("cp866", "cp1251"))
        # Имена полей: латиница у большинства программ, но 1С 7.7 и Clipper
        # пишут и русские — они в той же кодировке, что и данные.
        поля = [((с.decode(кодировка, "replace") if any(b > 127 for b in с)
                  else с.decode("ascii", "replace")).strip(), тип, длина, дробных)
                for (_, тип, длина, дробных), с in zip(поля, сырые_имена)]
        f.seek(длина_заголовка)
        for _ in range(записей):
            запись = f.read(длина_записи)
            if len(запись) < длина_записи:
                break
            if запись[:1] == b"*":
                continue                      # помечена удалённой
            строка: Dict[str, Any] = {}
            смещение = 1
            for имя, тип, длина, дробных in поля:
                кусок = запись[смещение:смещение + длина]
                смещение += длина
                строка[имя] = _значение_dbf(тип, кусок, дробных, кодировка)
            yield строка


def _значение_dbf(тип: str, кусок: bytes, дробных: int, кодировка: str) -> Any:
    if тип in ("C", "V"):
        return кусок.decode(кодировка, "replace").rstrip("\x00 ").strip()
    if тип in ("N", "F"):
        т = кусок.decode("ascii", "replace").strip().replace(",", ".")
        if not т.strip("* "):
            return None
        try:
            return float(т) if ("." in т or дробных) else int(т)
        except ValueError:
            return None
    if тип == "D":
        т = кусок.decode("ascii", "replace").strip()
        return f"{т[:4]}-{т[4:6]}-{т[6:8]}" if len(т) == 8 and т.isdigit() else None
    if тип == "L":
        ч = кусок[:1].decode("ascii", "replace").upper()
        return True if ч in ("T", "Y") else False if ч in ("F", "N") else None
    if тип == "I" and len(кусок) == 4:
        return struct.unpack("<i", кусок)[0]
    if тип == "Y" and len(кусок) == 8:
        return struct.unpack("<q", кусок)[0] / 10000.0
    if тип == "B" and len(кусок) == 8:
        return struct.unpack("<d", кусок)[0]
    if тип == "T" and len(кусок) == 8:
        день, мс = struct.unpack("<ii", кусок)
        return _юлианский_в_iso(день) if день else None
    if тип == "M":
        return ""                             # заметка в отдельном файле — не читается
    return кусок.decode(кодировка, "replace").strip()


def _юлианский_в_iso(день: int) -> Optional[str]:
    import datetime as _dt
    try:
        return (_dt.date(1, 1, 1) + _dt.timedelta(days=день - 1721426)).isoformat()
    except (OverflowError, ValueError):
        return None


# ── SQLite ───────────────────────────────────────────────────────────────────

def _строки_sqlite(path: str) -> Iterator[Dict[str, Any]]:
    """Все таблицы базы одним потоком; имя таблицы — в поле «таблица», чтобы
    приём мог развести их, а группировка по форме — отличить."""
    соединение = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        курсор = соединение.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        таблицы = [r[0] for r in курсор.fetchall()]
        for таблица in таблицы:
            к = соединение.execute(f'SELECT * FROM "{таблица.replace(chr(34), chr(34) * 2)}"')
            колонки = [d[0] for d in к.description]
            for r in к:
                строка = dict(zip(колонки, r))
                строка["таблица"] = таблица
                yield строка
    finally:
        соединение.close()


# ── XML (обмен 1С, выгрузки АБС, любой повторяющийся элемент) ───────────────

def _локальное(тег: str) -> str:
    return тег.rsplit("}", 1)[-1]


def _строки_xml(path: str, предел: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    """Строка — самый частый повторяющийся элемент с полями (дети и атрибуты).
    Вложенные дети раскладываются точкой («Контрагент.ИНН»), глубже двух
    уровней — текстом целиком. XML не режется по байтам (обрезанный документ
    не разбирается), поэтому при осмотре большой файл честно откладывается."""
    if предел and os.path.getsize(path) > 32 * предел:
        raise ValueError("XML крупнее 64 МБ при осмотре не разбирается — "
                         "подключите файл явно")
    with open(path, "rb") as f:
        сырьё = f.read()
    try:
        корень = ET.fromstring(сырьё)
    except ET.ParseError:
        # Кодировка в шапке может врать; перекодируем по читаемости.
        текст = _раскодировать(сырьё)
        текст = re.sub(r"^<\?xml[^>]*\?>", "", текст.lstrip())
        корень = ET.fromstring(текст)
    счёт: Dict[str, int] = {}
    for эл in корень.iter():
        if len(эл) or эл.attrib:
            счёт[_локальное(эл.tag)] = счёт.get(_локальное(эл.tag), 0) + 1
    # Кандидат — частый элемент, у которого есть хоть одно поле; корень и
    # обёртки (одно вхождение) не годятся.
    кандидаты = [(n, т) for т, n in счёт.items() if n >= 2 and т != _локальное(корень.tag)]
    if not кандидаты:
        return
    кандидаты.sort(key=lambda п: (-п[0], п[1]))
    тег = кандидаты[0][1]
    for эл in корень.iter():
        if _локальное(эл.tag) != тег:
            continue
        строка: Dict[str, Any] = {}
        for к, v in эл.attrib.items():
            строка[_локальное(к)] = v
        for дитя in эл:
            имя = _локальное(дитя.tag)
            if len(дитя):
                for внук in дитя:
                    if not len(внук):
                        строка[f"{имя}.{_локальное(внук.tag)}"] = (внук.text or "").strip()
                if not any(len(в) == 0 for в in дитя):
                    строка[имя] = "".join(дитя.itertext()).strip()
            else:
                строка[имя] = (дитя.text or "").strip()
        if строка:
            yield строка


# ── ODS (OpenDocument, LibreOffice) ─────────────────────────────────────────

_NS_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_NS_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_NS_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def _строки_ods(path: str) -> Iterator[Dict[str, Any]]:
    with zipfile.ZipFile(path) as z:
        корень = ET.fromstring(z.read("content.xml"))
    for таблица in корень.iter(_NS_TABLE + "table"):
        сырые: List[List[str]] = []
        for ряд in таблица.iter(_NS_TABLE + "table-row"):
            повтор_ряда = int(ряд.get(_NS_TABLE + "number-rows-repeated") or 1)
            ячейки: List[str] = []
            for яч in ряд:
                if яч.tag not in (_NS_TABLE + "table-cell", _NS_TABLE + "covered-table-cell"):
                    continue
                повтор = int(яч.get(_NS_TABLE + "number-columns-repeated") or 1)
                тип = яч.get(_NS_OFFICE + "value-type")
                if тип in ("float", "percentage", "currency"):
                    з = яч.get(_NS_OFFICE + "value") or ""
                elif тип == "date":
                    з = яч.get(_NS_OFFICE + "date-value") or ""
                elif тип == "boolean":
                    з = яч.get(_NS_OFFICE + "boolean-value") or ""
                else:
                    з = " ".join("".join(п.itertext()) for п in яч.iter(_NS_TEXT + "p")).strip()
                ячейки.extend([з] * min(повтор, 1024))
            while ячейки and ячейки[-1] == "":
                ячейки.pop()
            if any(ячейки):
                for _ in range(min(повтор_ряда, 1024)):
                    сырые.append(list(ячейки))
        yield from _таблица_в_строки(сырые)


def _таблица_в_строки(сырые: List[List[str]]) -> Iterator[Dict[str, Any]]:
    """Список рядов → строки-словари; заголовок выбирается тем же правилом,
    что у XLSX (шапка со слоганом и пустая строка сверху — обычное дело)."""
    if not сырые:
        return
    from .local_discovery import _pick_header
    hi = _pick_header(сырые)
    шапка = [str(c).strip() or f"col{i}" for i, c in enumerate(сырые[hi])]
    for ряд in сырые[hi + 1:]:
        if not any(str(c).strip() for c in ряд):
            continue
        yield {шапка[i]: (ряд[i] if i < len(ряд) else "") for i in range(len(шапка))}


# ── HTML-таблицы («экспорт в Excel» с сайтов, отчёты браузером) ─────────────

class _Таблицы(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.таблицы: List[List[List[str]]] = []
        self._ряд: Optional[List[str]] = None
        self._ячейка: Optional[List[str]] = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.таблицы.append([])
        elif tag == "tr" and self.таблицы:
            self._ряд = []
        elif tag in ("td", "th") and self._ряд is not None:
            self._ячейка = []
        elif tag == "br" and self._ячейка is not None:
            self._ячейка.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._ряд is not None and self._ячейка is not None:
            self._ряд.append(re.sub(r"\s+", " ", "".join(self._ячейка)).strip())
            self._ячейка = None
        elif tag == "tr" and self.таблицы and self._ряд is not None:
            if any(self._ряд):
                self.таблицы[-1].append(self._ряд)
            self._ряд = None

    def handle_data(self, data):
        if self._ячейка is not None:
            self._ячейка.append(data)


def _строки_html(path: str, предел: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    текст = _раскодировать(_прочитать(path, предел))
    р = _Таблицы()
    р.feed(текст)
    if not р.таблицы:
        return
    # Самая большая таблица — данные; мелкие — оформление страницы.
    таблица = max(р.таблицы, key=lambda т: sum(len(ряд) for ряд in т))
    yield from _таблица_в_строки(таблица)


# ── CSV / текст с разделителем ───────────────────────────────────────────────

_РАЗДЕЛИТЕЛИ = ",;\t|"


def _есть_разделитель(текст: str) -> bool:
    строки_ = [с for с in текст.splitlines()[:30] if с.strip()]
    if len(строки_) < 2:
        return False
    for р in _РАЗДЕЛИТЕЛИ:
        счёты = [с.count(р) for с in строки_]
        if min(счёты) >= 1 and max(счёты) - min(счёты) <= 2:
            return True
    return False


def _строки_csv(path: str, предел: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    текст = _раскодировать(_прочитать(path, предел))
    if not текст.strip():
        return
    try:
        диалект = csv.Sniffer().sniff(текст[:8192], delimiters=_РАЗДЕЛИТЕЛИ)
        разделитель = диалект.delimiter
    except Exception:                                        # noqa: BLE001
        первая = текст.splitlines()[0]
        разделитель = max(_РАЗДЕЛИТЕЛИ, key=первая.count)
    сырые = [ряд for ряд in csv.reader(io.StringIO(текст), delimiter=разделитель)
             if any(c.strip() for c in ряд)]
    yield from _таблица_в_строки(сырые)


# ── Текст с колонками фиксированной ширины (старые отчёты, DOS) ─────────────

def _похоже_на_фиксированную_ширину(текст: str) -> bool:
    return _границы_колонок(текст.splitlines()) is not None


def _границы_колонок(строки_: Sequence[str]) -> Optional[List[int]]:
    """Границы — позиции, где во ВСЕХ непустых строках стоит пробел, а
    слева и справа от полосы пробелов есть текст. Меньше двух колонок —
    не таблица."""
    строки_ = [с.rstrip("\r\n") for с in строки_ if с.strip()][:200]
    if len(строки_) < 3:
        return None
    ширина = max(len(с) for с in строки_)
    if ширина < 8:
        return None
    пробел_всюду = [all(len(с) <= i or с[i] == " " for с in строки_) for i in range(ширина)]
    границы: List[int] = []
    i = 0
    while i < ширина:
        if пробел_всюду[i]:
            j = i
            while j < ширина and пробел_всюду[j]:
                j += 1
            if 0 < i and j < ширина:
                границы.append(j)
            i = j
        else:
            i += 1
    if len(границы) < 1:
        return None
    # Колонок хотя бы две, и они не пустые у большинства строк.
    return границы


def _строки_фикс(path: str, предел: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    текст = _раскодировать(_прочитать(path, предел))
    строки_ = [с.rstrip("\r\n") for с in текст.splitlines() if с.strip()]
    границы = _границы_колонок(строки_)
    if not границы:
        return
    края = [0] + границы + [10 ** 9]
    сырые = [[с[края[k]:края[k + 1]].strip() for k in range(len(края) - 1)] for с in строки_]
    # Линейки «-----» под шапкой — оформление, не данные.
    сырые = [р for р in сырые if not all(re.fullmatch(r"[-=_+|]*", c) for c in р)]
    yield from _таблица_в_строки(сырые)


# ── JSON / NDJSON ────────────────────────────────────────────────────────────

def _строки_json(path: str, предел: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    if предел and os.path.getsize(path) > 32 * предел:
        raise ValueError("JSON крупнее 64 МБ при осмотре не разбирается — "
                         "подключите файл явно")
    with open(path, "rb") as f:
        данные = json.loads(_раскодировать(f.read()))
    if isinstance(данные, dict):
        for ключ in ("records", "data", "rows", "items", "результат", "записи"):
            if isinstance(данные.get(ключ), list):
                данные = данные[ключ]
                break
        else:
            данные = [данные]
    for з in данные:
        if isinstance(з, dict):
            yield _плоско(з)


def _строки_ndjson(path: str) -> Iterator[Dict[str, Any]]:
    with open(path, "rb") as f:
        for сырая in f:
            сырая = сырая.strip()
            if not сырая:
                continue
            try:
                з = json.loads(_раскодировать(сырая))
            except ValueError:
                continue
            if isinstance(з, dict):
                yield _плоско(з)


def _плоско(з: Dict[str, Any], префикс: str = "") -> Dict[str, Any]:
    итог: Dict[str, Any] = {}
    for к, v in з.items():
        имя = f"{префикс}{к}"
        if isinstance(v, dict) and not префикс:
            итог.update(_плоско(v, f"{имя}."))
        elif isinstance(v, (list, dict)):
            итог[имя] = json.dumps(v, ensure_ascii=False)
        else:
            итог[имя] = v
    return итог


# ── XLSX — тем же потоком, что и везде ───────────────────────────────────────

def _строки_xlsx(path: str) -> Iterator[Dict[str, Any]]:
    from .local_discovery import поток_xlsx
    for _лист, строка in поток_xlsx(path):
        yield строка


# ── ZIP: читаем то, что внутри ───────────────────────────────────────────────

def _строки_zip(path: str) -> Iterator[Dict[str, Any]]:
    """Члены архива с табличным содержимым — подряд, с полем «файл_в_архиве».
    Один уровень: архив в архиве — уже не выгрузка, а склад."""
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as врем:
        for член in z.infolist():
            if член.is_dir() or член.file_size == 0:
                continue
            if Path(член.filename).suffix.lower() not in РАСШИРЕНИЯ_ТАБЛИЦ or \
                    член.filename.lower().endswith(".zip"):
                continue
            if член.file_size > 200 * 1024 * 1024:
                continue                      # такое из архива не читают — подключают
            цель = Path(врем) / Path(член.filename).name
            with z.open(член) as ист, open(цель, "wb") as вых:
                вых.write(ист.read())
            try:
                for строка in строки(str(цель), внешние_программы=False):
                    строка["файл_в_архиве"] = член.filename
                    yield строка
            except ValueError:
                continue


# ── XLS и Access: только через установленные программы ──────────────────────

def _есть_excel() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Excel.Application"):
            return True
    except OSError:
        return False


def _есть_access() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Microsoft.ACE.OLEDB.12.0"):
            return True
    except OSError:
        return False


def _powershell(скрипт: str, таймаут: int = 180) -> str:
    import subprocess
    from .подпроцесс import без_окна
    итог = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", _команда_utf16(скрипт)],
        capture_output=True, timeout=таймаут, **без_окна())
    if итог.returncode != 0:
        raise ValueError("внешняя программа не отработала: "
                         + итог.stderr.decode("utf-8", "replace")[:300])
    return итог.stdout.decode("utf-8", "replace")


def _команда_utf16(скрипт: str) -> str:
    import base64
    return base64.b64encode(скрипт.encode("utf-16-le")).decode("ascii")


def _строки_xls(path: str) -> Iterator[Dict[str, Any]]:
    """Старый Excel → .xlsx через сам Excel (он есть у бухгалтерии), дальше
    обычный поток. Без Excel сюда не попадаем: `опознать` отказывает раньше."""
    with tempfile.TemporaryDirectory() as врем:
        цель = Path(врем) / (Path(path).stem + ".xlsx")
        скрипт = (
            "$x = New-Object -ComObject Excel.Application; $x.Visible = $false; "
            "$x.DisplayAlerts = $false; "
            f"$w = $x.Workbooks.Open('{str(Path(path).resolve())}', $null, $true); "
            f"$w.SaveAs('{str(цель)}', 51); $w.Close($false); $x.Quit()")
        _powershell(скрипт)
        yield from _строки_xlsx(str(цель))


def _строки_mdb(path: str) -> Iterator[Dict[str, Any]]:
    """Access → CSV по таблицам через драйвер ACE, дальше обычный CSV-поток."""
    with tempfile.TemporaryDirectory() as врем:
        скрипт = (
            "$c = New-Object System.Data.OleDb.OleDbConnection("
            f"'Provider=Microsoft.ACE.OLEDB.12.0;Data Source={str(Path(path).resolve())};'); "
            "$c.Open(); $t = $c.GetSchema('Tables') | Where-Object { $_.TABLE_TYPE -eq 'TABLE' }; "
            "foreach ($r in $t) { $n = $r.TABLE_NAME; "
            "$a = New-Object System.Data.OleDb.OleDbDataAdapter(\"SELECT * FROM [$n]\", $c); "
            "$d = New-Object System.Data.DataTable; [void]$a.Fill($d); "
            f"$d | Export-Csv -Path (Join-Path '{врем}' ($n + '.csv')) -NoTypeInformation -Encoding UTF8 }}; "
            "$c.Close()")
        _powershell(скрипт)
        for файл in sorted(Path(врем).glob("*.csv")):
            for строка in _строки_csv(str(файл)):
                строка["таблица"] = файл.stem
                yield строка


__all__ = ["опознать", "строки", "лучшая_кодировка", "РАСШИРЕНИЯ_ТАБЛИЦ"]
