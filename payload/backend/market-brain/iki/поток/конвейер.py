# -*- coding: utf-8 -*-
"""Конвейер потока: часть → копия → разбор → выжимка → копия стёрта. См. :mod:`iki.поток`.

Три обещания, каждое проверяется кодом, а не словами:
  1. БЕЗ РАЗРЕШЕНИЯ НЕ ЧИТАЕТ. `Поток.обработать()` без записанного «да» бросает `ОшибкаРазрешения`;
     области берутся из разрешения, за их пределы обход не выходит.
  2. ИСХОДНИК НЕ ТРОНУТ. Файлы открываются только `rb`, базы — `mode=ro` + `query_only`;
     отпечаток (размер, время изменения, SHA-256) снимается до и после и сравнивается.
  3. КОПИЙ НЕ ОСТАЁТСЯ. Часть файла кладётся в рабочую папку, разбирается и стирается
     (затирание нулями, потом удаление); строки базы живут только в памяти. В конце прогона
     рабочая папка обязана быть пустой — это пишется в журнал.

У Атласа остаётся ВЫЖИМКА: строение (таблицы, столбцы, типы), объёмы, распределения чисел
(мин/макс/среднее/разброс/квантили), частые значения перечислимых столбцов, срезы «мера по
признаку», связи между таблицами. Значения столбцов, похожих на личные данные, в выжимку
не попадают вовсе — только счёт и доля пустых.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import os
import random
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .. import config

ЧАСТЬ_БАЙТ = 8 * 1024 * 1024          # файл больше этого берётся частями
СТРОК_В_ЧАСТИ = 50_000                # база читается такими порциями (в памяти, на диск не ложится)
ЦЕЛИКОМ_ДО = 32 * 1024 * 1024         # нетабличный файл разбирается целиком, только если он не больше
ТАБЛИЧНЫЕ = {".csv", ".tsv", ".txt"}
БАЗЫ = {".sqlite", ".sqlite3", ".db"}
ПРОЧИЕ = {".json", ".jsonl", ".ndjson", ".xlsx", ".xls", ".dbf", ".xml", ".geojson"}
ЛИЧНОЕ = re.compile(r"(фио|фамил|отчеств|паспорт|пинфл|телефон|phone|e-?mail|почт|адрес|address|"
                    r"рожд|birth|логин|login|парол|passw|^имя|^name$|full_?name|surname)", re.I)
_ПЕРЕЧИСЛИМЫХ = 64                    # столбец с бо́льшим числом разных значений перечислимым не считается


class ОшибкаРазрешения(PermissionError):
    """Разрешения на сбор и обработку нет (или область в него не входит)."""


# ---------------------------------------------------------------- разрешение
def _папка(данные: Optional[Path] = None) -> Path:
    п = (Path(данные) if данные else config.data_dir()) / "поток"
    п.mkdir(parents=True, exist_ok=True)
    return п


def все_области_сервера() -> List[str]:
    """Всё, что открыли хозяева сервера (`IKI_FLOW_ROOTS`, через разделитель путей ОС)."""
    сырое = os.environ.get("IKI_FLOW_ROOTS", "")
    return [ч.strip() for ч in сырое.split(os.pathsep) if ч.strip()]


def активная_область(данные: Optional[Path] = None) -> Optional[str]:
    """Область, к которой Атлас подключён сейчас, если её выбрали из нескольких.

    ЗАЧЕМ (16.11.2026). Определитель организации судит по ВСЕМ выжимкам разом. Пока
    область одна, это верно. Когда на одном сервере открыты базы разных организаций
    (показ: оборонное ведомство, перевозчик, вуз), их выжимки смешались бы, и Атлас
    определял бы «среднюю» организацию, которой не существует. Поэтому из нескольких
    областей активна одна, и выжимки при смене стираются."""
    ф = _папка(данные) / "активная.json"
    try:
        а = json.loads(ф.read_text(encoding="utf-8")).get("область")
    except (OSError, ValueError, AttributeError):
        return None
    return а if а in все_области_сервера() else None


def области_сервера() -> List[str]:
    """Куда Атласу можно СЕЙЧАС: выбранная область, а если выбора не было — все области
    сервера (как было до появления выбора). Пусто — сервер ничего не разрешил."""
    а = активная_область()
    return [а] if а else все_области_сервера()


def выбрать_область(область: str, данные: Optional[Path] = None) -> Dict[str, Any]:
    """Подключить Атлас к другой области из открытых сервером.

    Прежнее разрешение снимается: оно давалось на другие данные, и переносить «да» с
    одной организации на другую нельзя. Прежние выжимки и сводка стираются: иначе
    определитель увидел бы две организации сразу."""
    все = все_области_сервера()
    if область not in все:
        raise ОшибкаРазрешения("области «%s» нет среди открытых сервером" % область)
    п = _папка(данные)
    (п / "активная.json").write_text(json.dumps({"область": область, "когда": time.time()},
                                                ensure_ascii=False, indent=1), encoding="utf-8")
    стёрто = 0
    for ф in list((п / "выжимки").glob("*.json.gz")) if (п / "выжимки").is_dir() else []:
        _стереть(ф)
        стёрто += 1
    for имя in ("сводка.json", "разрешение.json"):
        if (п / имя).exists():
            (п / имя).unlink()
    return {"область": область, "стёрто_выжимок": стёрто}


def разрешение(данные: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Записанное разрешение или None. Отозванное возвращается с `дано: False`."""
    ф = _папка(данные) / "разрешение.json"
    if not ф.exists():
        return None
    try:
        return json.loads(ф.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def разрешить(кто: str, области: Sequence[str], данные: Optional[Path] = None, условия: str = "") -> Dict[str, Any]:
    """Записать «да»: кто разрешил, когда и на какие области."""
    if not str(кто).strip():
        raise ValueError("разрешение без имени разрешившего не записывается")
    обл = [str(Path(о)) for о in области if str(о).strip()]
    if not обл:
        raise ValueError("разрешение без областей не записывается: неясно, что именно разрешено")
    р = {"дано": True, "кто": str(кто).strip(), "когда": time.time(), "области": обл,
         "условия": условия or "только чтение; копия стирается после разбора; у Атласа остаётся выжимка"}
    (_папка(данные) / "разрешение.json").write_text(json.dumps(р, ensure_ascii=False, indent=1), encoding="utf-8")
    return р


def отозвать(данные: Optional[Path] = None, кто: str = "") -> Optional[Dict[str, Any]]:
    """Отозвать разрешение: чтение прекращается, уже записанные выжимки остаются (их удаляют отдельно)."""
    р = разрешение(данные)
    if р is None:
        return None
    р.update({"дано": False, "отозвано": time.time(), "отозвал": кто})
    (_папка(данные) / "разрешение.json").write_text(json.dumps(р, ensure_ascii=False, indent=1), encoding="utf-8")
    return р


# ---------------------------------------------------------------- мелочи
def _число(v: Any) -> Optional[float]:
    if type(v) in (int, float):
        return float(v) if not (isinstance(v, float) and math.isnan(v)) else None
    if isinstance(v, str) and 0 < len(v) <= 24:
        try:
            x = float(v.replace(" ", "").replace(" ", "").replace(",", "."))
            return x if math.isfinite(x) else None
        except ValueError:
            return None
    return None


def _отпечаток(путь: Path) -> Dict[str, Any]:
    """Размер, время изменения и SHA-256 — чтобы доказать, что исходник не менялся."""
    с = путь.stat()
    h = hashlib.sha256()
    with open(путь, "rb") as ф:                      # только чтение
        for кусок in iter(lambda: ф.read(1024 * 1024), b""):
            h.update(кусок)
    return {"размер": с.st_size, "изменён_нс": с.st_mtime_ns, "sha256": h.hexdigest()}


def _стереть(путь: Path) -> None:
    """Стереть копию: затереть нулями, сбросить на диск, удалить."""
    try:
        n = путь.stat().st_size
        with open(путь, "r+b") as ф:
            ф.write(b"\0" * n)
            ф.flush()
            os.fsync(ф.fileno())
    except OSError:
        pass
    try:
        путь.unlink()
    except FileNotFoundError:
        pass


class _Столбец:
    """Накопитель по одному столбцу: держит счёт и моменты, а не значения."""

    def __init__(self, имя: str) -> None:
        self.имя = имя
        низ = имя.lower()
        self.личное = bool(ЛИЧНОЕ.search(имя))
        self.ключ = низ in ("id", "pk", "rowid") or низ.endswith("_id") or низ.endswith("id") and len(низ) <= 4
        self.n = self.пусто = self.чисел = 0
        self.сум = self.сум2 = 0.0
        self.мин: Optional[float] = None
        self.макс: Optional[float] = None
        self.выборка: List[float] = []
        self.знач: Optional[Counter] = None if (self.личное or self.ключ) else Counter()
        self.длина = 0

    def взять(self, значения: List[Any], случай: random.Random) -> None:
        self.n += len(значения)
        не_пусто = [v for v in значения if v is not None and v != ""]
        self.пусто += len(значения) - len(не_пусто)
        if not не_пусто:
            return
        числа = [x for x in map(_число, не_пусто) if x is not None]
        if числа:
            self.чисел += len(числа)
            self.сум += math.fsum(числа)
            self.сум2 += math.fsum(x * x for x in числа)
            a, b = min(числа), max(числа)
            self.мин = a if self.мин is None else min(self.мин, a)
            self.макс = b if self.макс is None else max(self.макс, b)
            if not self.ключ:                              # случайная выборка для квантилей; сами значения в выжимку не идут
                свежие = случай.sample(числа, min(512, len(числа)))
                if not self.выборка:
                    self.выборка = свежие
                else:                                      # новая часть замещает старую пропорционально своему весу
                    доля = len(числа) / self.чисел
                    for i in range(len(self.выборка)):
                        if случай.random() < доля:
                            self.выборка[i] = свежие[случай.randrange(len(свежие))]
        if len(числа) < len(не_пусто):
            self.длина += sum(len(str(v)) for v in не_пусто if _число(v) is None)
        if self.знач is not None:
            self.знач.update(не_пусто if len(не_пусто) <= 200_000 else не_пусто[:200_000])
            if len(self.знач) > _ПЕРЕЧИСЛИМЫХ:
                self.знач = None                           # не перечислимый: значения не храним

    @property
    def числовой(self) -> bool:
        return self.чисел > 0 and self.чисел >= 0.9 * max(1, self.n - self.пусто)

    @property
    def перечислимый(self) -> bool:
        return self.знач is not None and 1 < len(self.знач) <= 30

    def итог(self) -> Dict[str, Any]:
        д: Dict[str, Any] = {"имя": self.имя, "значений": self.n, "пустых": self.пусто,
                             "вид": "ключ" if self.ключ else "личное" if self.личное else "число" if self.числовой else "текст"}
        if self.личное:
            д["пометка"] = "личные данные: значения в выжимку не взяты"
            return д
        if self.числовой and self.чисел:
            ср = self.сум / self.чисел
            д.update({"мин": self.мин, "макс": self.макс})
            if not self.ключ:
                д["среднее"] = round(ср, 4)
                д["разброс"] = round(math.sqrt(max(0.0, self.сум2 / self.чисел - ср * ср)), 4)
                if self.выборка:
                    в = sorted(self.выборка)
                    д["квантили"] = {к: в[min(len(в) - 1, int(len(в) * q))] for к, q in (("10", 0.1), ("50", 0.5), ("90", 0.9))}
        if self.знач is not None and len(self.знач) <= 30 and not self.ключ:
            д["частые"] = [[str(k)[:60], v] for k, v in self.знач.most_common(12)]
            д["разных"] = len(self.знач)
        elif not self.числовой and self.n - self.пусто:
            д["средняя_длина"] = round(self.длина / max(1, self.n - self.пусто - self.чисел), 1)
        return д


class _Таблица:
    """Накопитель по таблице: столбцы + срезы «мера по признаку»."""

    def __init__(self, имя: str, столбцы: Sequence[str]) -> None:
        self.имя = имя
        self.столбцы = [_Столбец(str(с) if с not in (None, "") else "столбец_%d" % i) for i, с in enumerate(столбцы)]
        self.строк = 0
        self._признаки: Optional[List[int]] = None
        self._меры: List[int] = []
        self._срезы: Dict[Tuple[int, int], Dict[Any, List[float]]] = {}
        self.связи: List[List[str]] = []
        self._случай = random.Random(20261113)

    def взять_часть(self, строки: List[Sequence[Any]]) -> None:
        if not строки:
            return
        ш = len(self.столбцы)
        self.строк += len(строки)
        столбцы_значений = [[(с[j] if j < len(с) else None) for с in строки] for j in range(ш)]
        for j, ст in enumerate(self.столбцы):
            ст.взять(столбцы_значений[j], self._случай)
        if self._признаки is None:                          # по первой части решаем, какие срезы считать
            пр = [j for j, с in enumerate(self.столбцы) if с.перечислимый and not с.числовой]
            self._признаки = sorted(пр, key=lambda j: len(self.столбцы[j].знач or ()))[:3]
            self._меры = [j for j, с in enumerate(self.столбцы) if с.числовой and not с.ключ and not с.личное][:4]
        for a in self._признаки:
            for m in self._меры:
                яч = self._срезы.setdefault((a, m), {})
                for к, v in zip(столбцы_значений[a], столбцы_значений[m]):
                    x = _число(v)
                    if x is None or к is None or к == "":
                        continue
                    т = яч.get(к)
                    if т is None:
                        if len(яч) >= 40:
                            continue
                        т = яч[к] = [0, 0.0]
                    т[0] += 1
                    т[1] += x

    def итог(self) -> Dict[str, Any]:
        срезы = []
        for (a, m), яч in self._срезы.items():
            if len(яч) > 1:
                срезы.append({"по": self.столбцы[a].имя, "мера": self.столбцы[m].имя,
                              "значения": [[str(к)[:60], int(т[0]), round(т[1] / т[0], 4)] for к, т in
                                           sorted(яч.items(), key=lambda p: -p[1][0])[:30]]})
        return {"имя": self.имя, "строк": self.строк, "столбцы": [с.итог() for с in self.столбцы],
                "срезы": срезы, "связи": self.связи}


# ---------------------------------------------------------------- поток
class Поток:
    """Обход разрешённых областей и разбор источников по частям."""

    def __init__(self, данные: Optional[Path] = None, часть_байт: int = ЧАСТЬ_БАЙТ, строк_в_части: int = СТРОК_В_ЧАСТИ) -> None:
        self.папка = _папка(данные)
        self._данные = данные
        self.работа = self.папка / "_работа"
        self.выжимки = self.папка / "выжимки"
        self.часть_байт = max(4096, int(часть_байт))
        self.строк_в_части = max(100, int(строк_в_части))
        self.состояние: Dict[str, Any] = {"идёт": False}

    # -- что есть в разрешённых областях
    def обнаружить(self, области: Sequence[str]) -> List[Dict[str, Any]]:
        найдено: List[Dict[str, Any]] = []
        свои = self.папка.resolve()
        for обл in области:
            к = Path(обл)
            пути: List[Path] = []
            if к.is_file():
                пути = [к]
            elif к.is_dir():
                for корень, папки, файлы in os.walk(к):
                    папки[:] = [п for п in папки if not п.startswith((".", "$", "_"))]
                    пути.extend(Path(корень) / ф for ф in файлы)
            for п in sorted(пути):
                расш = п.suffix.lower()
                if расш not in ТАБЛИЧНЫЕ | БАЗЫ | ПРОЧИЕ:
                    continue
                try:
                    if свои in п.resolve().parents:           # собственные файлы Атласа не источник
                        continue
                    размер = п.stat().st_size
                except OSError:
                    continue
                найдено.append({"путь": str(п), "размер": размер,
                                "вид": "база" if расш in БАЗЫ else "таблица" if расш in ТАБЛИЧНЫЕ else "файл"})
        return найдено

    # -- главный вход
    def обработать(self, области: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        р = разрешение(self._данные)
        if not р or not р.get("дано"):
            raise ОшибкаРазрешения("разрешения на сбор и обработку нет — Атлас ничего не читает")
        разрешено = [Path(о).resolve() for о in р.get("области", [])]
        области = list(области) if области else list(р.get("области", []))
        for о in области:
            цель = Path(о).resolve()
            if not any(цель == к or к in цель.parents for к in разрешено):
                raise ОшибкаРазрешения("область «%s» в разрешение не входит" % о)
        self.работа.mkdir(parents=True, exist_ok=True)
        self.выжимки.mkdir(parents=True, exist_ok=True)
        for хвост in self.работа.iterdir():                  # остатки прерванного прогона — стереть до начала
            _стереть(хвост)
        источники = self.обнаружить(области)
        t0 = time.time()
        итоги: List[Dict[str, Any]] = []
        self.состояние = {"идёт": True, "всего": len(источники), "готово": 0, "источник": "", "начато": t0}
        try:
            for и in источники:
                self.состояние.update({"источник": и["путь"]})
                итоги.append(self._один(Path(и["путь"]), и["вид"]))
                self.состояние["готово"] += 1
        finally:
            осталось = [str(х) for х in self.работа.iterdir()] if self.работа.exists() else []
            for хвост in осталось:
                _стереть(Path(хвост))
            self.состояние.update({"идёт": False, "закончено": time.time()})
        сводка = {
            "когда": time.time(), "секунд": round(time.time() - t0, 1), "источников": len(итоги),
            "строк": sum(и.get("строк", 0) for и in итоги),
            "исходный_объём": sum(и["размер_байт"] for и in итоги),
            "объём_выжимок": sum(и["выжимка_байт"] for и in итоги),
            "взято_копией_байт": sum(и["взято_байт"] for и in итоги),
            "частей": sum(и["частей"] for и in итоги),
            "исходники_не_изменены": all(и["исходник_не_изменён"] for и in итоги),
            "копий_осталось": len([х for х in self.работа.iterdir()]) if self.работа.exists() else 0,
            "не_разобрано": [и["источник"] for и in итоги if и.get("не_разобран")],
            "источники": [{к: и[к] for к in ("ид", "источник", "вид", "размер_байт", "выжимка_байт", "строк", "таблиц",
                                             "частей", "исходник_не_изменён") if к in и} for и in итоги],
        }
        (self.папка / "сводка.json").write_text(json.dumps(сводка, ensure_ascii=False, indent=1), encoding="utf-8")
        return сводка

    # -- один источник
    def _один(self, путь: Path, вид: str) -> Dict[str, Any]:
        до = _отпечаток(путь)
        ид = hashlib.sha256(str(путь).encode("utf-8")).hexdigest()[:16]
        счёт = {"частей": 0, "взято_байт": 0}
        заметки: List[str] = []
        try:
            if вид == "база":
                таблицы = self._база(путь, счёт)
            elif вид == "таблица":
                таблицы = self._таблица_частями(путь, ид, счёт)
            else:
                таблицы = self._файл_целиком(путь, ид, счёт, заметки)
        except Exception as e:                                   # источник битый или чужого формата — не роняем весь обход
            таблицы, заметки = [], заметки + ["не разобран: %s" % (str(e)[:160] or type(e).__name__)]
        после = _отпечаток(путь)
        выжимка = {"ид": ид, "источник": str(путь), "вид": вид, "размер_байт": до["размер"], "когда": time.time(),
                   "таблицы": [т.итог() for т in таблицы], "заметки": заметки, "отпечаток": до}
        тело = gzip.compress(json.dumps(выжимка, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
        (self.выжимки / (ид + ".json.gz")).write_bytes(тело)
        итог = {"ид": ид, "источник": str(путь), "вид": вид, "размер_байт": до["размер"], "выжимка_байт": len(тело),
                "строк": sum(т.строк for т in таблицы), "таблиц": len(таблицы), "частей": счёт["частей"],
                "взято_байт": счёт["взято_байт"], "исходник_не_изменён": до == после,
                "не_разобран": not таблицы, "когда": time.time()}
        with open(self.папка / "журнал.ndjson", "a", encoding="utf-8") as ж:
            ж.write(json.dumps(итог, ensure_ascii=False) + "\n")
        return итог

    def _копия(self, ид: str, номер: int, данные: bytes, счёт: Dict[str, int]) -> Path:
        к = self.работа / ("%s.%05d.часть" % (ид, номер))
        к.write_bytes(данные)
        счёт["частей"] += 1
        счёт["взято_байт"] += len(данные)
        self.состояние["часть"] = счёт["частей"]
        return к

    def _таблица_частями(self, путь: Path, ид: str, счёт: Dict[str, int]) -> List[_Таблица]:
        """Текстовая таблица: кусок до конца строки → копия → разбор копии → копия стёрта."""
        таблица: Optional[_Таблица] = None
        with open(путь, "rb") as ф:                              # исходник — только чтение
            первый = ф.readline()
            if not первый:
                return []
            код = "utf-8-sig"
            try:
                шапка = первый.decode(код)
            except UnicodeDecodeError:
                код = "cp1251"
                шапка = первый.decode(код, "replace")
            раздел = max(";,\t|", key=шапка.count)
            имена = next(csv.reader([шапка.rstrip("\r\n")], delimiter=раздел))
            таблица = _Таблица(путь.name, имена)
            номер = 0
            while True:
                кусок = ф.read(self.часть_байт)
                if not кусок:
                    break
                кусок += ф.readline()                            # дочитать до конца строки
                копия = self._копия(ид, номер, кусок, счёт)
                номер += 1
                try:
                    with open(копия, "r", encoding=код, errors="replace", newline="") as к:
                        таблица.взять_часть(list(csv.reader(к, delimiter=раздел)))
                finally:
                    _стереть(копия)
        return [таблица]

    def _файл_целиком(self, путь: Path, ид: str, счёт: Dict[str, int], заметки: List[str]) -> List[_Таблица]:
        """Небольшой файл иного формата: копия целиком → разбор штатным приёмом Атласа → копия стёрта."""
        if путь.stat().st_size > ЦЕЛИКОМ_ДО:
            заметки.append("файл больше %d МБ и не таблица — по частям такой формат не читается, пропущен"
                           % (ЦЕЛИКОМ_ДО // 2 ** 20))
            return []
        копия = self.работа / ("%s.00000.часть%s" % (ид, путь.suffix.lower()))
        with open(путь, "rb") as ф:
            данные = ф.read()
        копия.write_bytes(данные)
        счёт["частей"] += 1
        счёт["взято_байт"] += len(данные)
        try:
            from ..ingestion.auto_ingest import read_file
            итог = []
            for сырая in read_file(копия):
                т = _Таблица(сырая.name if len(сырая.name) < 80 else путь.name, сырая.header)
                т.взять_часть(сырая.rows)
                итог.append(т)
            return итог
        finally:
            _стереть(копия)

    def _база(self, путь: Path, счёт: Dict[str, int]) -> List[_Таблица]:
        """База SQLite: только чтение, порциями строк; порция живёт в памяти и на диск Атласа не ложится."""
        con = sqlite3.connect(путь.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only = ON")
            имена = [р[0] for р in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            итог: List[_Таблица] = []
            for имя in имена:
                кав = имя.replace('"', '""')
                столбцы = [р[1] for р in con.execute('PRAGMA table_info("%s")' % кав)]
                т = _Таблица(имя, столбцы)
                явные = {р[3]: р[2] for р in con.execute('PRAGMA foreign_key_list("%s")' % кав)}
                for с in столбцы:
                    if с in явные:
                        т.связи.append([с, явные[с]])
                    elif с.lower().endswith("_id") and с[:-3] in имена and с[:-3] != имя:
                        т.связи.append([с, с[:-3]])             # связь по имени столбца: «направление_id» → «направление»
                курсор = con.execute('SELECT * FROM "%s"' % кав)
                while True:
                    порция = курсор.fetchmany(self.строк_в_части)
                    if not порция:
                        break
                    счёт["частей"] += 1
                    self.состояние["часть"] = счёт["частей"]
                    т.взять_часть(порция)
                итог.append(т)
            return итог
        finally:
            con.close()

    # -- чтение записанного
    def сводка(self) -> Optional[Dict[str, Any]]:
        ф = self.папка / "сводка.json"
        return json.loads(ф.read_text(encoding="utf-8")) if ф.exists() else None

    def выжимка(self, ид: str) -> Optional[Dict[str, Any]]:
        if not re.fullmatch(r"[0-9a-f]{16}", ид or ""):
            return None
        ф = self.выжимки / (ид + ".json.gz")
        return json.loads(gzip.decompress(ф.read_bytes()).decode("utf-8")) if ф.exists() else None
