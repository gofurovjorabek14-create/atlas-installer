# -*- coding: utf-8 -*-
"""Живые PostgreSQL и MariaDB для проверки прямого чтения базы вуза НАСТОЯЩИМ сервером (11.10.2026).

Подставные серверы (`_вуз_фальшивая_субд.py`) исполняют SQL в SQLite и потому не доказывают, что настоящая СУБД поймёт запросы
диалекта. Здесь сервер настоящий: официальные двоичные сборки PostgreSQL (EDB) и MariaDB, распакованные в
`C:\\Iki\\db-servers-for-tests\\` (или в папки из `IKI_TEST_PG_DIR`, `IKI_TEST_MARIADB_DIR`). Нет сборки — тесты пропускаются.

Серверы слушают ТОЛЬКО 127.0.0.1 на свободном порту, работают во временной папке с тестовыми данными (малый университет тестов) и
останавливаются в конце. Наружу ничего не открывается, настоящих данных нет."""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import shutil
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

КОРЕНЬ_ДЕРЕВА = Path(__file__).resolve().parents[1]                               # backend/market-brain
ПАПКА_СЕРВЕРОВ = Path(os.environ.get("IKI_TEST_DB_SERVERS") or (КОРЕНЬ_ДЕРЕВА.parents[2] / "db-servers-for-tests"))
ПАРОЛЬ_АДМИНА = "admin-test-pw-1"                                                   # ASCII: его передают в командной строке (кодировка консоли Windows)
ПАРОЛЬ_ЧТЕНИЯ = "читатель-пароль-тест-2"
ПАРОЛЬ_ЗАПИСИ = "писатель-пароль-тест-3"
_БЕЗ_ОКНА = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: столбцы стенда, которые у настоящей базы вуза бывают булевыми / датами / числами без дробной части
ФЛАГИ = {"present", "excused", "held", "debt"}
ДАТЫ = {"start_date", "end_date", "session_start", "session_end", "retake_start", "retake_end", "date", "due_date", "paid_date"}
ТОЧНЫЕ_ЧИСЛА = {("student", "id")}                                                  # numeric(18,0): драйвер вернёт Decimal


def _найти(имена: List[str], явный: Optional[str], шаблон: str) -> Optional[Path]:
    корни = [Path(явный)] if явный else sorted(ПАПКА_СЕРВЕРОВ.glob(шаблон))
    for к in корни:
        for кандидат in [к, *[p for p in к.glob("*") if p.is_dir()]]:
            if any((кандидат / "bin" / н).is_file() for н in имена):
                return кандидат
    return None


def найти_postgres() -> Optional[Path]:
    return _найти(["initdb.exe", "initdb"], os.environ.get("IKI_TEST_PG_DIR"), "postgresql-*")


def найти_mariadb() -> Optional[Path]:
    return _найти(["mysqld.exe", "mariadbd.exe", "mysqld"], os.environ.get("IKI_TEST_MARIADB_DIR"), "mariadb-*")


def свободный_порт() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _запустить(команда: List[str], **kw: Any) -> subprocess.CompletedProcess:
    """Вывод — в файл, а не в канал: `pg_ctl start` оставляет серверу унаследованные дескрипторы, и `capture_output` на Windows ждал бы
    закрытия канала, то есть остановки самого сервера."""
    import tempfile
    with tempfile.TemporaryFile() as вывод:
        r = subprocess.run(команда, stdin=subprocess.DEVNULL, stdout=вывод, stderr=subprocess.STDOUT, creationflags=_БЕЗ_ОКНА, **kw)
        вывод.seek(0)
        текст = вывод.read().decode("utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"{Path(команда[0]).name} завершился с кодом {r.returncode}: {текст[-1800:]}")
    return subprocess.CompletedProcess(команда, r.returncode, текст, "")


# ====================================================================== сертификаты для проверки шифрования
def выпустить_сертификаты(папка: Path) -> Dict[str, Path]:
    """Корневой сертификат (ca.pem) и серверный (server.crt/server.key) с именами localhost и 127.0.0.1; настоящая библиотека
    cryptography, ничего не скачивается."""
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    def ключ():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    сейчас = dt.datetime.now(dt.timezone.utc)
    ка, сервер = ключ(), ключ()
    имя_ка = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Athena test CA")])
    сертификат_ка = (x509.CertificateBuilder().subject_name(имя_ка).issuer_name(имя_ка).public_key(ка.public_key())
                     .serial_number(x509.random_serial_number()).not_valid_before(сейчас - dt.timedelta(minutes=5))
                     .not_valid_after(сейчас + dt.timedelta(days=2))
                     .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                     .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                                  key_encipherment=False, data_encipherment=False, key_agreement=False, encipher_only=False,
                                                  decipher_only=False), critical=True)
                     .sign(ка, hashes.SHA256()))
    имя_сервера = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    сертификат_сервера = (x509.CertificateBuilder().subject_name(имя_сервера).issuer_name(имя_ка).public_key(сервер.public_key())
                          .serial_number(x509.random_serial_number()).not_valid_before(сейчас - dt.timedelta(minutes=5))
                          .not_valid_after(сейчас + dt.timedelta(days=2))
                          .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                                      x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
                          .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                          .sign(ка, hashes.SHA256()))
    папка.mkdir(parents=True, exist_ok=True)
    итог = {"ca": папка / "ca.pem", "cert": папка / "server.crt", "key": папка / "server.key"}
    итог["ca"].write_bytes(сертификат_ка.public_bytes(serialization.Encoding.PEM))
    итог["cert"].write_bytes(сертификат_сервера.public_bytes(serialization.Encoding.PEM))
    итог["key"].write_bytes(сервер.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                                 serialization.NoEncryption()))
    чужой = ключ()                                                                 # корень, которому сервер НЕ доверяет — для отказа
    имя_чужого = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Чужой корень")])
    сертификат_чужого = (x509.CertificateBuilder().subject_name(имя_чужого).issuer_name(имя_чужого).public_key(чужой.public_key())
                         .serial_number(x509.random_serial_number()).not_valid_before(сейчас - dt.timedelta(minutes=5))
                         .not_valid_after(сейчас + dt.timedelta(days=2))
                         .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(чужой, hashes.SHA256()))
    итог["чужой_ca"] = папка / "чужой_ca.pem"
    итог["чужой_ca"].write_bytes(сертификат_чужого.public_bytes(serialization.Encoding.PEM))
    return итог


# ====================================================================== данные стенда → типизированные таблицы настоящей СУБД
def таблицы_стенда(путь_sqlite: Path) -> List[Tuple[str, List[Tuple[str, str]], List[tuple]]]:
    c = sqlite3.connect(str(путь_sqlite))
    try:
        итог = []
        for (имя,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"):
            колонки = [(р[1], р[2].upper()) for р in c.execute(f'PRAGMA table_info("{имя}")')]
            строки = c.execute(f'SELECT * FROM "{имя}"').fetchall()
            итог.append((имя, колонки, строки))
        return итог
    finally:
        c.close()


def _тип_pg(таблица: str, столбец: str, тип: str) -> str:
    if столбец in ФЛАГИ:
        return "boolean"
    if столбец in ДАТЫ:
        return "date"
    if (таблица, столбец) in ТОЧНЫЕ_ЧИСЛА:
        return "numeric(18,0)"
    return {"INTEGER": "integer", "REAL": "numeric(12,3)"}.get(тип, "text")


def _тип_mysql(таблица: str, столбец: str, тип: str) -> str:
    if столбец in ФЛАГИ:
        return "tinyint(1)"
    if столбец in ДАТЫ:
        return "date"
    if (таблица, столбец) in ТОЧНЫЕ_ЧИСЛА:
        return "decimal(18,0)"
    return {"INTEGER": "int", "REAL": "decimal(12,3)"}.get(тип, "varchar(200)")


def загрузить_в_postgres(подкл, путь_sqlite: Path) -> Dict[str, int]:
    """CREATE TABLE с настоящими типами (boolean, date, numeric) и COPY; подкл — соединение pg8000 владельца базы."""
    курсор = подкл.cursor()
    счёт: Dict[str, int] = {}
    for имя, колонки, строки in таблицы_стенда(путь_sqlite):
        определения = ", ".join(f'"{к}" {_тип_pg(имя, к, т)}' for к, т in колонки)
        курсор.execute(f'CREATE TABLE "{имя}" ({определения})')
        буфер = io.StringIO()
        писатель = csv.writer(буфер, lineterminator="\n")
        for р in строки:
            писатель.writerow(["" if v is None else (("t" if v else "f") if к in ФЛАГИ else v) for (к, _), v in zip(колонки, р)])
        буфер.seek(0)
        курсор.execute(f'COPY "{имя}" FROM STDIN WITH (FORMAT csv)', stream=буфер)
        счёт[имя] = len(строки)
    курсор.execute('CREATE INDEX ix_att_l ON attendance(lesson_id)')
    курсор.execute('CREATE INDEX ix_lesson_s ON lesson(semester_id)')
    подкл.commit()
    return счёт


def загрузить_в_mysql(подкл, путь_sqlite: Path) -> Dict[str, int]:
    курсор = подкл.cursor()
    счёт: Dict[str, int] = {}
    for имя, колонки, строки in таблицы_стенда(путь_sqlite):
        определения = ", ".join(f"`{к}` {_тип_mysql(имя, к, т)}" for к, т in колонки)
        курсор.execute(f"CREATE TABLE `{имя}` ({определения}) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
        вставка = f"INSERT INTO `{имя}` VALUES ({','.join(['%s'] * len(колонки))})"
        for i in range(0, len(строки), 20_000):
            курсор.executemany(вставка, [tuple(None if v is None else (int(v) if к in ФЛАГИ else v) for (к, _), v in zip(колонки, р))
                                         for р in строки[i:i + 20_000]])
        счёт[имя] = len(строки)
    курсор.execute("CREATE INDEX ix_att_l ON attendance(lesson_id)")
    курсор.execute("CREATE INDEX ix_lesson_s ON lesson(semester_id)")
    подкл.commit()
    return счёт


# ====================================================================== PostgreSQL
class ЖивойPostgres:
    """Настоящий PostgreSQL: `initdb`, `pg_ctl start`; роли `postgres` (суперпользователь), `athena_w` (владелец, может писать),
    `athena_ro` (только SELECT). База `vuz`."""

    def __init__(self, корень: Path, работа: Path, *, шифрование: Optional[Dict[str, Path]] = None) -> None:
        self.корень, self.работа, self.сертификаты = Path(корень), Path(работа), шифрование
        self.порт = свободный_порт()
        self.данные = self.работа / "data"                 # только ASCII: initdb на Windows ломается на русских именах каталога
        self.журнал = self.работа / "postgres.log"
        self.база = "vuz"

    def _bin(self, имя: str) -> str:
        return str(self.корень / "bin" / (имя + (".exe" if os.name == "nt" else "")))

    def запустить(self) -> "ЖивойPostgres":
        self.работа.mkdir(parents=True, exist_ok=True)
        файл_пароля = self.работа / "pw.txt"
        файл_пароля.write_text(ПАРОЛЬ_АДМИНА, encoding="utf-8")
        # Только что записанный файл на Windows иногда ненадолго занят (антивирус сканирует новые файлы), и initdb отвечает «Permission denied»
        # на чтение pw.txt — так упал итоговый прогон 11.10.2026 (9 тестов PostgreSQL на установке модуля). Повторяем с паузой; другие ошибки
        # поднимаются сразу.
        for попытка in range(6):
            try:
                _запустить([self._bin("initdb"), "-D", str(self.данные), "-U", "postgres", "--auth=scram-sha-256", f"--pwfile={файл_пароля}",
                            "-E", "UTF8", "--locale=C", "--no-sync"])
                break
            except RuntimeError as e:
                if попытка == 5 or "Permission denied" not in str(e):
                    raise
                shutil.rmtree(self.данные, ignore_errors=True)               # initdb мог успеть создать каталог до отказа
                time.sleep(1.0 + попытка)
        настройки = [f"port = {self.порт}", "listen_addresses = '127.0.0.1'", "fsync = off", "synchronous_commit = off",
                     "full_page_writes = off", "max_connections = 40", "shared_buffers = 64MB", "log_statement = 'none'"]
        if self.сертификаты:
            for к, имя in (("cert", "server.crt"), ("key", "server.key"), ("ca", "ca.pem")):
                (self.данные / имя).write_bytes(self.сертификаты[к].read_bytes())
            настройки += ["ssl = on", "ssl_cert_file = 'server.crt'", "ssl_key_file = 'server.key'", "ssl_ca_file = ''"]
        with open(self.данные / "postgresql.conf", "a", encoding="utf-8") as f:
            f.write("\n" + "\n".join(настройки) + "\n")
        _запустить([self._bin("pg_ctl"), "start", "-D", str(self.данные), "-l", str(self.журнал), "-w", "-t", "90"])
        return self

    def админ(self):
        import pg8000.dbapi as pg
        return pg.connect(user="postgres", password=ПАРОЛЬ_АДМИНА, host="127.0.0.1", port=self.порт, database="postgres", ssl_context=False)

    def подготовить(self, путь_sqlite: Path) -> Dict[str, int]:
        import pg8000.dbapi as pg
        a = self.админ()
        a.autocommit = True
        c = a.cursor()
        c.execute(f"CREATE ROLE athena_w LOGIN PASSWORD '{ПАРОЛЬ_ЗАПИСИ}'")
        c.execute(f"CREATE ROLE athena_ro LOGIN PASSWORD '{ПАРОЛЬ_ЧТЕНИЯ}'")
        c.execute(f"CREATE DATABASE {self.база} OWNER athena_w ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C'")
        a.close()
        w = pg.connect(user="athena_w", password=ПАРОЛЬ_ЗАПИСИ, host="127.0.0.1", port=self.порт, database=self.база, ssl_context=False)
        счёт = загрузить_в_postgres(w, путь_sqlite)
        w.cursor().execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO athena_ro")
        w.commit()
        w.close()
        return счёт

    def dsn(self, хост: str = "127.0.0.1", **q: Any) -> str:
        from urllib.parse import urlencode
        return f"postgresql://{хост}:{self.порт}/{self.база}" + ("?" + urlencode(q) if q else "")

    def остановить(self) -> None:
        try:
            _запустить([self._bin("pg_ctl"), "stop", "-D", str(self.данные), "-m", "immediate", "-w", "-t", "60"])
        except RuntimeError:
            pass


# ====================================================================== MariaDB
class ЖивойMariaDB:
    """Настоящий MariaDB: `mariadb-install-db`, `mysqld`; пользователи `root`, `athena_w` (владелец), `athena_ro` (только SELECT)."""

    def __init__(self, корень: Path, работа: Path, *, шифрование: Optional[Dict[str, Path]] = None) -> None:
        self.корень, self.работа, self.сертификаты = Path(корень), Path(работа), шифрование
        self.порт = свободный_порт()
        self.данные = self.работа / "data"                 # только ASCII: initdb на Windows ломается на русских именах каталога
        self.журнал = self.работа / "mariadb.log"
        self.база = "vuz"
        self._процесс: Optional[subprocess.Popen] = None

    def _bin(self, *имена: str) -> str:
        for н in имена:
            for расширение in (".exe", ""):
                п = self.корень / "bin" / (н + расширение)
                if п.is_file():
                    return str(п)
        raise FileNotFoundError(имена)

    def запустить(self) -> "ЖивойMariaDB":
        self.работа.mkdir(parents=True, exist_ok=True)
        _запустить([self._bin("mariadb-install-db", "mysql_install_db"), f"--datadir={self.данные}", f"--password={ПАРОЛЬ_АДМИНА}",
                    f"--port={self.порт}"])
        ini = next(self.данные.glob("my.ini"), None) or next(self.данные.glob("*.cnf"), None)
        доп = ["--bind-address=127.0.0.1", f"--port={self.порт}", "--innodb-flush-log-at-trx-commit=0", "--skip-log-bin",
               "--innodb-buffer-pool-size=96M", "--max-connections=40", "--character-set-server=utf8mb4"]
        if self.сертификаты:
            доп += [f"--ssl-ca={self.сертификаты['ca'].as_posix()}", f"--ssl-cert={self.сертификаты['cert'].as_posix()}",
                    f"--ssl-key={self.сертификаты['key'].as_posix()}"]
        команда = [self._bin("mariadbd", "mysqld")] + ([f"--defaults-file={ini}"] if ini else [f"--datadir={self.данные}"]) + доп + ["--console"]
        self._лог = open(self.журнал, "wb")
        self._процесс = subprocess.Popen(команда, stdout=self._лог, stderr=subprocess.STDOUT, creationflags=_БЕЗ_ОКНА)
        import pymysql
        t = time.time()
        последняя: Optional[BaseException] = None
        while time.time() - t < 90:
            if self._процесс.poll() is not None:
                raise RuntimeError("mysqld завершился: " + self.журнал.read_text(encoding="utf-8", errors="replace")[-1500:])
            try:
                pymysql.connect(host="127.0.0.1", port=self.порт, user="root", password=ПАРОЛЬ_АДМИНА, connect_timeout=2).close()
                return self
            except Exception as e:                                                 # noqa: BLE001
                последняя = e
                time.sleep(0.5)
        raise RuntimeError(f"MariaDB не поднялся за 90 с (последняя ошибка входа: {последняя!r}): "
                           + self.журнал.read_text(encoding="utf-8", errors="replace")[-800:])

    def админ(self):
        import pymysql
        return pymysql.connect(host="127.0.0.1", port=self.порт, user="root", password=ПАРОЛЬ_АДМИНА, autocommit=True)

    def подготовить(self, путь_sqlite: Path) -> Dict[str, int]:
        import pymysql
        a = self.админ()
        c = a.cursor()
        c.execute(f"CREATE DATABASE {self.база} CHARACTER SET utf8mb4")
        c.execute(f"CREATE USER 'athena_w'@'%' IDENTIFIED BY '{ПАРОЛЬ_ЗАПИСИ}'")
        c.execute(f"CREATE USER 'athena_ro'@'%' IDENTIFIED BY '{ПАРОЛЬ_ЧТЕНИЯ}'")
        c.execute(f"GRANT ALL PRIVILEGES ON {self.база}.* TO 'athena_w'@'%'")
        a.close()
        w = pymysql.connect(host="127.0.0.1", port=self.порт, user="athena_w", password=ПАРОЛЬ_ЗАПИСИ.encode("utf-8"), database=self.база, autocommit=False)
        счёт = загрузить_в_mysql(w, путь_sqlite)
        w.close()
        a = self.админ()
        a.cursor().execute(f"GRANT SELECT ON {self.база}.* TO 'athena_ro'@'%'")
        a.close()
        return счёт

    def dsn(self, хост: str = "127.0.0.1", **q: Any) -> str:
        from urllib.parse import urlencode
        return f"mysql://{хост}:{self.порт}/{self.база}" + ("?" + urlencode(q) if q else "")

    def остановить(self) -> None:
        if self._процесс is None:
            return
        try:
            _запустить([self._bin("mariadb-admin", "mysqladmin"), "-h127.0.0.1", f"-P{self.порт}", "-uroot", f"-p{ПАРОЛЬ_АДМИНА}", "shutdown"],
                       timeout=60)
        except Exception:                                                          # noqa: BLE001
            pass
        try:
            self._процесс.wait(timeout=30)
        except Exception:                                                          # noqa: BLE001
            self._процесс.kill()
        try:
            self._лог.close()
        except Exception:                                                          # noqa: BLE001
            pass
