"""Коннекторы платформ — изолируют ТРАНСПОРТ (сеть/БД/файл) от приёма.

Как в ``wde.connectors``: транспорт ИНЪЕКТИРУЕТСЯ (``fetch_fn``/``query_fn``/
``reader``), поэтому весь приём тестируется офлайн и детерминирован. Коннектор
возвращает список сырых записей (list[dict]); governance и маппинг — снаружи
(:mod:`iki.integrations.runtime`). Новая платформа = новый коннектор без переработки
ядра.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .schema import IntegrationBinding


#: Число целиком, и ничего кроме числа: знак, цифры, необязательная дробная
#: часть. Намеренно СТРОГО — ни пробелов-разделителей тысяч, ни валют, ни
#: процентов. «2024 09» после выкидывания пробела стало бы числом 202409, а
#: «10%» — десяткой; такие догадки портят данные молча, а молчаливая порча
#: хуже отказа.
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")


def _maybe_number(value: str, decimal_comma: bool) -> Any:
    """Строка из CSV → число, если она И ЕСТЬ число. Иначе строка как была.

    Зачем вообще: CSV не несёт типов, все значения приходят строками. До этой
    правки они строками и оставались, поэтому у клиента, подключившего выгрузку
    из ERP, вся числовая аналитика молча выключалась — концентрация, прогноз,
    риск активов считают по числам, а видели текст. Приём при этом честно
    рапортовал «2880 принято»: данные приняты, но посчитать по ним нечего.
    Такое расхождение снаружи неотличимо от «в данных нет находок».

    ``decimal_comma`` берётся из РАСПОЗНАННОГО разделителя полей: если поля
    разделены «;» (РУ-локаль Excel), то запятая внутри значения — десятичная.
    При разделителе «,» запятая внутри числа означать десятичную дробь не
    может, и «1,234» остаётся строкой, а не превращается в 1.234 наугад.

    Ведущий ноль (``007``, ``0501234567``) — признак кода, а не величины:
    как число он теряет смысл и сам себя портит, поэтому остаётся строкой."""
    s = value.strip()
    if not s or not _NUMBER_RE.match(s):
        return value
    if "," in s:
        if not decimal_comma:
            return value
        s = s.replace(",", ".")
    цифры = s.lstrip("+-")
    if len(цифры) > 1 and цифры[0] == "0" and not цифры.startswith("0."):
        return value
    try:
        f = float(s)
    except ValueError:
        return value
    if "." not in s and abs(f) < 2 ** 53:
        return int(f)
    return f


#: Сколько первых строк рассматриваем как возможную шапку отчёта. Дальше
#: третьей строки заголовок таблицы в выгрузках не уезжает, а искать глубже
#: значит рисковать принять за заголовок первую строку данных.
_ШАПКА_НЕ_ГЛУБЖЕ = 6


def _первая_строка_таблицы(строки: Sequence[Sequence[Any]]) -> int:
    """Номер РАЗОБРАННОЙ строки, с которой начинается сама таблица.

    Признак прост и надёжен: настоящий заголовок — первая строка, в которой
    ячеек столько же, сколько в следующей за ней, и больше одной. Название
    отчёта, организация и дата стоят по одной ячейке, и до этого признака не
    дотягивают.

    Ничего не подошло — возвращаем ноль: лучше разобрать как раньше, чем
    отбросить настоящий заголовок из-за необычной таблицы.
    """
    if len(строки) < 2:
        return 0
    ширины = [sum(1 for я in с if str(я).strip())
              for с in строки[:_ШАПКА_НЕ_ГЛУБЖЕ + 1]]
    for i in range(len(ширины) - 1):
        if ширины[i] >= 2 and ширины[i] == ширины[i + 1]:
            return i
    return 0


def _parse_csv(text: str) -> List[Dict[str, Any]]:
    """CSV -> список строк, через stdlib ``csv`` с автоопределением разделителя
    (запятая/точка-с-запятой/таб), а не наивный ``.split(",")``.

    РУ-локаль Excel по умолчанию сохраняет «CSV» с ``;`` (запятая там —
    десятичный разделитель) — без автоопределения добрая часть реальных
    выгрузок клиентов из этого региона молча схлопывалась бы в один столбец.
    ``csv.DictReader`` попутно честно обрабатывает поля в кавычках с
    экранированным разделителем внутри (``"Ташкент, Узбекистан"``), что
    наивный сплит по запятой тоже ломал."""
    # Второй заслон против метки порядка байтов (первый — в декодере
    # транспорта). Текст может прийти сюда и не из файла — из HTTP-ответа, из
    # уже раскодированной строки, — и тогда метка доезжает сюда символом.
    # Цена пропуска высока и несимметрична: теряется ПЕРВЫЙ заголовок, а он
    # почти всегда ключ (номер договора, месяц, клиент), и потеря молчаливая.
    if text[:1] == "﻿":
        text = text[1:]
    if not text.strip():
        return []
    sample = "\n".join(text.splitlines()[:8])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel   # запятая по умолчанию -- прежнее поведение, если не распознали
    # «;» как разделитель полей — признак РУ-локали Excel, где десятичный
    # разделитель внутри значения именно запятая. Признак берётся из уже
    # распознанного диалекта, а не угадывается по содержимому.
    decimal_comma = getattr(dialect, "delimiter", ",") == ";"

    # РАЗБИРАЕМ СНАЧАЛА, ОТБРАСЫВАЕМ ПОТОМ — И ИМЕННО В ТАКОМ ПОРЯДКЕ.
    #
    # Первая попытка резала шапку по ФИЗИЧЕСКИМ строкам текста, и на этом же
    # сломалась: в правленной руками таблице перенос строки стоит ВНУТРИ
    # закавыченного заголовка («  НОМЕР\nДОГОВОРА »), и резать текст построчно
    # значит разрубить ячейку пополам. ``csv.reader`` кавычки понимает, поэтому
    # шапка отбрасывается уже на разобранных строках.
    строки = [с for с in csv.reader(io.StringIO(text), dialect=dialect)
              if any(str(я).strip() for я in с)]
    if not строки:
        return []
    строки = строки[_первая_строка_таблицы(строки):]
    if not строки:
        return []
    заголовки = [str(я) for я in строки[0]]
    out: List[Dict[str, Any]] = []
    for с in строки[1:]:
        clean: Dict[str, Any] = {}
        for i, к in enumerate(заголовки):
            if not к.strip():
                continue          # безымянная колонка — брать нечего
            v = с[i] if i < len(с) else ""
            clean[к] = _maybe_number(v, decimal_comma) if isinstance(v, str) else v
        # «есть хоть одно заполненное поле». Проверять на истинность значения
        # больше нельзя: после приведения типов честный нуль (0 продаж за день)
        # ложен по-питоновски, и строка целиком выпадала бы из приёма.
        if any(v is not None and v != "" for v in clean.values()):
            out.append(clean)
    return out


class PlatformConnector(ABC):
    """Контракт коннектора платформы: вернуть сырые записи (list[dict])."""

    transport: str = "generic"

    @abstractmethod
    def pull(self, binding: IntegrationBinding, transport: Any) -> List[Dict[str, Any]]:
        """Забрать сырые записи. ``transport`` — инъектированный доступ к системе."""
        raise NotImplementedError


class MemoryConnector(PlatformConnector):
    """Тестовый/встроенный источник: ``transport`` — уже готовый list[dict]."""
    transport = "memory"

    def pull(self, binding: IntegrationBinding, transport: Any) -> List[Dict[str, Any]]:
        if callable(transport):
            transport = transport(binding)
        return list(transport or [])


class RestConnector(PlatformConnector):
    """REST/SaaS источник (CRM/аналитика): ``transport(url)->текст JSON`` инъектится."""
    transport = "rest"

    def pull(self, binding: IntegrationBinding, transport: Callable[[str], str]
             ) -> List[Dict[str, Any]]:
        return self._разобрать(transport(binding.endpoint))

    def pull_incremental(self, binding: IntegrationBinding, transport: Callable[[str], str],
                         последнее: Any) -> List[Dict[str, Any]]:
        """Только новое: параметр «с какого значения» в адресе (этап 3 ТЗ приёма)."""
        from .инкремент import адрес_rest
        return self._разобрать(transport(адрес_rest(
            binding.endpoint, binding.watermark_param, последнее)))

    @staticmethod
    def _разобрать(text: str) -> List[Dict[str, Any]]:
        data = json.loads(text) if text else []
        if isinstance(data, dict):
            # частый случай: {"records": [...]} или один объект
            data = data.get("records") or data.get("data") or [data]
        return [d for d in data if isinstance(d, dict)]


class SqlConnector(PlatformConnector):
    """Склад данных/БД (Postgres/Snowflake/BigQuery): ``transport(query)->list[dict]``."""
    transport = "sql"

    def pull(self, binding: IntegrationBinding, transport: Callable[[str], List[Dict]]
             ) -> List[Dict[str, Any]]:
        query = binding.endpoint or f"SELECT * FROM {binding.platform_key}"
        rows = transport(query)
        return [dict(r) for r in (rows or [])]

    def pull_incremental(self, binding: IntegrationBinding, transport: Callable,
                         последнее: Any) -> Iterable[Dict[str, Any]]:
        """Только строки с водяным знаком выше ``последнее`` — пачками, с параметрами
        (этап 3 ТЗ приёма, iki/integrations/инкремент.py). Поток, а не список."""
        from .инкремент import строки_sql
        query = binding.endpoint or f"SELECT * FROM {binding.platform_key}"
        return (dict(r) for r in строки_sql(transport, query, binding.watermark_field, последнее))


class FileConnector(PlatformConnector):
    """Файловый экспорт (CSV/JSON/XLSX): ``transport(path)->текст`` инъектится
    для CSV/JSON. XLSX — бинарный zip, не текст, поэтому для него разбор идёт
    в обход инъектированного ``transport`` (см. ``iki.local_discovery._parse_xlsx``,
    та же реализация, что использует авто-обнаружение локальных файлов —
    один разбор XLSX на всю платформу, не два)."""
    transport = "file"

    def pull(self, binding: IntegrationBinding, transport: Callable[[str], str]
             ) -> Iterable[Dict[str, Any]]:
        """Сырые записи файла. Для XLSX — ЛЕНИВЫЙ поток, не список.

        Возвращается ИТЕРАТОР, а не материализованный список: приём (`sync`)
        потребляет строки по одной, и в памяти растут только сжатые
        (минимизированные) записи, а не 57-колоночная выгрузка целиком.

        ЗАМЕР, СТОЯЩИЙ ЗА ЭТИМ. Целиковый читатель `_parse_xlsx` разбирал файл
        платежей в 6,5 МБ в 697 МБ ОЗУ (дерево + список списков + список
        словарей — данные трижды), а на 1,39 млн строк — под 4,6 ГБ, чего на
        машине владельца нет вовсе: приём такой выгрузки просто падал бы.
        `поток_xlsx` держит ОДНУ строку. Тот же разбор XLSX на всю платформу —
        не второй.

        (Прежняя правка этого места закрыла ДРУГОЙ дефект: приём читал те же
        200 строк, что и разведка диска, и молча терял 97% файла — «200
        принято» зелёным. Теперь читается весь файл, но потоком.)
        """
        endpoint = binding.endpoint or ""
        if endpoint.lower().endswith(".xlsx"):
            from ..local_discovery import поток_xlsx
            return (строка for _лист, строка in поток_xlsx(endpoint))
        # ЛЮБОЙ ДРУГОЙ ФОРМАТ — через единый приём по сигнатуре байтов (DBF,
        # SQLite, XML, ODS, HTML-таблица, текст с колонками, NDJSON, архив,
        # старый XLS через Excel). Текстовый транспорт остаётся только за
        # csv/tsv/json — там его подменяют в проверках.
        суффикс = endpoint.lower().rsplit(".", 1)[-1] if "." in endpoint else ""
        if суффикс not in ("csv", "tsv", "json") and os.path.exists(endpoint):
            from ..приём_любого import опознать, строки as _строки_любого
            if опознать(endpoint).get("формат") not in ("csv", "json"):
                return _строки_любого(endpoint)
        text = transport(endpoint)
        if not text:
            return iter(())
        text = text.strip()
        if text.startswith("[") or text.startswith("{"):
            data = json.loads(text)
            return iter(data if isinstance(data, list) else [data])
        return iter(_parse_csv(text))


#: реестр коннекторов по транспорту (``stream`` — push/webhook: данные в запросе)
DEFAULT_CONNECTORS = {c.transport: c() for c in
                      (MemoryConnector, RestConnector, SqlConnector, FileConnector)}
DEFAULT_CONNECTORS["stream"] = MemoryConnector()


def _коннектор_1с() -> PlatformConnector:
    # Импорт здесь, а не наверху: коннектор 1С сам опирается на PlatformConnector.
    from .коннектор_1с import Коннектор1С
    return Коннектор1С()


DEFAULT_CONNECTORS["odata"] = _коннектор_1с()


__all__ = ["PlatformConnector", "MemoryConnector", "RestConnector",
           "SqlConnector", "FileConnector", "DEFAULT_CONNECTORS"]
