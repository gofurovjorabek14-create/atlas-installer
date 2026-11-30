# -*- coding: utf-8 -*-
"""Обход локальных файлов клиента для авто-предложения биндингов интеграций.

Клиент говорит «вот папка, где лежат наши данные» (сотни тысяч разрозненных,
несистематизированных файлов — вручную не промаппить), а не размечает каждый
файл вручную. Этот модуль обходит дерево папок, для каждого поддерживаемого
файла берёт сэмпл строк и отдаёт его в уже существующий
``iki.integrations.autobind.infer_binding`` — тот же авто-маппинг полей и
честная приватность по умолчанию (неопознанные поля не берутся), что и у
любого другого источника.

Ключевой инвариант не меняется и здесь: ``infer_binding()`` возвращает биндинг
с ``consent.granted=False`` — обход ТОЛЬКО предлагает, ничего не начинает
приниматься в леджер, пока клиент явно не подтвердит биндинг (тот же гейт
согласия, что у REST/SQL/др. источников). «Полегче покопаться» — это про
УДОБСТВО обнаружения формы данных, не про снятие согласия.

Только ЛОКАЛЬНО: обходится папка, которую указал клиент (не весь диск,
не системные каталоги) — это выбор клиента, куда смотреть, не автоматическое
сканирование всей машины."""

from __future__ import annotations

import datetime
import json
import io
import os
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache as _lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .integrations.autobind import infer_binding

#: расширения, которые умеем разбирать в строки -- CSV/TSV/JSON (уже
#: поддержаны FileConnector, delimiter sniffing сам отличит запятую/точку с
#: запятой/таб) + XLSX (минимальный stdlib-парсер ниже, без openpyxl/pandas --
#: платформа принципиально без внешних зависимостей в ядре)
#: РАСШИРЕНИЯ — ИЗ ОДНОГО МЕСТА. До 05.09.2026 обход искал только csv/tsv/
#: json/xlsx, и выгрузки старой 1С (DBF), АБС (XML, DBF), LibreOffice (ODS),
#: сайтов («экспорт в Excel» — HTML под именем .xls), приложений (SQLite) для
#: платформы не существовали. Список живёт в `iki/приём_любого.py` рядом с
#: читателями: расширение без читателя — обещание, а не поддержка.
from .приём_любого import РАСШИРЕНИЯ_ТАБЛИЦ as DEFAULT_EXTENSIONS  # noqa: E402

_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

#: встроенные номера форматов, которые означают дату или время
#: (ECMA-376, 18.8.30). В XLSX дата хранится ЧИСЛОМ, а датой её делает только
#: формат ячейки. Разбор, не смотрящий на формат, отдаёт наружу `45771` вместо
#: `2025-04-25` — и всё, что считается по датам (динамика выдачи, сроки,
#: длительность просрочки), считается по мусору.
_XLSX_DATE_FMT_IDS = frozenset(
    list(range(14, 23)) + list(range(27, 37)) + list(range(45, 48))
    + list(range(50, 59)))

#: за этим числом серийные даты кончаются: 2958465 -- это 31.12.9999
_XLSX_SERIAL_MAX = 2_958_465


def _excel_serial_to_iso(raw: Any, *, date1904: bool = False) -> Optional[str]:
    """Серийное число Excel -> ISO-дата. ``None``, если это не дата.

    Календарь Excel считает 1900 год високосным — 29.02.1900 занимает номер 60,
    хотя такого дня не было. Поэтому до и после этой отметки сдвиг эпохи разный;
    единая эпоха врёт на сутки на всех датах первых двух месяцев 1900 года.
    """
    try:
        n = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if n < 0 or n > _XLSX_SERIAL_MAX:
        return None
    days = int(n)
    if date1904:                       # книги, созданные на старых Mac
        epoch = datetime.date(1904, 1, 1)
    elif days == 60:
        return "1900-02-29"            # ячейка ссылается на день, которого не было
    else:
        epoch = datetime.date(1899, 12, 30) if days >= 61 else datetime.date(1899, 12, 31)
    try:
        d = epoch + datetime.timedelta(days=days)
    except (OverflowError, ValueError):
        return None
    frac = n - days
    if frac > 1e-9:                    # есть время суток -- не теряем его
        secs = int(round(frac * 86400)) % 86400
        return (f"{d.isoformat()}T{secs // 3600:02d}:"
                f"{secs % 3600 // 60:02d}:{secs % 60:02d}")
    return d.isoformat()


def _xlsx_date_styles(styles_xml: bytes) -> frozenset:
    """Индексы стилей книги, означающих дату (по ним узнаём дату в ячейке)."""
    try:
        root = ET.fromstring(styles_xml)
    except ET.ParseError:
        return frozenset()
    date_ids = set(_XLSX_DATE_FMT_IDS)
    for nf in root.iter(f"{_XLSX_NS}numFmt"):
        code, fid = nf.get("formatCode") or "", nf.get("numFmtId")
        if fid is None:
            continue
        # литералы в кавычках и служебные скобки выкидываем: иначе формат
        # вида `"мес." 0` сойдёт за дату из-за буквы `m` внутри слова
        clean = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code)
        if re.search(r"[ymdhs]", clean, re.IGNORECASE):
            try:
                date_ids.add(int(fid))
            except ValueError:
                pass
    xfs = root.find(f"{_XLSX_NS}cellXfs")
    if xfs is None:
        return frozenset()
    out = set()
    for i, xf in enumerate(xfs.findall(f"{_XLSX_NS}xf")):
        try:
            if int(xf.get("numFmtId") or 0) in date_ids:
                out.add(i)
        except ValueError:
            continue
    return frozenset(out)


def _own_data_dir() -> Optional[Path]:
    """Собственный каталог данных платформы (``data/`` -- секреты TOTP,
    реестр пользователей, леджеры), если его получится определить. Обход
    не должен спускаться туда: иначе платформа могла бы "предложить"
    смаппить свой же totp_secret/users.ndjson как обычный бизнес-файл."""
    try:
        from . import config
        return config.data_dir().resolve()
    except Exception:
        return None


#: каталоги, в которые не спускаемся никогда. Это не вкусовщина: обход
#: `C:\` или домашней папки без такого списка тонет в системных деревьях,
#: кэшах сборки и виртуальных окружениях, где счёт файлов идёт на сотни тысяч,
#: а данных клиента нет ни одного.
_SKIP_DIRS = frozenset({
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "appdata", "perflogs",
    "node_modules", ".venv", "venv", "env", "__pycache__", ".git", ".svn",
    ".hg", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".cache",
    "site-packages", "dist-packages", "library", "system",
})

#: предел времени на обход. Ставится всегда: без него поиск, запущенный на
#: медленном или сетевом диске, выглядит как зависший продукт — а именно так
#: он и выглядел. Лучше честно вернуть найденное за отведённое время и
#: сказать, что осмотр не завершён.
DEFAULT_TIME_BUDGET = 90.0

#: предел глубины. Данные клиента лежат в обозримой структуре папок;
#: двадцатый уровень вложенности — это чужое дерево, а не отчётность.
DEFAULT_MAX_DEPTH = 8

#: сколько ВСЕГО записей каталога разрешено просмотреть. Считать только
#: подходящие файлы недостаточно: в дереве на миллион файлов без единого
#: `.csv` предел по совпадениям не сработает никогда, и обход не кончится.
DEFAULT_MAX_SCANNED = 200_000


@dataclass
class DiscoveryResult:
    """Итог обхода — вместе с честным признаком незавершённости.

    Отдельное поле ``complete`` существует ровно затем, чтобы «файлов не
    нашлось» и «не успели досмотреть» не выглядели одинаково. Первое —
    ответ, второе — повод сузить папку или поднять предел.
    """

    files: List[str] = field(default_factory=list)
    scanned: int = 0
    seconds: float = 0.0
    complete: bool = True
    stopped_by: str = ""      # time | scanned | max_files | ""

    def to_dict(self) -> Dict[str, Any]:
        return {"files": list(self.files), "scanned": self.scanned,
                "seconds": round(self.seconds, 2), "complete": self.complete,
                "stopped_by": self.stopped_by}


def _is_reparse(path: Path) -> bool:
    """Ссылка ли это на другое место (символическая ссылка или junction).

    В такие каталоги не спускаемся: на Windows связь папок junction'ами
    легко образует петлю, и обход ходит по ней, пока не кончится время
    (или терпение). Плюс за ссылкой может оказаться сетевой диск, каждое
    обращение к которому стоит миллисекунды.
    """
    try:
        return path.is_symlink() or bool(
            os.lstat(str(path)).st_file_attributes & 0x400)   # REPARSE_POINT
    except (OSError, AttributeError):
        return False


def scan_tree(root: str, extensions: Tuple[str, ...] = DEFAULT_EXTENSIONS,
              max_files: Optional[int] = None, *,
              name_contains: str = "",
              time_budget: float = DEFAULT_TIME_BUDGET,
              max_depth: int = DEFAULT_MAX_DEPTH,
              max_scanned: int = DEFAULT_MAX_SCANNED,
              clock=time.monotonic) -> DiscoveryResult:
    """Обойти дерево папок от ``root`` — ОГРАНИЧЕННО по времени и глубине.

    Раньше обход был неограничен, и запуск на широкой папке выглядел как
    зависание продукта: браузер ждал ответа, которого не будет. Теперь у
    обхода есть три предела — время, глубина и число просмотренных записей, —
    и любой из них останавливает работу с честной пометкой «не завершено».

    Недоступные пути пропускаются молча (нет прав, занят другим процессом) —
    один плохой каталог не должен ронять весь поиск.

    Никогда не спускается в собственный каталог данных платформы и в
    системные деревья (см. ``_SKIP_DIRS``).
    """
    started = clock()
    res = DiscoveryResult()
    root_path = Path(root)
    if not root_path.exists() or not root_path.is_dir():
        return res

    own_dir = _own_data_dir()
    try:
        resolved_root = root_path.resolve()
    except OSError:
        return res
    if own_dir is not None and (resolved_root == own_dir
                                or own_dir in resolved_root.parents):
        return res   # указали прямо на служебный каталог платформы

    exts = {e.lower() for e in extensions}
    # поиск по части имени: клиент знает, как называется нужный файл, и не
    # обязан выуживать его глазами из полутора сотен строк
    needle = str(name_contains or "").strip().lower()
    own_name = own_dir.name.lower() if own_dir is not None else None
    base_depth = len(resolved_root.parts)

    for dirpath, dirnames, filenames in os.walk(str(root_path),
                                                onerror=lambda e: None,
                                                followlinks=False):
        # -- пределы проверяются ДО работы над каталогом --------------------
        if clock() - started > time_budget:
            res.complete, res.stopped_by = False, "time"
            break
        if res.scanned >= max_scanned:
            res.complete, res.stopped_by = False, "scanned"
            break

        here = Path(dirpath)
        if len(here.parts) - base_depth >= max_depth:
            dirnames[:] = []          # глубже не идём, но этот уровень дочитаем
        else:
            dirnames[:] = [
                d for d in dirnames
                if d.lower() not in _SKIP_DIRS
                and not d.startswith(".")
                and (own_name is None or d.lower() != own_name)
                and not _is_reparse(here / d)
            ]

        res.scanned += len(dirnames) + len(filenames)
        for fn in filenames:
            # Временные файлы Office (`~$Отчёт.xlsx`) — это блокировки открытых
            # книг, а не данные: внутри несколько байт, и разбор честно падает
            # с «File is not a zip file». Клиент видел эту ошибку в списке
            # рядом со своими файлами и не понимал, что сломалось.
            if fn.startswith("~$") or fn.startswith("."):
                continue
            if needle and needle not in fn.lower():
                continue
            if fn.rsplit(".", 1)[-1].lower() in exts or \
                    Path(fn).suffix.lower() in exts:
                res.files.append(str(here / fn))
                if max_files and len(res.files) >= max_files:
                    res.complete, res.stopped_by = False, "max_files"
                    res.seconds = clock() - started
                    return res

    res.seconds = clock() - started
    return res


def discover_files(root: str, extensions: Tuple[str, ...] = DEFAULT_EXTENSIONS,
                   max_files: Optional[int] = None, **limits) -> List[str]:
    """Только пути найденных файлов.

    Отдельная функция от :func:`scan_tree` намеренно: вызывающему, которому
    нужен просто список, не следует разбираться в признаках незавершённости —
    а тому, кто показывает результат человеку, они обязательны. Одна функция
    на оба случая заставила бы половину вызовов молча игнорировать «осмотр не
    закончен», и обрезанный список выдавался бы за полный.
    """
    return scan_tree(root, extensions=extensions, max_files=max_files,
                     **limits).files


def _col_index(cell_ref: str) -> int:
    """"A1" -> 0, "B1" -> 1, "AA1" -> 26, ...

    Буквы колонки запоминаются: ссылок на ячейки — миллионы, колонок —
    десятки. Замер на приёме 100 тыс строк: 1,4 млн вызовов с регулярным
    выражением — 22 с из 226. Строка вида «A12» режется до «A» без регулярки;
    всё необычное идёт прежним путём."""
    letters = cell_ref.rstrip("0123456789")
    if letters and letters.isascii() and letters.isalpha():
        return _col_index_letters(letters)
    m = re.match(r"[A-Za-z]+", cell_ref)
    if not m:
        return 0
    return _col_index_letters(m.group())


@_lru_cache(maxsize=4096)
def _col_index_letters(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


#: защита от испорченного/zip-бомбового XLSX -- у CSV/JSON уже есть похожий
#: лимит (``file_transport(max_bytes=...)``), у бинарного XLSX его не было
#: вовсе: zipfile.read() распаковывает запись ЦЕЛИКОМ в память без проверки
#: заявленного несжатого размера
_MAX_XLSX_ENTRY_BYTES = 200_000_000

#: Предел сжатия для ПОТОКОВОГО чтения. Абсолютный размер тут не годится, и это
#: НАЙДЕНО ЗАМЕРОМ: лист платежей на 1,39 млн строк — 430 МБ несжатыми, файл
#: совершенно законный, а весь смысл потока в том, чтобы прожевать лист, не
#: влезающий в память целиком. Порог в 200 МБ (правильный для `_parse_xlsx`,
#: который зовёт zipfile.read() и материализует запись) РУБИЛ БЫ ровно те
#: файлы, ради которых поток и построен. В потоке лист идёт через z.open() +
#: iterparse и в ОЗУ не собирается, поэтому zip-бомба тут не про память, а про
#: DoS: бомба — это АБСУРДНАЯ степень сжатия (тысячи раз). Законный xlsx жмётся
#: ~10-15×. Ловим по отношению несжатого к сжатому, а не по размеру.
_МАКС_СЖАТИЕ_ПОТОКА = 300


#: сколько первых строк осматривать в поисках заголовка
_HEADER_PROBE = 15


def _is_numberish(cell: str) -> bool:
    t = str(cell).strip().replace(" ", "").replace(" ", "").replace(",", ".")
    if not t:
        return False
    try:
        float(t)
        return True
    except ValueError:
        return False


def _pick_header(rows: List[List[str]]) -> int:
    """Какая строка на самом деле является заголовком таблицы.

    Наивное «первая непустая строка» ломается на любой настоящей выгрузке из
    учётной системы: там сверху стоит название отчёта, под ним дата, потом
    пустая строка, и только затем колонки. Взяв название отчёта за заголовок,
    разбор получал ОДНУ колонку вместо пятнадцати — и распознавать было нечего.

    Признаки настоящего заголовка: много заполненных ячеек, преимущественно
    текст (а не числа), значения не повторяются, и следующая строка имеет
    сопоставимую ширину.
    """
    best_i, best_score = 0, -10 ** 9
    for i, cells in enumerate(rows[:_HEADER_PROBE]):
        filled = [str(c).strip() for c in cells if str(c).strip()]
        if len(filled) < 2:
            continue                    # строка-название документа, не заголовок
        texty = sum(1 for c in filled if not _is_numberish(c))
        uniq = len({c.lower() for c in filled})
        score = len(filled) * 2 + texty - (len(filled) - uniq) * 3
        if i + 1 < len(rows):
            nxt = [c for c in rows[i + 1] if str(c).strip()]
            if nxt and abs(len(nxt) - len(filled)) > max(2, len(filled) // 2):
                score -= 6              # под заголовком идут строки той же ширины
        else:
            score -= 4                  # заголовок без данных под ним подозрителен
        if score > best_score:
            best_i, best_score = i, score
    return best_i


def _parse_xlsx(path: str, max_rows: int = 0) -> List[Dict[str, Any]]:
    """Разбор XLSX (zip + XML, оба stdlib) — ВСЕ ЛИСТЫ книги, плоские таблицы.

    Заголовок у каждого листа свой и ищется по ширине строки, а не берётся
    первой попавшейся: у выгрузок из учётных систем сверху обычно название
    отчёта и дата формирования.

    ЧЕСТНАЯ ГРАНИЦА — что этот разбор НЕ умеет, и это важно знать заранее:
    формулы берутся только КЭШИРОВАННЫМ значением (`v`); если книгу сохранили
    без пересчёта, значение будет старым. Объединённые ячейки читаются как
    одна заполненная и пустые рядом. Это не замена Excel-движку, а честный
    читатель плоских таблиц — того, чем выгрузки и являются.
    """
    with zipfile.ZipFile(path) as z:
        names = z.namelist()

        def _safe_read(name: str) -> bytes:
            info = z.getinfo(name)
            if info.file_size > _MAX_XLSX_ENTRY_BYTES:
                raise ValueError(f"'{name}' в {path} слишком велик после распаковки "
                                 f"({info.file_size} байт) -- похоже на повреждённый "
                                 "файл или zip-бомбу, честно отказываюсь разбирать")
            return z.read(name)

        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            root_el = ET.fromstring(_safe_read("xl/sharedStrings.xml"))
            for si in root_el.findall(f"{_XLSX_NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_XLSX_NS}t")))
        date_styles = frozenset()
        if "xl/styles.xml" in names:
            try:
                date_styles = _xlsx_date_styles(_safe_read("xl/styles.xml"))
            except (KeyError, ValueError):
                pass          # без форматов даты останутся числами, но файл прочтётся
        date1904 = False
        if "xl/workbook.xml" in names:
            try:
                wb = ET.fromstring(_safe_read("xl/workbook.xml"))
                pr = wb.find(f"{_XLSX_NS}workbookPr")
                date1904 = pr is not None and str(
                    pr.get("date1904") or pr.get("dateCompatibility") or ""
                ).lower() in ("1", "true")
            except (KeyError, ValueError, ET.ParseError):
                pass

        sheets = sorted(n for n in names
                        if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheets:
            return []
        # ЧИТАЮТСЯ ВСЕ ЛИСТЫ КНИГИ, А НЕ ПЕРВЫЙ.
        #
        # НАЙДЕНО ЗАМЕРОМ: книга с тремя листами (Реестр, Платежи, Касса) —
        # обычная форма выгрузки у МФО, где весь учёт на Excel, — читалась
        # как ОДИН лист. Платежи и касса терялись МОЛЧА: счётчик показывал
        # «принято», а половины данных не было. Тот же класс, что метка BOM,
        # съедавшая первую колонку, и платежи, посчитанные договорами: беда
        # не в том, что данные плохие, а в том, что о потере никто не узнаёт.
        #
        # Листы читаются по порядку и складываются встык. Заголовок у каждого
        # СВОЙ: на разных вкладках он разный по определению, и брать шапку
        # первого листа для остальных значило бы перемешать колонки.
        rows_out: List[Dict[str, Any]] = []
        for лист_имя in sheets:
            rows_out.extend(_разобрать_лист(
                _safe_read(лист_имя), shared=shared, date_styles=date_styles,
                date1904=date1904,
                max_rows=(max_rows - len(rows_out)) if max_rows else 0))
            if max_rows and len(rows_out) >= max_rows:
                break
        return rows_out


def _ячейки_из_строки(row_el, *, shared: List[str], date_styles: frozenset,
                      date1904: bool) -> Optional[List[str]]:
    """Одна XML-строка <row> → плоский список ячеек (None, если строка пуста).

    ПОЧЕМУ отдельной функцией: потоковый `поток_xlsx` и списочный
    `_разобрать_лист` обязаны разбирать ЯЧЕЙКУ одним кодом. Два разбора одного
    и того же — ровно тот класс дефекта, что на этом проекте ловился раз за
    разом (метка BOM, ключ договора, автосопоставитель против схемы МФО): пока
    логика в одном месте, быстрый и обычный читатели не разъедутся ни в датах,
    ни в inlineStr, ни в ссылках на общую таблицу строк.
    """
    cells: Dict[int, str] = {}
    for i, c in enumerate(row_el.findall(f"{_XLSX_NS}c")):
        ref = c.get("r", "")
        col = _col_index(ref) if ref else i
        ctype = c.get("t")
        if ctype == "inlineStr":
            # Текст лежит ПРЯМО В ЯЧЕЙКЕ (<is><t>), а не в общей таблице строк.
            # Так выгружают многие учётные системы, и разбор, знающий только
            # ссылки на общую таблицу, получал из такого файла пустые текстовые
            # колонки: заголовки исчезали, заголовком становилась строка чисел.
            parts = [t.text or "" for t in c.iter(f"{_XLSX_NS}t")]
            cells[col] = "".join(parts)
            continue
        v = c.find(f"{_XLSX_NS}v")
        text = v.text if v is not None and v.text is not None else ""
        if ctype == "s" and text:
            si = int(text)
            text = shared[si] if 0 <= si < len(shared) else ""
        elif ctype in (None, "n") and text and date_styles:
            # число + «датный» формат ячейки = дата, отдаём её датой
            try:
                sty = int(c.get("s") or -1)
            except ValueError:
                sty = -1
            if sty in date_styles:
                text = _excel_serial_to_iso(text, date1904=date1904) or text
        cells[col] = text
    if not cells:
        return None
    width = max(cells.keys()) + 1
    return [cells.get(i, "") for i in range(width)]


def _разобрать_лист(xml: bytes, *, shared: List[str], date_styles: frozenset,
                    date1904: bool,
                    max_rows: int = 0) -> List[Dict[str, Any]]:
    """Один лист книги в список словарей. Заголовок у листа СВОЙ.

    Вынесено из `_parse_xlsx`, чтобы книгу можно было пройти по всем листам:
    у МФО, где учёт держится на Excel, реестр, платежи и касса обычно лежат
    вкладками одной книги.
    """
    if max_rows is not None and max_rows < 0:
        return []
    root_el = ET.fromstring(xml)
    if True:
        # Собираем строки как плоские списки, а заголовок выбираем ПОТОМ.
        # Прежний разбор объявлял заголовком первую же непустую строку, и на
        # настоящей выгрузке из учётной системы это оказывалось названием
        # отчёта: одна колонка вместо пятнадцати, распознавать нечего.
        raw: List[List[str]] = []
        limit = (max_rows + _HEADER_PROBE) if max_rows else 0
        for row in root_el.iter(f"{_XLSX_NS}row"):
            ряд = _ячейки_из_строки(row, shared=shared,
                                    date_styles=date_styles, date1904=date1904)
            if ряд is None:
                continue
            raw.append(ряд)
            if limit and len(raw) >= limit:
                break
        if not raw:
            return []
        hi = _pick_header(raw)
        header = [(c.strip() or f"col{i}")
                  for i, c in enumerate(raw[hi])]
        rows_out: List[Dict[str, Any]] = []
        for cells_list in raw[hi + 1:]:
            rows_out.append({header[i]: (cells_list[i] if i < len(cells_list) else "")
                             for i in range(len(header))})
            if max_rows and len(rows_out) >= max_rows:
                break            # дальше читать незачем: поля уже распознаны
        return rows_out


def поток_xlsx(path: str, *, max_rows: int = 0):
    """Потоковый разбор XLSX: строки отдаются ПО ОДНОЙ, книга не грузится в ОЗУ.

    ЗАЧЕМ рядом с `_parse_xlsx`, а не вместо него (Глава 14 — припаивать, не
    сносить): ЗАМЕР на выгрузке в 209 887 строк показал, что `_parse_xlsx`
    материализует данные ТРИЖДЫ — дерево ElementTree, список списков `raw`,
    список словарей `rows_out`, — и файл в 6,5 МБ разбухал в ОЗУ до 697 МБ
    (в ~107 раз). На машине владельца, где свободно меньше гигабайта, это
    потолок в несколько сотен тысяч строк; а десять лет ПОДЁННОЙ истории МФО —
    это миллионы строк платежей и кассовых операций. Поток держит в памяти
    ОДНУ строку и общую таблицу строк, а не всю книгу: `ET.iterparse` разбирает
    по мере чтения, а `.clear()` тут же освобождает разобранную строку.

    Отдаёт пары `(имя_листа, словарь_строки)`. Как и `_parse_xlsx`, читает ВСЕ
    листы книги, и у каждого листа СВОЙ заголовок (на разных вкладках колонки
    разные — брать шапку первого листа для остальных значило бы перемешать).

    ЧЕСТНАЯ ГРАНИЦА: общая таблица строк (`sharedStrings`) грузится целиком —
    она мала против самих строк (только уникальные значения), но на выгрузке с
    миллионами РАЗНЫХ текстов и она вырастет. Разбор ячейки, даты, inlineStr —
    тот же `_ячейки_из_строки`, что у обычного читателя: разъехаться не могут.
    """
    with zipfile.ZipFile(path) as z:
        names = z.namelist()

        def _safe_read(name: str) -> bytes:
            info = z.getinfo(name)
            if info.file_size > _MAX_XLSX_ENTRY_BYTES:
                raise ValueError(f"'{name}' в {path} слишком велик после распаковки "
                                 f"({info.file_size} байт) -- похоже на повреждённый "
                                 "файл или zip-бомбу, честно отказываюсь разбирать")
            return z.read(name)

        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            root_el = ET.fromstring(_safe_read("xl/sharedStrings.xml"))
            for si in root_el.findall(f"{_XLSX_NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_XLSX_NS}t")))
        date_styles = frozenset()
        if "xl/styles.xml" in names:
            try:
                date_styles = _xlsx_date_styles(_safe_read("xl/styles.xml"))
            except (KeyError, ValueError):
                pass
        date1904 = False
        if "xl/workbook.xml" in names:
            try:
                wb = ET.fromstring(_safe_read("xl/workbook.xml"))
                pr = wb.find(f"{_XLSX_NS}workbookPr")
                date1904 = pr is not None and str(
                    pr.get("date1904") or pr.get("dateCompatibility") or ""
                ).lower() in ("1", "true")
            except (KeyError, ValueError, ET.ParseError):
                pass

        sheets = sorted(n for n in names
                        if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        отдано = 0

        def _словарь(header: List[str], ряд: List[str]) -> Dict[str, Any]:
            return {header[i]: (ряд[i] if i < len(ряд) else "")
                    for i in range(len(header))}

        for лист_имя in sheets:
            info = z.getinfo(лист_имя)
            # Поток НЕ читает лист целиком в память — предел по абсолютному
            # размеру тут отрубил бы законные большие выгрузки (см. константу).
            # Защита от zip-бомбы — по СТЕПЕНИ СЖАТИЯ: законный лист жмётся
            # разов в десять, бомба — в тысячи.
            сжатие = info.file_size / max(info.compress_size, 1)
            if (сжатие > _МАКС_СЖАТИЕ_ПОТОКА
                    and info.file_size > _MAX_XLSX_ENTRY_BYTES):
                raise ValueError(f"'{лист_имя}' в {path}: степень сжатия "
                                 f"{сжатие:.0f}× при {info.file_size} байт "
                                 "несжатыми -- похоже на zip-бомбу, честно "
                                 "отказываюсь разбирать")
            # Заголовок листа выбирается по первым строкам — как в _разобрать_лист,
            # только буферизуем ровно столько, сколько нужно на выбор шапки, а не
            # весь лист. До выбора заголовка строки копятся в `буфер`; после —
            # каждая уходит наружу и в памяти не задерживается.
            буфер: Optional[List[List[str]]] = []
            header: Optional[List[str]] = None
            with z.open(лист_имя) as fh:
                контекст = ET.iterparse(fh, events=("start", "end"))
                sheetdata = None
                for ev, el in контекст:
                    if ev == "start":
                        # родитель строк — чтобы чистить пустые оболочки <row>
                        if el.tag == f"{_XLSX_NS}sheetData":
                            sheetdata = el
                        continue
                    if el.tag != f"{_XLSX_NS}row":
                        continue
                    ряд = _ячейки_из_строки(el, shared=shared,
                                            date_styles=date_styles, date1904=date1904)
                    el.clear()      # освободить ЯЧЕЙКИ разобранной строки
                    # ЗАМЕР: одного el.clear() мало. Пустые оболочки <row>
                    # копятся под <sheetData> и на 1,39 млн строк дают ~104 МБ —
                    # расход РОС БЫ с числом строк (на 10 млн — под гигабайт, и
                    # весь смысл потока потерян). Чистим родителя: в дереве
                    # остаётся ~одна строка, память плоская НЕЗАВИСИМО от объёма.
                    if sheetdata is not None:
                        sheetdata.clear()
                    if ряд is None:
                        continue
                    if header is None:
                        буфер.append(ряд)
                        if len(буфер) >= _HEADER_PROBE:
                            hi = _pick_header(буфер)
                            header = [(c.strip() or f"col{i}")
                                      for i, c in enumerate(буфер[hi])]
                            for пост in буфер[hi + 1:]:
                                yield (лист_имя, _словарь(header, пост))
                                отдано += 1
                                if max_rows and отдано >= max_rows:
                                    return
                            буфер = None
                        continue
                    yield (лист_имя, _словарь(header, ряд))
                    отдано += 1
                    if max_rows and отдано >= max_rows:
                        return
            # Лист короче _HEADER_PROBE — заголовок так и не выбран внутри цикла.
            if header is None and буфер:
                hi = _pick_header(буфер)
                header = [(c.strip() or f"col{i}")
                          for i, c in enumerate(буфер[hi])]
                for пост in буфер[hi + 1:]:
                    yield (лист_имя, _словарь(header, пост))
                    отдано += 1
                    if max_rows and отдано >= max_rows:
                        return


#: сколько строк читать из файла, чтобы распознать поля.
#:
#: Для вывода «что это за колонки и какого они типа» хватает заголовка и
#: пары сотен строк. Читать файл ЦЕЛИКОМ ради этого — главная причина, по
#: которой обход упирался в четыре десятка файлов: выгрузка на пятьдесят
#: мегабайт разбиралась полностью, чтобы угадать типы шести колонок.
SAMPLE_ROWS = 200


def read_file_rows(path: str, max_rows: int = SAMPLE_ROWS
                   ) -> List[Dict[str, Any]]:
    """Разобрать НАЧАЛО файла в список строк (dict per row).

    ``max_rows`` ограничивает выборку: распознавание полей от неё не зависит,
    а стоимость зависит целиком. ``max_rows<=0`` — читать всё (для случаев,
    когда действительно нужен весь файл).
    """
    suffix = Path(path).suffix.lower()
    # РАСШИРЕНИЕ ВРЁТ — СМОТРИМ В БАЙТЫ. «.xls» с сайта на деле HTML, «.csv»
    # из архиватора — zip, «.dat» из АБС — DBF. Опознание по сигнатуре решает,
    # какой читатель нужен; свои читатели csv/xlsx/json остаются как были.
    from .приём_любого import опознать, строки as _строки_любого
    о = опознать(path)
    формат = о.get("формат")
    if формат == "xlsx":
        suffix = ".xlsx"
    elif формат == "csv" and suffix not in (".csv", ".tsv"):
        suffix = ".csv"
    elif формат == "json" and suffix != ".json":
        suffix = ".json"
    elif формат not in ("csv", "xlsx", "json") and suffix in (".csv", ".tsv", ".json", ".xlsx"):
        # Файл притворяется знакомым, но внутри другое: читаем по байтам.
        suffix = ""
    if suffix not in (".xlsx", ".csv", ".tsv", ".json"):
        if not о.get("читается"):
            raise ValueError(о.get("почему") or f"неподдерживаемый тип файла: {suffix}")
        # ОСМОТР НЕ ЗОВЁТ ВНЕШНИХ ПРОГРАММ. Фоновый обход домашней папки
        # открывал каждый старый .xls через Excel — семнадцать раз в
        # «Загрузках», с мигающим окном на каждый. Excel зовётся один раз,
        # когда файл подключают (`FileConnector.pull`).
        return list(_строки_любого(path, max_rows if max_rows and max_rows > 0 else 0,
                                   внешние_программы=False))
    if suffix == ".xlsx":
        # ПОТОКОМ, а не _parse_xlsx: даже выборка на 200 строк через _parse_xlsx
        # звала _safe_read, а тот читает ВЕСЬ лист в память (у реестра на 100k
        # это 303 МБ) и упирался в предел размера — распознать поля на большой
        # выгрузке стало нельзя. Поток читает ровно max_rows и памяти не ест.
        # При max_rows=0 (весь файл) список собирается, но без тройного разбора.
        return [строка for _лист, строка in поток_xlsx(path, max_rows=max_rows)]
    if suffix in (".csv", ".tsv") and max_rows and max_rows > 0:
        # Читаем только НАЧАЛО файла. Через соединитель разбор шёл целиком, и
        # обрезка результата после этого не экономила ничего: выгрузка на
        # полсотни мегабайт читалась вся ради одного заголовка. Именно это
        # упирало обход в четыре десятка файлов.
        return _read_delimited_head(path, max_rows)
    if suffix in (".csv", ".tsv", ".json"):
        from .integrations.base import FileConnector
        from .integrations.schema import ConsentScope, IntegrationBinding
        from .integrations.transports import file_transport
        binding = IntegrationBinding(
            client_id="_scan", platform_key="local_file", credentials_ref="",
            consent=ConsentScope(client_id="_scan", purpose="scan"), endpoint=path)
        # pull() теперь отдаёт ИТЕРАТОР (ленивый для xlsx). read_file_rows по
        # контракту возвращает список — материализуем. При выборке берём только
        # голову через islice, чтобы не тянуть весь итератор ради max_rows строк.
        итератор = FileConnector().pull(binding, file_transport())
        if max_rows and max_rows > 0:
            import itertools
            return list(itertools.islice(итератор, max_rows))
        return list(итератор)
    raise ValueError(f"неподдерживаемый тип файла: {suffix}")


#: сколько файлов открывать за один запрос.
#:
#: Прежнее значение было 40, и это оказалось непригодно: у компании на одном
#: ПК тысячи выгрузок. Число подняла на два порядка, но дело не в числе —
#: дело в том, ЧТО делается с каждым файлом. Раньше файл читался целиком;
#: теперь берётся заголовок, а разбирается по одному представителю на каждую
#: РАЗЛИЧНУЮ форму данных (см. ``propose_bindings``).
DEFAULT_MAX_PARSED = 4000

#: Сколько путей одной группы отдавать наружу, чтобы их можно было подключить
#: все разом. Не «сколько показать»: показываются пять (``sample_paths``), а
#: это рабочий список для подключения.
_МАКС_ПУТЕЙ_В_ГРУППЕ = 500

#: доля бюджета времени, отдаваемая под разбор файлов. Обход и разбор делят
#: общий предел, иначе сумма двух «быстрых» шагов снова даёт долгое ожидание.
_PARSE_BUDGET_SHARE = 0.6


#: сколько байт начала файла достаточно, чтобы определить разделитель и снять
#: выборку строк. 256 КБ вмещают сотни строк любой реальной выгрузки.
_HEAD_BYTES = 256 * 1024


def _раскодировать(сырьё: bytes) -> str:
    """Байты файла в текст — тем же порядком, что и приём.

    Один порядок на обе половины платформы: метка BOM снимается, строгий
    UTF-8 пробуется первым (не даёт ложных срабатываний на настоящем UTF-8),
    иначе windows-1251, иначе UTF-8 с заменой нечитаемого. Расхождение этих
    двух читателей уже дважды стоило платформе целых выгрузок: сначала на
    метке BOM, потом на кодировке 1С.
    """
    if сырьё[:3] == b"\xef\xbb\xbf":
        сырьё = сырьё[3:]
    # ОБРЕЗАННЫЙ ХВОСТ — НЕ ПОВОД МЕНЯТЬ КОДИРОВКУ. Читается КУСОК файла, и
    # граница легко приходится на середине многобайтового символа. Без этой
    # оговорки строгий UTF-8 падал бы на честном UTF-8 файле, и тот молча
    # уезжал в cp1251 — то есть в крякозябры. Пробуем, отрезая до трёх
    # последних байт: длиннее многобайтового символа в UTF-8 не бывает.
    for срез in range(0, 4):
        кусок = сырьё[:len(сырьё) - срез] if срез else сырьё
        try:
            return кусок.decode("utf-8")
        except UnicodeDecodeError:
            continue
    try:
        return сырьё.decode("cp1251")
    except UnicodeDecodeError:
        return сырьё.decode("utf-8", "replace")


def _read_delimited_head(path: str, max_rows: int) -> List[Dict[str, Any]]:
    """Первые строки CSV/TSV без чтения файла целиком.

    Разделитель определяется по этому же куску: запятая, точка с запятой и
    табуляция встречаются в выгрузках примерно одинаково часто, и угадывать
    по расширению нельзя — .csv с точкой с запятой попадается постоянно.
    """
    import csv as _csv

    # КОДИРОВКА ОПРЕДЕЛЯЕТСЯ, А НЕ НАЗНАЧАЕТСЯ.
    #
    # Здесь стояло жёсткое ``utf-8-sig`` с ``errors="replace"``. Выгрузка 1С в
    # windows-1251 — ШТАТНЫЙ формат 1С в регионе — превращалась в крякозябры:
    # «филиал» читался как «������», ни одна колонка не опознавалась, файл
    # принимался нулём строк. Осмотр при этом рапортовал «завершён полностью»:
    # прочитать-то он прочитал.
    #
    # Найдено репетицией приёма на шести формах ОДНОЙ таблицы: справились две.
    # Приём (transports._decode_best_effort) cp1251 умеет давно — расходились,
    # как и с меткой BOM, два читателя одного файла.
    with open(path, "rb") as f:
        сырьё = f.read(_HEAD_BYTES)
    head = _раскодировать(сырьё)
    if not head.strip():
        return []
    # обрезаем последнюю, возможно оборванную строку
    if len(head) == _HEAD_BYTES and "\n" in head:
        head = head[:head.rindex("\n")]
    _DELIMS = ",;\t|"
    try:
        dialect = _csv.Sniffer().sniff(head[:8192], delimiters=_DELIMS)
        delimiter = dialect.delimiter
    except Exception:
        first = head.splitlines()[0] if head.splitlines() else ""
        delimiter = max(_DELIMS, key=first.count) if first else ","
    reader = _csv.reader(io.StringIO(head), delimiter=delimiter)
    raw = [cells for cells in reader if any(c.strip() for c in cells)]
    if not raw:
        return []
    # заголовок выбирается так же, как в XLSX: выгрузки в CSV точно так же
    # начинаются с названия отчёта и пустой строки
    hi = _pick_header(raw)
    header = [c.strip() or f"col{i}" for i, c in enumerate(raw[hi])]
    rows_out: List[Dict[str, Any]] = []
    for cells in raw[hi + 1:]:
        rows_out.append({header[i]: (cells[i] if i < len(cells) else "")
                         for i in range(len(header))})
        if len(rows_out) >= max_rows:
            break
    return rows_out


def is_degenerate(sig: Tuple[str, ...]) -> bool:
    """Похоже ли, что заголовок распознать НЕ удалось.

    Это важнее, чем кажется. Файлы с нераспознанным заголовком дают одну и ту
    же вырожденную подпись — и, если группировать по ней, склеиваются в одну
    «форму данных». Клиент видит свою кредитную выгрузку в одной строке с
    финансовой моделью и шаблоном отчёта и справедливо считает, что продукт
    сошёл с ума. Группировать можно только по УВЕРЕННО распознанной форме.
    """
    if len(sig) < 2:
        return True
    if all(re.fullmatch(r"col\d+", c or "") for c in sig):
        return True
    named = [c for c in sig if c and not re.fullmatch(r"col\d+", c)]
    return len(named) < 2


def read_header(path: str) -> Tuple[str, ...]:
    """Только имена колонок. Дёшево: файл не разбирается, читается начало.

    Это ключ группировки. Тысяча месячных выгрузок с одинаковыми колонками —
    это ОДИН источник данных, а не тысяча, и клиенту незачем подтверждать
    тысячу одинаковых предложений.
    """
    rows = read_file_rows(path, max_rows=1)
    return tuple(rows[0].keys()) if rows else ()


def propose_bindings(root: str, client_id: str, purpose: str, *,
                     extensions: Tuple[str, ...] = DEFAULT_EXTENSIONS,
                     max_files: Optional[int] = None,
                     name_contains: str = "",
                     max_parsed: int = DEFAULT_MAX_PARSED,
                     time_budget: float = DEFAULT_TIME_BUDGET,
                     lawful_basis: str = "contract",
                     clock=time.monotonic) -> Dict[str, Any]:
    """Обойти папку и предложить биндинг на разобранные файлы. НИЧЕГО не
    записывает и не даёт согласия — только предложения (``binding.consent.
    granted`` всегда False, см. ``infer_binding``), клиент подтверждает сам.

    Ограничено по времени и по числу разбираемых файлов: без этого вызов на
    широкой папке не возвращался вовсе, и продукт выглядел сломанным.
    Возвращает сводку, а не голый список, — чтобы «ничего не нашли» и «не
    успели досмотреть» различались.

    Один файл — один плохой результат (не распарсился) НЕ останавливает обход
    остальных, честно попадает в вывод как ``error``, а не проглатывается."""
    started = clock()
    scan = scan_tree(root, extensions=extensions, max_files=max_files,
                     name_contains=name_contains,
                     time_budget=time_budget * (1 - _PARSE_BUDGET_SHARE),
                     clock=clock)
    deadline = started + time_budget
    proposals: List[Dict[str, Any]] = []
    parsed_stopped = ""

    # Группировка по ФОРМЕ данных. Сначала у каждого файла читается только
    # заголовок (дёшево), и файлы с одинаковым набором колонок сводятся в одну
    # группу. Разбирается затем ОДИН представитель на группу.
    #
    # Это и есть настоящее исправление предела в сорок файлов: пять тысяч
    # месячных выгрузок одной формы дают одно предложение, а не пять тысяч, и
    # клиент подтверждает источник, а не перебирает список.
    groups: Dict[Tuple[str, ...], List[str]] = {}
    broken: List[Dict[str, Any]] = []
    opened = 0
    for path in scan.files:
        if opened >= max_parsed:
            parsed_stopped = "max_parsed"
            break
        if clock() > deadline:
            parsed_stopped = "time"
            break
        opened += 1
        try:
            sig = read_header(path)
        except Exception as e:
            broken.append({"path": path, "error": str(e), "rows_sampled": 0,
                           "shape_recognized": False, "files_in_group": 1})
            continue
        if not sig:
            broken.append({"path": path, "rows_sampled": 0,
                           "shape_recognized": False, "files_in_group": 1,
                           "note": "файл пуст или не удалось разобрать ни одной строки"})
            continue
        # Нераспознанная форма — своя группа на файл. Иначе все неудачи
        # сливаются в одну строку, и рядом оказываются файлы, не имеющие
        # друг к другу никакого отношения.
        key = sig if not is_degenerate(sig) else ("\x00нераспознано", path)
        groups.setdefault(key, []).append(path)

    for sig, paths in groups.items():
        path = paths[0]
        try:
            rows = read_file_rows(path)
        except Exception as e:
            broken.append({"path": path, "error": str(e), "rows_sampled": 0,
                           "shape_recognized": False, "files_in_group": 1})
            continue
        if not rows:
            broken.append({"path": path, "rows_sampled": 0,
                           "shape_recognized": False, "files_in_group": 1,
                           "note": "файл пуст или не удалось разобрать ни одной строки"})
            continue
        # platform_key = "custom_file" -- уже существующий каталожный тип
        # (см. integrations/directory.py), не отдельный выдуманный ключ:
        # предложенный биндинг подключается через тот же POST /api/sources,
        # что и любой другой файловый источник, и синкается тем же FileConnector
        result = infer_binding(rows, client_id=client_id, platform_key="custom_file",
                               purpose=purpose, lawful_basis=lawful_basis)
        # Путь кладём В САМ БИНДИНГ, а не только в предложение: подтверждённый
        # биндинг живёт дальше сам по себе, и без адреса источника платформа
        # после подтверждения больше не знает, откуда читать данные клиента —
        # внутренний контур остаётся без единой строки, а вывод строится на
        # одной внешней части.
        result["binding"].endpoint = path
        result["binding"].name = Path(path).name
        result["path"] = path
        result["rows_sampled"] = len(rows)
        confident = not (sig and sig[0] == "\x00нераспознано")
        result["shape_recognized"] = confident
        result["columns"] = list(sig) if confident else []
        if not confident:
            result["note"] = ("форма данных не распознана: не нашли строку "
                              "заголовка. Файл показан отдельно, а не сведён "
                              "с чужими")
        result["files_in_group"] = len(paths)
        # показываем несколько путей группы: клиент должен видеть, что именно
        # свёрнуто в одно предложение, а не доверять числу на слово
        result["sample_paths"] = paths[:5]
        # ВСЕ пути группы, а не только представитель.
        #
        # ЗАЧЕМ. Экран показывал «35 файлов» и одну кнопку «Подключить», а
        # подключался ровно один файл — тот, по которому распознавали форму.
        # Клиент видел «подключено» и был уверен, что подключены все
        # тридцать пять; тридцать четыре молча отсутствовали. Обещание
        # раздела — «для сотен разрозненных файлов вместо ручной разметки
        # каждого» — выполнялось наполовину: размечать и правда надо один
        # раз, а данные приходили из одного файла.
        #
        # Список ограничен: тысяча путей в ответе — это уже не подсказка, а
        # выгрузка каталога. Обрезка НАЗЫВАЕТСЯ (`paths_truncated`), потому
        # что молчаливая обрезка здесь — тот же дефект в новом месте.
        result["paths"] = paths[:_МАКС_ПУТЕЙ_В_ГРУППЕ]
        result["paths_truncated"] = max(0, len(paths) - _МАКС_ПУТЕЙ_В_ГРУППЕ)
        proposals.append(result)
    proposals.extend(broken)

    # «не досмотрено» теперь считается по ОТКРЫТЫМ файлам, а не по числу
    # предложений: предложений меньше файлов не из-за нехватки времени, а
    # потому что одинаковые формы свёрнуты. Прежний счёт выдавал бы тысячи
    # «не разобранных» там, где всё разобрано.
    left = max(0, len(scan.files) - opened)
    return {
        "proposals": proposals,
        "found": len(scan.files),
        "opened": opened,
        "shapes": len(groups),
        "parsed": len(proposals),
        "not_parsed": left,
        "scanned": scan.scanned,
        "seconds": round(clock() - started, 2),
        "complete": scan.complete and not parsed_stopped,
        "stopped_by": parsed_stopped or scan.stopped_by,
        "note": _discovery_note(scan, parsed_stopped, left),
    }


def _discovery_note(scan: DiscoveryResult, parsed_stopped: str,
                    left: int) -> str:
    """Объяснение человеку — что именно произошло и что с этим делать.

    Пустой результат без объяснения читается как поломка, а обрезанный —
    как полный. И то и другое приводит клиента к неверному выводу о продукте.
    """
    if scan.stopped_by == "time":
        return ("осмотр остановлен по времени — папка слишком широкая; "
                "укажите каталог поуже или запустите ещё раз")
    if scan.stopped_by == "scanned":
        return ("просмотрен предел записей — в дереве слишком много файлов; "
                "укажите каталог поуже")
    if parsed_stopped == "max_parsed":
        return (f"разобраны первые {DEFAULT_MAX_PARSED} файлов, ещё {left} "
                f"найдено и ждёт — подключите нужные и запустите снова")
    if parsed_stopped == "time":
        return f"разбор остановлен по времени, не разобрано файлов: {left}"
    if not scan.files:
        return "подходящих файлов в этой папке не найдено"
    return "осмотр завершён полностью"


__all__ = ["scan_tree", "is_degenerate", "read_header", "discover_files", "read_file_rows", "propose_bindings",
           "DiscoveryResult", "DEFAULT_EXTENSIONS", "DEFAULT_TIME_BUDGET",
           "DEFAULT_MAX_DEPTH", "DEFAULT_MAX_SCANNED", "DEFAULT_MAX_PARSED"]
