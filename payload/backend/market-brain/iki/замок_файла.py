# -*- coding: utf-8 -*-
"""Межпроцессный замок и атомарная запись JSON-файлов состояния.

ЗАЧЕМ (07.10.2026, ревью ретро_проверка/РЕВЬЮ_ПРОДУКТА_07102026.md, дефект 3).
Пакеты самоулучшения и ``агенты.json`` правятся «прочитать → изменить →
записать» из ДВУХ процессов: сервер экрана (POST /api/self-improve/run, откат)
и сборка геостратегии (``шаг_автопилота`` в отдельном процессе). Замок потоков
(``threading.Lock``) действует только внутри одного процесса, а общий
``<имя>.tmp`` у двух писателей давал потерянную версию или ``PermissionError``
на ``os.replace`` в Windows.

Здесь три вещи:

* :class:`ФайловыйЗамок` — повторно входимый (в одном потоке) замок на
  процесс И на файловую систему: файл-замок создаётся режимом O_EXCL, в нём
  pid и время. Брошенный замок (процесс умер или замок старше срока)
  снимается, поэтому упавшая сборка не запирает пакеты навсегда;
* :func:`взять` / :func:`отпустить` — то же без ожидания и без привязки к
  потоку: для «круг уже идёт в другом процессе», где замок берёт поток
  запроса, а снимает фоновый;
* :func:`записать_атомарно` — временный файл с уникальным именем
  (pid + uuid) и ``os.replace`` с повтором на ``PermissionError`` (Windows:
  читатель держит файл открытым долю секунды).
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional, Union

Путь = Union[str, Path]


def _жив(pid: int) -> bool:
    """Жив ли процесс. ЗАЧЕМ не ``os.kill(pid, 0)``: в Windows сигнал 0 — это
    CTRL_C_EVENT, проверка жизни превратилась бы в убийство."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                код = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(код)):
                    return True
                return код.value == 259                     # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:                                    # noqa: BLE001
            return True                                      # не знаем — считаем живым
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _брошен(путь: Path, устаревает: float) -> bool:
    try:
        ст = путь.stat()
    except OSError:
        return False
    if time.time() - ст.st_mtime > устаревает:
        return True
    try:
        pid = int((путь.read_text(encoding="utf-8").split() or ["0"])[0])
    except (OSError, ValueError):
        # Только что созданный, ещё пустой файл — не брошен (дадим секунду).
        return time.time() - ст.st_mtime > 2.0
    return not _жив(pid)


def взять(путь: Путь, *, устаревает: float = 60.0) -> bool:
    """Занять файл-замок без ожидания. ``True`` — занят нами."""
    п = Path(путь)
    try:
        п.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    for _ in range(2):
        try:
            сд = os.open(str(п), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _брошен(п, устаревает):
                try:
                    п.unlink()
                except OSError:
                    return False
                continue
            return False
        except OSError:
            return False
        try:
            os.write(сд, f"{os.getpid()} {time.time():.3f}".encode("ascii"))
        finally:
            os.close(сд)
        return True
    return False


def отпустить(путь: Путь, *, попыток: int = 40) -> None:
    """Снять файл-замок.

    ЗАЧЕМ повтор (07.10.2026, перенос на новый ПК, полный прогон: падал
    ``test_два_процесса_не_теряют_версии_пакета`` 3 раза из 3, ровно через 60 с).
    В Windows файл нельзя удалить, пока другой процесс держит его открытым, а
    второй писатель каждые 20 мс читает замок (``_брошен`` смотрит pid). Удаление
    в эту долю секунды отказывало ``PermissionError``, ошибка молча глоталась — и
    замок оставался с pid ЖИВОГО процесса, который сам уже считал его снятым.
    Такой замок не снимает никто: «брошенным» он не считается (процесс жив,
    срок 180 с не вышел), и оба писателя ждали по 60 с до ``TimeoutError``.
    Воспроизведено: у процесса-владельца 1 неудачное удаление, после чего оба
    процесса упали, в файле остался его pid. На медленном старом ПК гонка
    попадала реже. Читатель держит файл миллисекунды — повтора до ~2 с хватает."""
    п = Path(путь)
    for i in range(попыток):
        try:
            п.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if i == попыток - 1:
                return
            time.sleep(0.05)
        except OSError:
            return


class ФайловыйЗамок:
    """Замок «один писатель на все процессы», повторно входимый в потоке.

    ``путь`` — файл-замок или функция, возвращающая его (каталог данных может
    смениться между вызовами — в проверках так и бывает). Не дождались за
    ``ожидание`` секунд — ``TimeoutError``: записать без замка значит снова
    потерять чужую версию, а явная ошибка видна в журнале круга."""

    # 60 с ожидания (было 15): на слабой машине клиента под нагрузкой чужая
    # запись пакета длится дольше, и второй процесс сдавался раньше времени
    # (07.10.2026, полный прогон тестов). Брошенным замок считается через
    # 180 с — заведомо дольше ожидания, чтобы живую долгую запись не сломать.
    def __init__(self, путь: Union[Путь, Callable[[], Путь]], *, ожидание: float = 60.0,
                 устаревает: float = 180.0) -> None:
        self._путь = путь
        self.ожидание = ожидание
        self.устаревает = устаревает
        self._потоки = threading.RLock()
        self._глубина = 0
        self._занятый: Optional[Path] = None

    def _где(self) -> Path:
        return Path(self._путь() if callable(self._путь) else self._путь)

    def __enter__(self) -> "ФайловыйЗамок":
        self._потоки.acquire()
        if self._глубина:
            self._глубина += 1
            return self
        п = self._где()
        предел = time.monotonic() + self.ожидание
        while not взять(п, устаревает=self.устаревает):
            if time.monotonic() >= предел:
                self._потоки.release()
                raise TimeoutError(f"файл занят другим процессом: {п.name}")
            time.sleep(0.02)
        self._занятый = п
        self._глубина = 1
        return self

    def __exit__(self, *_a) -> None:
        try:
            self._глубина -= 1
            if self._глубина == 0 and self._занятый is not None:
                отпустить(self._занятый)
                self._занятый = None
        finally:
            self._потоки.release()


def записать_атомарно(путь: Путь, текст: str, *, попыток: int = 6) -> None:
    """Записать файл целиком: уникальный временный рядом + ``os.replace``.

    Уникальное имя (pid + uuid) — чтобы два писателя не делили один ``.tmp``;
    повтор на ``PermissionError`` — Windows не даёт заменить файл, пока его
    держит читатель."""
    п = Path(путь)
    п.parent.mkdir(parents=True, exist_ok=True)
    врем = п.with_name(f"{п.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    врем.write_text(текст, encoding="utf-8")
    try:
        for i in range(попыток):
            try:
                os.replace(врем, п)
                return
            except PermissionError:
                if i == попыток - 1:
                    raise
                time.sleep(0.05 * (i + 1))
    finally:
        if врем.exists():
            try:
                врем.unlink()
            except OSError:
                pass


__all__ = ["ФайловыйЗамок", "взять", "отпустить", "записать_атомарно"]
