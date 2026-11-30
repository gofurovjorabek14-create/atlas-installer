# -*- coding: utf-8 -*-
"""Подставные серверы PostgreSQL и MySQL для проверки прямого чтения базы вуза НАСТОЯЩИМИ драйверами (pg8000, PyMySQL).

ЗАЧЕМ. Живой СУБД в окружении нет и ставить её (исполнять скачанные серверы) никто не просил; а проверять источник на подменных
модулях — значит проверять собственные догадки о драйвере. Поэтому здесь два крошечных сервера на `127.0.0.1`, которые говорят по
НАСТОЯЩЕМУ сетевому протоколу (PostgreSQL v3: простые запросы; MySQL: рукопожатие v10, `mysql_native_password`, `COM_QUERY`), а
данные берут из малого университета тестов (SQLite-файл стенда). Так проверяются: стартовое сообщение и пароль, настройки сеанса
«только чтение», серверный курсор (DECLARE/FETCH), порции, типы значений (Decimal, дата), закрытие соединений, слова об ошибках.

ЧЕГО ЭТО НЕ ДОКАЗЫВАЕТ. SQL диалекта (`::date`, `DATEDIFF`, …) здесь исполняет SQLite после грубой подмены этих двух-трёх оборотов
(`_pg_в_sqlite`, `_mysql_в_sqlite`): значит, проверена форма запросов и весь путь данных, а не то, что настоящий PostgreSQL или
MySQL поймёт каждый оборот. Для этого нужна живая СУБД (или тестовая база вуза): это записано в документах как «не проверено».
"""
from __future__ import annotations

import hashlib
import re
import socket
import socketserver
import sqlite3
import struct
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ====================================================================== общее: данные из SQLite стенда
_ДАТА = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _выполнить_sqlite(с: sqlite3.Connection, sql: str) -> Tuple[List[str], List[tuple]]:
    к = с.execute(sql)
    return [d[0] for d in (к.description or [])], к.fetchall()


def _схема_sqlite(с: sqlite3.Connection) -> List[Tuple[str, str]]:
    """[(таблица, столбец)] в порядке объявления."""
    итог: List[Tuple[str, str]] = []
    for (имя,) in с.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        for стр in с.execute(f'PRAGMA table_info("{имя}")'):
            итог.append((имя, стр[1]))
    return итог


def _pg_в_sqlite(sql: str) -> str:
    """Подмена тех оборотов PostgreSQL, которые генерирует сопоставление, на SQLite (только для подставного сервера)."""
    sql = re.sub(r"CAST\(([A-Za-z0-9_.\"]+) AS DATE\)", r"\1", sql)
    sql = re.sub(r"\(\(([^()]+)\)::date - \(([^()]+)\)::date\)", r"CAST(julianday(\1) - julianday(\2) AS INTEGER)", sql)
    return sql


def _mysql_в_sqlite(sql: str) -> str:
    sql = re.sub(r"CAST\(([A-Za-z0-9_.`]+) AS DATE\)", r"\1", sql)
    sql = re.sub(r"DATEDIFF\(([^(),]+), ([^(),]+)\)", r"CAST(julianday(\1) - julianday(\2) AS INTEGER)", sql)
    return sql.replace(" DIV 7)", " / 7)")


class _Сервер(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _Основа:
    """Запуск сервера в потоке; журнал полученных запросов; счёт открытых соединений."""

    def __init__(self, путь_sqlite: Path, пользователь: str, пароль: str) -> None:
        self.путь = Path(путь_sqlite)
        self.пользователь, self.пароль = пользователь, пароль
        self.журнал: List[str] = []                       # тексты запросов, как их прислал клиент
        self.старты: List[Dict[str, str]] = []            # параметры стартового сообщения (PostgreSQL) / имя и база (MySQL)
        self.открыто = 0
        self.всего_соединений = 0
        self._замок = threading.Lock()
        self._сервер: Optional[_Сервер] = None

    # --- служебное
    def _вход(self) -> None:
        with self._замок:
            self.открыто += 1
            self.всего_соединений += 1

    def _выход(self) -> None:
        with self._замок:
            self.открыто -= 1

    def дождаться_закрытия(self, секунд: float = 3.0) -> bool:
        t = time.time()
        while time.time() - t < секунд:
            if self.открыто == 0:
                return True
            time.sleep(0.02)
        return self.открыто == 0

    def _sqlite(self) -> sqlite3.Connection:
        return sqlite3.connect(self.путь.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)

    @property
    def порт(self) -> int:
        return self._сервер.server_address[1]                 # type: ignore[union-attr]

    def __enter__(self):
        self._сервер = _Сервер(("127.0.0.1", 0), self._обработчик())
        threading.Thread(target=self._сервер.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        if self._сервер is not None:
            self._сервер.shutdown()
            self._сервер.server_close()

    def _обработчик(self):
        raise NotImplementedError


def _читать(s: socket.socket, n: int) -> bytes:
    буфер = b""
    while len(буфер) < n:
        кусок = s.recv(n - len(буфер))
        if not кусок:
            raise ConnectionError("клиент закрыл соединение")
        буфер += кусок
    return буфер


# ====================================================================== PostgreSQL (протокол v3, простые запросы)
def _pg_сообщение(тип: bytes, тело: bytes = b"") -> bytes:
    return тип + struct.pack(">i", len(тело) + 4) + тело


def _pg_oid(значения: List[Any]) -> int:
    """Тип столбца по первому непустому значению: целое → int8, дробное → numeric (драйвер вернёт Decimal), ISO-дата → date."""
    for v in значения:
        if v is None:
            continue
        if isinstance(v, bool) or isinstance(v, int):
            return 20
        if isinstance(v, float):
            return 1700
        if isinstance(v, str) and _ДАТА.match(v):
            return 1082
        return 25
    return 25


def _pg_текст(v: Any, oid: int) -> Optional[bytes]:
    if v is None:
        return None
    if oid == 1700 and isinstance(v, (int, float)):
        return repr(float(v)).encode()
    return str(v).encode("utf-8")


class ПодставнойPostgres(_Основа):
    """`с.порт` — порт; `с.журнал` — запросы; `с.старты` — параметры стартовых сообщений.

    Настройки поведения: `читает_только` (сервер подтверждает сеанс «только чтение»), `суперпользователь`, `прав_записи` (число
    объектов, на которые у записи есть право записи), `схема` (какую схему называет introspection)."""

    def __init__(self, путь_sqlite: Path, *, пользователь: str = "athena", пароль: str = "пароль-теста-1", читает_только: bool = True,
                 суперпользователь: bool = False, прав_записи: int = 0, схема: str = "public",
                 отвергает_параметры: bool = False) -> None:
        """`отвергает_параметры` — как PgBouncer: любой стартовый параметр, кроме user/database/application_name/client_encoding,
        отвергается («unsupported startup parameter»)."""
        super().__init__(путь_sqlite, пользователь, пароль)
        self.читает_только, self.суперпользователь, self.прав_записи, self.схема = читает_только, суперпользователь, прав_записи, схема
        self.отвергает_параметры = отвергает_параметры

    def _обработчик(self):
        сервер = self

        class Обр(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                сервер._вход()
                try:
                    сервер._сеанс(self.request)
                except (ConnectionError, OSError):
                    pass
                finally:
                    сервер._выход()
        return Обр

    def _ошибка(self, s: socket.socket, код: str, текст: str, статус: bytes = b"I", смертельная: bool = False) -> None:
        уровень = b"FATAL" if смертельная else b"ERROR"
        тело = b"S" + уровень + b"\0V" + уровень + b"\0C" + код.encode() + b"\0M" + текст.encode("utf-8") + b"\0\0"
        s.sendall(_pg_сообщение(b"E", тело) + (b"" if смертельная else _pg_сообщение(b"Z", статус)))

    def _сеанс(self, s: socket.socket) -> None:
        # стартовое сообщение (первым может прийти SSLRequest — отвечаем «нет»)
        while True:
            длина = struct.unpack(">i", _читать(s, 4))[0]
            тело = _читать(s, длина - 4)
            код = struct.unpack(">i", тело[:4])[0]
            if код == 80877103:
                s.sendall(b"N")
                continue
            break
        части = тело[4:].split(b"\0")
        параметры = {части[i].decode(): части[i + 1].decode() for i in range(0, len(части) - 2, 2) if части[i]}
        self.старты.append(параметры)
        if self.отвергает_параметры:
            лишние = [к for к in параметры if к not in ("user", "database", "application_name", "client_encoding")]
            if лишние:
                self._ошибка(s, "08P01", f"unsupported startup parameter: {лишние[0]}", смертельная=True)
                return
        s.sendall(_pg_сообщение(b"R", struct.pack(">i", 3)))                  # просим пароль открытым текстом
        тип = _читать(s, 1)
        длина = struct.unpack(">i", _читать(s, 4))[0]
        пароль = _читать(s, длина - 4).rstrip(b"\0").decode("utf-8")
        if тип != b"p" or пароль != self.пароль or параметры.get("user") != self.пользователь:
            self._ошибка(s, "28P01", f'password authentication failed for user "{параметры.get("user", "")}"', смертельная=True)
            return
        s.sendall(_pg_сообщение(b"R", struct.pack(">i", 0))
                  + b"".join(_pg_сообщение(b"S", к.encode() + b"\0" + з.encode() + b"\0")
                             for к, з in (("client_encoding", "UTF8"), ("server_encoding", "UTF8"), ("server_version", "16.2 (подставной)"),
                                          ("integer_datetimes", "on")))
                  + _pg_сообщение(b"K", struct.pack(">ii", 4242, 777)) + _pg_сообщение(b"Z", b"I"))
        только_чтение_сеанс = параметры.get("default_transaction_read_only") == "on"
        только_чтение_транзакция = False
        в_транзакции = False
        прервана = False
        курсоры: Dict[str, Dict[str, Any]] = {}
        с = self._sqlite()
        try:
            while True:
                тип = _читать(s, 1)
                if тип == b"X":
                    return
                длина = struct.unpack(">i", _читать(s, 4))[0]
                тело = _читать(s, длина - 4)
                if тип != b"Q":
                    self._ошибка(s, "0A000", "подставной сервер понимает только простые запросы")
                    continue
                sql = тело.rstrip(b"\0").decode("utf-8")
                self.журнал.append(sql)
                низ = sql.strip().lower()
                статус = lambda: b"E" if прервана else (b"T" if в_транзакции else b"I")      # noqa: E731
                try:
                    if низ.startswith(("rollback", "commit")):
                        в_транзакции, прервана, только_чтение_транзакция = False, False, False
                        курсоры.clear()
                        s.sendall(_pg_сообщение(b"C", b"ROLLBACK\0") + _pg_сообщение(b"Z", b"I"))
                        continue
                    if прервана:
                        self._ошибка(s, "25P02", "current transaction is aborted, commands ignored until end of transaction block", b"E")
                        continue
                    if низ.startswith("begin"):
                        в_транзакции = True
                        s.sendall(_pg_сообщение(b"C", b"BEGIN\0") + _pg_сообщение(b"Z", b"T"))
                    elif низ.startswith("set "):
                        if низ.startswith("set transaction read only") and self.читает_только:
                            только_чтение_транзакция = True
                        s.sendall(_pg_сообщение(b"C", b"SET\0") + _pg_сообщение(b"Z", статус()))
                    elif низ.startswith("show "):
                        имя = низ.split()[1]
                        значение = {"transaction_read_only": "on" if (self.читает_только and (только_чтение_сеанс or только_чтение_транзакция))
                                    else "off",
                                    "server_version": "16.2 (подставной)"}.get(имя, "")
                        s.sendall(self._набор(s, [имя], [(значение,)], [25]) + _pg_сообщение(b"C", b"SHOW\0") + _pg_сообщение(b"Z", статус()))
                    elif низ.startswith("declare "):
                        м = re.match(r"declare\s+(\w+)\s+no scroll cursor without hold for\s+(.*)$", sql.strip(), re.IGNORECASE | re.DOTALL)
                        if not в_транзакции:
                            raise _Ошибка("25P01", "DECLARE CURSOR can only be used in transaction blocks")
                        if not м:
                            raise _Ошибка("42601", "syntax error at or near DECLARE")
                        колонки, строки = _выполнить_sqlite(с, _pg_в_sqlite(м.group(2)))
                        oids = [_pg_oid([r[i] for r in строки[:200]]) for i in range(len(колонки))]
                        курсоры[м.group(1)] = {"колонки": колонки, "строки": строки, "позиция": 0, "oids": oids}
                        s.sendall(_pg_сообщение(b"C", b"DECLARE CURSOR\0") + _pg_сообщение(b"Z", статус()))
                    elif низ.startswith("fetch "):
                        м = re.match(r"fetch\s+forward\s+(\d+)\s+from\s+(\w+)", низ)
                        if not м or м.group(2) not in курсоры:
                            raise _Ошибка("34000", "cursor does not exist")
                        к = курсоры[м.group(2)]
                        n = int(м.group(1))
                        порция = к["строки"][к["позиция"]:к["позиция"] + n]
                        к["позиция"] += len(порция)
                        s.sendall(self._набор(s, к["колонки"], порция, к["oids"]) + _pg_сообщение(b"C", f"FETCH {len(порция)}".encode() + b"\0")
                                  + _pg_сообщение(b"Z", статус()))
                    elif низ.startswith("close "):
                        курсоры.pop(низ.split()[1], None)
                        s.sendall(_pg_сообщение(b"C", b"CLOSE CURSOR\0") + _pg_сообщение(b"Z", статус()))
                    elif "information_schema.columns" in низ:
                        имена = re.findall(r"'([^']+)'", sql[sql.lower().find("table_schema in"):])
                        строки = [(self.схема, т, к) for т, к in _схема_sqlite(с)] if self.схема in имена else []
                        s.sendall(self._набор(s, ["table_schema", "table_name", "column_name"], строки, [25, 25, 25])
                                  + _pg_сообщение(b"C", f"SELECT {len(строки)}".encode() + b"\0") + _pg_сообщение(b"Z", статус()))
                    elif "pg_roles" in низ:
                        s.sendall(self._набор(s, ["rolsuper"], [("t" if self.суперпользователь else "f",)], [16])
                                  + _pg_сообщение(b"C", b"SELECT 1\0") + _pg_сообщение(b"Z", статус()))
                    elif "has_table_privilege" in низ:
                        s.sendall(self._набор(s, ["count"], [(self.прав_записи,)], [20]) + _pg_сообщение(b"C", b"SELECT 1\0")
                                  + _pg_сообщение(b"Z", статус()))
                    else:
                        колонки, строки = _выполнить_sqlite(с, _pg_в_sqlite(sql))
                        oids = [_pg_oid([r[i] for r in строки[:200]]) for i in range(len(колонки))]
                        s.sendall(self._набор(s, колонки, строки, oids) + _pg_сообщение(b"C", f"SELECT {len(строки)}".encode() + b"\0")
                                  + _pg_сообщение(b"Z", статус()))
                except _Ошибка as e:
                    прервана = в_транзакции
                    self._ошибка(s, e.код, e.args[0], b"E" if прервана else b"I")
                except sqlite3.Error as e:
                    прервана = в_транзакции
                    код = "42P01" if "no such table" in str(e) else "42000"
                    текст = (f'relation "{str(e).split(":")[-1].strip()}" does not exist' if код == "42P01" else str(e))
                    self._ошибка(s, код, текст, b"E" if прервана else b"I")
        finally:
            с.close()

    @staticmethod
    def _набор(s: socket.socket, колонки: List[str], строки: List[tuple], oids: List[int]) -> bytes:
        описание = struct.pack(">h", len(колонки))
        for имя, oid in zip(колонки, oids):
            описание += имя.encode("utf-8") + b"\0" + struct.pack(">ihihih", 0, 0, oid, -1, -1, 0)
        части = [_pg_сообщение(b"T", описание)]
        заголовок = struct.pack(">h", len(колонки))
        for р in строки:
            поля = [заголовок]
            for v, oid in zip(р, oids):
                б = _pg_текст(v, oid)
                поля.append(struct.pack(">i", -1) if б is None else struct.pack(">i", len(б)) + б)
            части.append(_pg_сообщение(b"D", b"".join(поля)))
        return b"".join(части)                                    # не «+=»: на сотнях тысяч строк это квадратичное копирование


class _Ошибка(Exception):
    def __init__(self, код: str, текст: str) -> None:
        super().__init__(текст)
        self.код = код


# ====================================================================== MySQL (рукопожатие v10, mysql_native_password, COM_QUERY)
def _my_пакет(номер: int, тело: bytes) -> bytes:
    return struct.pack("<I", len(тело))[:3] + bytes([номер & 0xFF]) + тело


def _my_лен(n: int) -> bytes:
    if n < 251:
        return bytes([n])
    if n < 1 << 16:
        return b"\xfc" + struct.pack("<H", n)
    if n < 1 << 24:
        return b"\xfd" + struct.pack("<I", n)[:3]
    return b"\xfe" + struct.pack("<Q", n)


def _my_строка(б: Optional[bytes]) -> bytes:
    return b"\xfb" if б is None else _my_лен(len(б)) + б


def _my_тип(значения: List[Any]) -> int:
    for v in значения:
        if v is None:
            continue
        if isinstance(v, int) and not isinstance(v, bool):
            return 8                                        # LONGLONG
        if isinstance(v, float):
            return 246                                      # NEWDECIMAL → Decimal
        if isinstance(v, str) and _ДАТА.match(v):
            return 10                                       # DATE
        return 253                                          # VAR_STRING
    return 253


class ПодставнойMySQL(_Основа):
    """Сервер с `mysql_native_password`; без поддержки шифрования (как у многих внутренних серверов)."""

    def __init__(self, путь_sqlite: Path, *, пользователь: str = "athena", пароль: str = "пароль-теста-1", читает_только: bool = True,
                 права: Optional[List[str]] = None) -> None:
        super().__init__(путь_sqlite, пользователь, пароль)
        self.читает_только = читает_только
        self.права = права if права is not None else ["GRANT SELECT ON `вуз`.* TO `athena`@`%`"]
        self.команды: List[int] = []

    def _обработчик(self):
        сервер = self

        class Обр(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                сервер._вход()
                try:
                    сервер._сеанс(self.request)
                except (ConnectionError, OSError):
                    pass
                finally:
                    сервер._выход()
        return Обр

    @staticmethod
    def _читать_пакет(s: socket.socket) -> Tuple[int, bytes]:
        голова = _читать(s, 4)
        длина = голова[0] | голова[1] << 8 | голова[2] << 16
        return голова[3], _читать(s, длина) if длина else b""

    def _ok(self, номер: int) -> bytes:
        return _my_пакет(номер, b"\x00\x00\x00" + struct.pack("<HH", 0x0002, 0))

    def _err(self, номер: int, errno: int, текст: str) -> bytes:
        return _my_пакет(номер, b"\xff" + struct.pack("<H", errno) + b"#28000" + текст.encode("utf-8"))

    def _eof(self, номер: int) -> bytes:
        return _my_пакет(номер, b"\xfe" + struct.pack("<HH", 0, 0x0002))

    def _сеанс(self, s: socket.socket) -> None:
        соль = b"abcdefghijklmnopqrst"                                          # 20 байт
        возм = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0200 | 0x2000 | 0x8000       # младшие 16 бит
        возм_ст = 0x0002 | 0x0008 | 0x0010 | 0x0020                               # MULTI_RESULTS, PLUGIN_AUTH, CONNECT_ATTRS, LENENC
        рукопожатие = (b"\x0a" + "8.0.36-подставной".encode("utf-8") + b"\0" + struct.pack("<I", 1) + соль[:8] + b"\0"
                       + struct.pack("<H", возм) + b"\x2d" + struct.pack("<H", 0x0002) + struct.pack("<H", возм_ст) + b"\x15"
                       + b"\0" * 10 + соль[8:] + b"\0" + b"mysql_native_password\0")
        s.sendall(_my_пакет(0, рукопожатие))
        номер, ответ = self._читать_пакет(s)
        возможности = struct.unpack("<I", ответ[:4])[0]
        позиция = 4 + 4 + 1 + 23
        конец = ответ.index(b"\0", позиция)
        имя = ответ[позиция:конец].decode("utf-8")
        позиция = конец + 1
        if возможности & 0x00200000:                                              # PLUGIN_AUTH_LENENC_CLIENT_DATA
            n = ответ[позиция]
            позиция += 1
        else:
            n = ответ[позиция]
            позиция += 1
        токен = ответ[позиция:позиция + n]
        позиция += n
        база = ""
        if возможности & 0x0008:
            конец = ответ.index(b"\0", позиция)
            база = ответ[позиция:конец].decode("utf-8")
        self.старты.append({"user": имя, "database": база})
        sha = lambda b: hashlib.sha1(b).digest()                                 # noqa: E731
        пароль_байты = self.пароль.encode("utf-8")
        ожидаемый = bytes(a ^ b for a, b in zip(sha(пароль_байты), sha(соль + sha(sha(пароль_байты)))))
        if имя != self.пользователь or токен != ожидаемый:
            s.sendall(self._err(номер + 1, 1045, f"Access denied for user '{имя}'@'localhost' (using password: YES)"))
            return
        s.sendall(self._ok(номер + 1))
        только_чтение = False
        с = self._sqlite()
        try:
            while True:
                номер, тело = self._читать_пакет(s)
                команда = тело[:1]
                self.команды.append(команда[0] if команда else -1)
                if команда == b"\x01":                                            # COM_QUIT
                    return
                if команда == b"\x0e":                                            # COM_PING
                    s.sendall(self._ok(1))
                    continue
                if команда != b"\x03":
                    s.sendall(self._err(1, 1047, "Unknown command"))
                    continue
                sql = тело[1:].decode("utf-8")
                self.журнал.append(sql)
                низ = sql.strip().lower()
                try:
                    if низ.startswith("set session transaction read only"):
                        только_чтение = self.читает_только
                        s.sendall(self._ok(1))
                    elif низ.startswith("set "):
                        s.sendall(self._ok(1))
                    elif низ.startswith("select @@session.transaction_read_only") or низ.startswith("select @@session.tx_read_only"):
                        s.sendall(self._результат(["v"], [(1 if только_чтение else 0,)], [8]))
                    elif низ.startswith("select version()"):
                        s.sendall(self._результат(["v"], [("8.0.36-подставной",)], [253]))
                    elif низ.startswith("show grants"):
                        s.sendall(self._результат(["Grants"], [(г,) for г in self.права], [253]))
                    elif "information_schema.columns" in низ:
                        строки = [(self.старты[-1]["database"], т, к) for т, к in _схема_sqlite(с)]
                        s.sendall(self._результат(["TABLE_SCHEMA", "TABLE_NAME", "COLUMN_NAME"], строки, [253, 253, 253]))
                    else:
                        колонки, строки = _выполнить_sqlite(с, _mysql_в_sqlite(sql))
                        типы = [_my_тип([r[i] for r in строки[:200]]) for i in range(len(колонки))]
                        s.sendall(self._результат(колонки, строки, типы))
                except sqlite3.Error as e:
                    errno, текст = (1146, f"Table 'вуз.{str(e).split(':')[-1].strip()}' doesn't exist") if "no such table" in str(e) else (1064, str(e))
                    s.sendall(_my_пакет(1, b"\xff" + struct.pack("<H", errno) + b"#42000" + текст.encode("utf-8")))
        finally:
            с.close()

    def _результат(self, колонки: List[str], строки: List[tuple], типы: List[int]) -> bytes:
        номер = 1
        части = [_my_пакет(номер, _my_лен(len(колонки)))]
        for имя, тип in zip(колонки, типы):
            номер += 1
            определение = (_my_строка(b"def") + _my_строка(b"") + _my_строка(b"t") + _my_строка(b"t") + _my_строка(имя.encode("utf-8"))
                           + _my_строка(имя.encode("utf-8")) + b"\x0c" + struct.pack("<H", 45) + struct.pack("<I", 255)
                           + bytes([тип]) + struct.pack("<H", 0) + b"\x00" + b"\x00\x00")
            части.append(_my_пакет(номер, определение))
        номер += 1
        части.append(self._eof(номер))
        for р in строки:
            номер += 1
            части.append(_my_пакет(номер, b"".join(_my_строка(None if v is None else (repr(float(v)) if (isinstance(v, float) and т == 246) else str(v)).encode("utf-8"))
                                                   for v, т in zip(р, типы))))
        номер += 1
        части.append(self._eof(номер))
        return b"".join(части)
