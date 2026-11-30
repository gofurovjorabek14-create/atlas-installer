"""Живые транспорты к БД клиента — недостающая «точка подключения».

Коннекторы (`base.py`) описывают КОНТРАКТ приёма, но само соединение с базой
инъектируется. Здесь — реальные транспорты: подключиться к БД клиента, выполнить
запрос, вернуть ``list[dict]``. Результат передаётся в ``IntegrationHub.sync`` как
``transport`` — дальше работает готовый governance (согласие/ToS/минимизация).

Три инварианта, на которых держится доверие клиента:

1. **Только чтение.** Транспорт отклоняет всё, кроме ``SELECT``/``WITH`` — Iki
   физически не может записать, изменить или удалить в базе клиента. Это не
   настройка прав, а проверка в коде: одна точка входа, один предикат.
2. **Границы.** Лимит строк, таймаут соединения — чтобы тяжёлый или враждебный
   запрос не подвесил ни базу клиента, ни платформу.
3. **Секреты не в коде и не в логах.** Строка подключения (DSN) берётся из
   окружения/конфига; ни DSN, ни его содержимое никуда не печатается.

sqlite доступен всегда (stdlib) — на нём весь путь тестируется офлайн. Postgres и
MySQL — через опциональные драйверы: нет драйвера → понятная ошибка, а не падение
импорта. Новая СУБД = новая ветка в ``_connect``, контракт не меняется.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import sqlite3
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse
from urllib.request import (
    HTTPRedirectHandler, Request, build_opener, urlopen,
)

#: разрешены только читающие запросы (после маскировки литералов/комментариев)
_READ_ONLY_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
#: грубая отсечка нескольких стейтментов (``;`` с непустым хвостом)
_MULTI_STATEMENT = re.compile(r";\s*\S")
#: пишущие глаголы — ищутся ЦЕЛЫМ словом ГДЕ УГОДНО в запросе (не только в
#: начале), чтобы отловить запись, спрятанную внутри CTE:
#: ``WITH t AS (DELETE FROM x RETURNING *) SELECT * FROM t`` начинается с
#: разрешённого WITH, но содержит DELETE — это запись, а не чтение.
#: ``(?!\s*\()`` — глагол, сразу за которым НЕ открывающая скобка: отличает
#: пишущий стейтмент (``REPLACE INTO t``, ``TRUNCATE TABLE t``) от одноимённой
#: читающей функции (``REPLACE(col,'-','')``, ``TRUNCATE(3.14,2)``,
#: ``INSERT(str,1,0,'x')`` — все три существуют как read-функции в SQL).
_WRITE_VERB = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|replace|merge|"
    r"grant|revoke|attach|detach|vacuum|reindex|pragma|exec|execute|call|"
    r"into)\b(?!\s*\()", re.IGNORECASE)


class QueryNotAllowed(ValueError):
    """Запрос не является читающим (SELECT/WITH) или содержит несколько операторов."""


def _mask_sql(sql: str) -> str:
    """Заменить строковые литералы и комментарии пробелами — ТОЛЬКО для проверки.

    Возвращает НЕ то, что исполняется (исполняется оригинал ``sql``), а маску той
    же длины для поиска ``;``/пишущих глаголов, не путая их с содержимым строк:
    ``SELECT * FROM t WHERE note = '; DROP TABLE x'`` не должен блокироваться (в
    литерале нет реального второго оператора), а ``'/* keep */'`` не должен
    прятать реальный комментарий. Литерал-осведомлённость — однопроходный
    автомат по ``'...'`` (с экранированием ``''``), ``"..."`` и ``--``/``/* */``."""
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "'":
            out.append(" ")
            i += 1
            while i < n:
                if sql[i] == "'" and sql[i:i + 2] != "''":
                    out.append(" ")
                    i += 1
                    break
                out.append(" " if sql[i] != "\n" else "\n")
                i += 1
            continue
        if c == '"':
            out.append(" ")
            i += 1
            while i < n and sql[i] != '"':
                out.append(" " if sql[i] != "\n" else "\n")
                i += 1
            if i < n:
                out.append(" ")
                i += 1
            continue
        if sql[i:i + 2] == "--":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
            continue
        if sql[i:i + 2] == "/*":
            j = sql.find("*/", i + 2)
            j = n if j == -1 else j + 2
            span = sql[i:j]
            out.append("".join(ch if ch == "\n" else " " for ch in span))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def ensure_read_only(sql: str) -> str:
    """Пропустить только читающий одиночный запрос. Иначе — ``QueryNotAllowed``.

    Защищает базу КЛИЕНТА: Iki читает, но не пишет. Проверка идёт по МАСКЕ
    (строки/комментарии заменены пробелами, длина сохранена), а исполняется
    оригинальный текст — поэтому ``'; DROP TABLE x'`` внутри строкового литерала
    не блокирует легальный SELECT, а пишущий глагол внутри CTE (``WITH t AS
    (DELETE …) SELECT …``) ловится, даже хотя запрос начинается с WITH."""
    if not sql or not sql.strip():
        raise QueryNotAllowed("пустой запрос")
    masked = _mask_sql(sql)
    if _MULTI_STATEMENT.search(masked):
        raise QueryNotAllowed("несколько операторов в одном запросе запрещены")
    if not _READ_ONLY_START.match(masked):
        raise QueryNotAllowed(
            "разрешено только чтение (SELECT/WITH) — Iki не пишет в базу клиента")
    if _WRITE_VERB.search(masked):
        raise QueryNotAllowed(
            "запрос содержит пишущую конструкцию (в т.ч. внутри WITH/CTE) — "
            "Iki не пишет в базу клиента")
    return sql.strip()


def _rows_to_dicts(cursor, max_rows: int) -> List[Dict[str, Any]]:
    cols = [c[0] for c in (cursor.description or [])]
    out: List[Dict[str, Any]] = []
    for row in cursor.fetchmany(max_rows):
        out.append({cols[i]: row[i] for i in range(len(cols))})
    return out


# --------------------------------------------------------------------------- sqlite
def _с_параметрами(run: Callable, dialect: str, placeholder: str) -> Callable:
    """Пометить транспорт: он принимает параметры запроса (``run(q, params)``).

    ЗАЧЕМ (09.10.2026, этап 3 ТЗ приёма): инкрементная выборка сравнивает с
    последним значением водяного знака, и это значение уходит ПАРАМЕТРОМ, а не
    вклеивается в текст запроса — склейка строки с данными из базы клиента
    открыла бы инъекцию. Диалект нужен для предела выборки (LIMIT / TOP) и
    кавычек имени колонки."""
    run.dialect = dialect
    run.placeholder = placeholder
    return run


def _с_пределом(run: Callable, max_rows: int) -> Callable:
    """Запомнить предел выборки на транспорте: ЗАМЕР 09.10.2026 (этап 3 ТЗ приёма) —
    полная синхронизация таблицы в 1 000 000 строк принимала 100 000 и молчала.
    Приём сверяет число строк с пределом и говорит об обрезке вслух."""
    run.max_rows = int(max_rows)
    return run


def _sqlite_transport(path: str, *, max_rows: int, timeout: float
                      ) -> Callable[[str], List[Dict[str, Any]]]:
    def run(query: str, params: Any = ()) -> List[Dict[str, Any]]:
        ensure_read_only(query)
        conn = sqlite3.connect(path, timeout=timeout)
        try:
            conn.execute("PRAGMA query_only = ON")      # СУБД тоже запрещает запись
            cur = conn.execute(query, tuple(params or ()))
            return _rows_to_dicts(cur, max_rows)
        finally:
            conn.close()
    return _с_параметрами(run, "sqlite", "?")


# --------------------------------------------------------------------------- postgres
def _postgres_transport(dsn: str, *, max_rows: int, timeout: float
                        ) -> Callable[[str], List[Dict[str, Any]]]:
    try:
        import psycopg                                  # psycopg 3
    except ImportError:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            "Postgres-драйвер не установлен: pip install psycopg[binary]")

    def run(query: str, params: Any = ()) -> List[Dict[str, Any]]:
        ensure_read_only(query)
        with psycopg.connect(dsn, connect_timeout=int(timeout)) as conn:
            conn.read_only = True                       # транзакция только на чтение
            with conn.cursor() as cur:
                cur.execute(query, tuple(params) if params else None)
                return _rows_to_dicts(cur, max_rows)
    return _с_параметрами(run, "postgres", "%s")


# --------------------------------------------------------------------------- mysql
def _mysql_transport(dsn: str, *, max_rows: int, timeout: float
                     ) -> Callable[[str], List[Dict[str, Any]]]:
    try:
        import pymysql                                  # pymysql
        from urllib.parse import urlparse
    except ImportError:  # pragma: no cover
        raise RuntimeError("MySQL-драйвер не установлен: pip install pymysql")

    u = urlparse(dsn)

    def run(query: str, params: Any = ()) -> List[Dict[str, Any]]:
        ensure_read_only(query)
        conn = pymysql.connect(
            host=u.hostname or "localhost", port=u.port or 3306,
            user=u.username or "", password=u.password or "",
            database=(u.path or "/").lstrip("/"), connect_timeout=int(timeout))
        try:
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute(query, tuple(params) if params else None)
                cols = [c[0] for c in (cur.description or [])]
                return [{cols[i]: r[i] for i in range(len(cols))}
                        for r in cur.fetchmany(max_rows)]
        finally:
            conn.close()
    return _с_параметрами(run, "mysql", "%s")


#: --------------------------------------------------------------------- mssql
def _mssql_transport(dsn: str, *, max_rows: int, timeout: float
                     ) -> Callable[[str], List[Dict[str, Any]]]:
    """Microsoft SQL Server -- реальный, часто встречающийся бэкенд промышленных
    исторических баз (WinCC Tag Logging, AVEVA/Wonderware Historian, PI SQL DAS
    обычно поверх MSSQL) -- без этого транспорта их каталог-записи (``industrial_iot``,
    см. ``integrations/directory.py``) были честными по описанию, но НЕ подключались
    бы на практике. ``pymssql`` (не ``pyodbc``) -- не требует отдельной установки
    системного ODBC-драйвера, тот же принцип низкого трения, что у остальных СУБД."""
    try:
        import pymssql
        from urllib.parse import urlparse
    except ImportError:  # pragma: no cover - зависит от окружения
        raise RuntimeError("MSSQL-драйвер не установлен: pip install pymssql")

    u = urlparse(dsn)

    def run(query: str, params: Any = ()) -> List[Dict[str, Any]]:
        ensure_read_only(query)   # у MSSQL нет сессионного "read only" аналога
        conn = pymssql.connect(   # postgres/mysql -- ensure_read_only здесь единственный,
            server=u.hostname or "localhost", port=str(u.port or 1433),   # но полноценный гард
            user=u.username or "", password=u.password or "",
            database=(u.path or "/").lstrip("/"),
            timeout=int(timeout), login_timeout=int(timeout))
        try:
            with conn.cursor(as_dict=True) as cur:
                cur.execute(query, tuple(params) if params else None)
                return list(cur.fetchmany(max_rows))
        finally:
            conn.close()
    return _с_параметрами(run, "mssql", "%s")


#: схема DSN → построитель транспорта
_BUILDERS = {
    "sqlite": _sqlite_transport,
    "postgres": _postgres_transport,
    "postgresql": _postgres_transport,
    "mysql": _mysql_transport,
    "mssql": _mssql_transport,
}


def sql_transport(dsn: str, *, max_rows: int = 100_000, timeout: float = 30.0
                  ) -> Callable[[str], List[Dict[str, Any]]]:
    """Построить читающий транспорт к БД клиента по строке подключения.

    Форматы DSN:
      * ``sqlite:///путь/к.db`` или просто путь к файлу ``.db`` / ``.sqlite``;
      * ``postgresql://user:pass@host:5432/db``;
      * ``mysql://user:pass@host:3306/db``;
      * ``mssql://user:pass@host:1433/db`` (WinCC/Wonderware/PI-историки, см.
        ``integrations/directory.py``, категория ``industrial_iot``).

    Возвращает вызываемое ``query -> list[dict]`` для ``IntegrationHub.sync``.
    Только чтение, с лимитом строк и таймаутом. DSN нигде не логируется.
    """
    scheme = dsn.split("://", 1)[0].lower() if "://" in dsn else ""
    if scheme == "sqlite":
        path = dsn.split("://", 1)[1].lstrip("/") or ":memory:"
        return _с_пределом(_sqlite_transport(path, max_rows=max_rows, timeout=timeout), max_rows)
    if not scheme and (dsn.endswith(".db") or dsn.endswith(".sqlite")
                       or dsn == ":memory:"):
        return _с_пределом(_sqlite_transport(dsn, max_rows=max_rows, timeout=timeout), max_rows)
    builder = _BUILDERS.get(scheme)
    if builder is None:
        raise ValueError(
            f"неизвестная СУБД в DSN (схема '{scheme}'); поддержаны: "
            "sqlite, postgresql, mysql")
    return _с_пределом(builder(dsn, max_rows=max_rows, timeout=timeout), max_rows)


# --------------------------------------------------------------------------- REST
class BlockedTarget(ValueError):
    """Адрес источника указывает во внутреннюю сеть (SSRF) — запрещено."""


def _guard_ssrf(url: str) -> None:
    """Не дать источнику указать на внутренние адреса (SSRF-защита).

    Пользователь (или тот, кто перехватил ввод) мог бы задать URL источника на
    ``127.0.0.1``, приватную сеть или облачный метадата-сервис (169.254.169.254) —
    и заставить сервер сходить к внутренним службам. Резолвим хост и запрещаем
    петлевые/приватные/link-local адреса. Разрешены только http/https."""
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        raise BlockedTarget(f"разрешены только http/https, не '{u.scheme}'")
    host = u.hostname
    if not host:
        raise BlockedTarget("пустой хост в URL")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise BlockedTarget(f"хост не резолвится: {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            raise BlockedTarget(
                f"адрес {ip} во внутренней сети — источник туда указывать нельзя")


class _GuardedRedirect(HTTPRedirectHandler):
    """Перепроверять SSRF на КАЖДОМ редиректе, а не только на исходном URL.

    Без этого источник ``http://evil/x`` мог ответить ``302`` на
    ``http://169.254.169.254/…`` или ``http://127.0.0.1/…`` — и защита исходного
    URL обходилась одной строкой. Здесь каждый переход проходит ``_guard_ssrf``, а
    при смене хоста снимается заголовок ``Authorization`` (иначе токен источника
    уехал бы на подставной хост)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _guard_ssrf(newurl)                       # внутренний адрес → BlockedTarget
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_host = urlparse(req.full_url).hostname
            if urlparse(newurl).hostname != old_host:
                new.remove_header("Authorization")   # не тащить токен на другой хост
        return new


#: единый opener с защищённым редиректом (переиспользуется между запросами)
_GUARDED_OPENER = build_opener(_GuardedRedirect())


#: кодировки, которые реально встречаются в выгрузках источников СНГ/УЗ —
#: 1С и легаси-API региона нередко отдают windows-1251, не всегда объявляя
#: это в Content-Type. UTF-8 строгий пробуется первым (не даёт ложных
#: срабатываний на настоящем UTF-8), иначе -- cp1251, иначе -- utf-8 с
#: заменой не-декодируемых байт (честно теряем нечитаемое, не всю строку).
def _decode_best_effort(raw: bytes) -> str:
    # МЕТКА ПОРЯДКА БАЙТОВ СНИМАЕТСЯ ЗДЕСЬ, И ЭТО НЕ МЕЛОЧЬ.
    #
    # Excel при «Сохранить как → CSV UTF-8» ставит в начало файла метку BOM
    # (EF BB BF). Без её снятия первый заголовок читается как «﻿номер
    # договора» и не совпадает НИ С ОДНИМ сопоставлением: первая колонка
    # файла исчезает молча, без единого признака на экране.
    #
    # Найдено проверкой на выгрузках МФО: все шесть файлов потеряли ровно
    # первую колонку, и каждый раз это был ключ — номер договора, месяц,
    # клиент. Из 6069 договоров реестра платформа опознала НОЛЬ, и экран
    # «Где течёт» писал «в выгрузке нет полей разреза» при совершенно
    # исправных данных.
    #
    # Хуже всего было расхождение двух читателей: осмотр папки
    # (local_discovery) открывает файл с ``utf-8-sig`` и метку снимает, а
    # приём не снимал. Клиенту показывалось «полей распознано 14», а
    # принималось 13, и увидеть это было неоткуда.
    if raw[:3] == b"\xef\xbb\xbf":
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp1251")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def _http_get(url: str, headers: Dict[str, str], timeout: float,
              max_bytes: int) -> str:
    _guard_ssrf(url)
    req = Request(url, headers=headers or {}, method="GET")
    with _GUARDED_OPENER.open(req, timeout=timeout) as resp:
        return _decode_best_effort(resp.read(max_bytes + 1)[:max_bytes])


def rest_transport(*, headers: Optional[Dict[str, str]] = None, timeout: float = 30.0,
                   max_bytes: int = 5_000_000,
                   fetch_fn: Optional[Callable[[str], str]] = None
                   ) -> Callable[[str], str]:
    """Живой REST-транспорт: ``url -> текст JSON`` для ``RestConnector``.

    Любой REST/HTTP-источник (API, выгрузка, вебхук-endpoint) — по URL из биндинга.
    Только GET (чтение), с таймаутом, лимитом размера и защитой от SSRF. ``fetch_fn``
    инъектируется в тестах, чтобы не ходить в сеть.

    Ключ доступа/токен передаётся заголовком (``headers``), не в URL — секрет не
    утекает в логи прокси."""
    def run(url: str) -> str:
        # SSRF-гард только на ЖИВОМ пути (реальный запрос из сервера); при
        # инъектированном fetch_fn запрос делает вызывающий, DNS резолвить не нужно.
        if fetch_fn is not None:
            return fetch_fn(url)
        return _http_get(url, headers or {}, timeout, max_bytes)
    return run


def bearer_headers(token: str) -> Dict[str, str]:
    """Заголовок авторизации из токена/ключа (Bearer). Пусто → без заголовка."""
    return {"Authorization": f"Bearer {token}"} if token else {}


# --------------------------------------------------------------------------- файл
def file_transport(*, reader: Optional[Callable[[str], str]] = None,
                   max_bytes: int = 20_000_000) -> Callable[[str], str]:
    """Файловый транспорт: ``путь -> текст`` для ``FileConnector`` (CSV/JSON).

    Читает локальный файл выгрузки. ``reader`` инъектируется в тестах. Лимит размера
    защищает от гигантских файлов."""
    from pathlib import Path

    def run(path: str) -> str:
        if reader is not None:
            return reader(path)
        p = Path(path)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"файл не найден: {path}")
        return _decode_best_effort(p.read_bytes()[:max_bytes])
    return run


# --------------------------------------------------------------------- диспетчер
def build_transport(transport_kind: str, *, secret: str = "", endpoint: str = "",
                    **kw):
    """Построить транспорт по ТИПУ КАНАЛА — универсально, вне зависимости от бренда.

    Именно это делает подключение универсальным: не «Instagram» или «Postgres», а
    ЛЮБОЙ источник данного типа канала.

      * ``sql``    → ``sql_transport(secret_as_dsn)``  (query → list[dict])
      * ``rest``   → ``rest_transport(headers=Bearer(secret))``  (url → JSON-текст)
      * ``file``   → ``file_transport()``  (путь → текст)
      * ``stream``/``memory`` → push (данные приходят в запросе, транспорт не нужен)
    """
    if transport_kind == "sql":
        return sql_transport(secret, **{k: v for k, v in kw.items()
                                        if k in ("max_rows", "timeout")})
    if transport_kind == "rest":
        return rest_transport(headers=bearer_headers(secret),
                              **{k: v for k, v in kw.items()
                                 if k in ("timeout", "max_bytes", "fetch_fn")})
    if transport_kind == "file":
        return file_transport(**{k: v for k, v in kw.items()
                                 if k in ("reader", "max_bytes")})
    if transport_kind == "odata":
        # 1С 8.3 через стандартный OData: секрет — «логин:пароль» (этап 4 ТЗ приёма)
        from .коннектор_1с import транспорт_1с
        return транспорт_1с(secret, **kw)
    if transport_kind in ("stream", "memory"):
        return None                     # push-режим: данные в запросе
    raise ValueError(f"неизвестный тип канала: {transport_kind}")


def resolve_dsn(explicit: Optional[str] = None) -> str:
    """DSN из явного аргумента или ``IKI_CLIENT_DB_DSN``. Секрет не в коде."""
    import os
    dsn = (explicit or os.environ.get("IKI_CLIENT_DB_DSN", "")).strip()
    if not dsn:
        raise ValueError("не задан DSN клиентской БД (IKI_CLIENT_DB_DSN)")
    return dsn


__all__ = ["sql_transport", "rest_transport", "file_transport", "build_transport",
           "bearer_headers", "resolve_dsn", "ensure_read_only", "QueryNotAllowed",
           "BlockedTarget"]
