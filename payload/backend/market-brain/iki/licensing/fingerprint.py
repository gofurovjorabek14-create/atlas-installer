# -*- coding: utf-8 -*-
"""Отпечаток машины: чем именно опознаётся конкретный компьютер.

Задача тоньше, чем кажется. Отпечаток должен быть ОДНОВРЕМЕННО:

* **устойчивым** — перезагрузка, обновление системы, смена IP-адреса и даже
  замена диска не должны отбирать у клиента лицензию. Иначе поддержка
  захлебнётся, а клиент будет прав;
* **различающим** — копия папки на соседний компьютер обязана не совпасть.

Эти требования тянут в разные стороны, и решаются они одинаково у всех, кто
делает это всерьёз: берётся НЕСКОЛЬКО независимых признаков, и совпадения
требуется не полного, а по большинству. Заменили диск — два признака из трёх
на месте, лицензия жива. Скопировали на другую машину — не совпадает ни один.

Что берётся (по одному на каждый слой железа, чтобы они не коррелировали):

* серийный номер материнской платы либо UUID изделия из SMBIOS — привязка к
  корпусу;
* идентификатор процессора — привязка к вычислителю;
* машинный идентификатор операционной системы — привязка к установке.

Чего здесь НЕТ намеренно: MAC-адрес и имя хоста. Оба меняются программно за
минуту, и защита, стоящая на них, не стоит ничего. Ещё они меняются сами —
у ноутбука с докстанцией MAC разный в офисе и дома.

Наружу отдаётся не сырьё, а хеш: сырые серийные номера — персональные данные
о технике клиента, и хранить их в лицензии незачем.
"""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import uuid
from pathlib import Path
from typing import Dict, List, Optional

#: сколько признаков должно совпасть, чтобы машина считалась той же.
#: Два из трёх: одна деталь может смениться при ремонте, две сразу — это уже
#: другой компьютер.
REQUIRED_MATCHES = 2

#: сколько знаков показывать человеку. Полный хеш ему не нужен, а этого хватает,
#: чтобы продиктовать код по телефону и не перепутать машины.
DISPLAY_LEN = 20


#: предел ожидания одной системной команды опроса. Пять секунд, а не восемь:
#: три команды подряд по восемь -- это почти полминуты на машине, где опрос
#: подвис, и всё это время клиент смотрит на неотвечающий кабинет.
PROBE_TIMEOUT = 5.0


#: Флаги запуска дочернего процесса БЕЗ окна консоли.
#:
#: Атлас запускается как оконное приложение (pythonw, без собственной
#: консоли). Когда из такого процесса стартует консольная программа —
#: а wmic именно такая, — Windows заводит для неё conhost.exe и рисует
#: настоящее чёрное окно. Опрос делает три вызова подряд, и человек при
#: каждом запуске платформы видел три чёрных прямоугольника, мелькающих
#: поверх экрана. Ничего не сломано, но выглядит как вирус, и первое, что
#: приходит в голову владельцу, — что программа делает у него за спиной
#: что-то, чего не показывает.
#:
#: CREATE_NO_WINDOW говорит ядру не создавать консоль вовсе; STARTUPINFO с
#: SW_HIDE закрывает случай, когда флаг проигнорирован.
def _без_окна() -> dict:
    # Реализация переехала в `iki/подпроцесс.py` — один помощник на платформу:
    # четыре других места звали subprocess без него, и чёрные окна мигали
    # оттуда, пока здесь всё было чинно.
    from ..подпроцесс import без_окна
    return без_окна()


def _run(cmd: List[str], timeout: float = PROBE_TIMEOUT) -> str:
    """Выполнить системную команду и вернуть её вывод. Ошибка — пустая строка.

    Сбой опроса НЕ должен ронять запуск платформы: если признак не прочитался,
    он просто не участвует в сравнении, а решение принимается по остальным.
    """
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout, **_без_окна())
        return (out.stdout or "").strip()
    except Exception:
        return ""


def _wmic_value(section: str, field: str) -> str:
    raw = _run(["wmic", section, "get", field])
    lines = [l.strip() for l in raw.splitlines()[1:] if l.strip()]
    return lines[0] if lines else ""


def _windows_parts() -> Dict[str, str]:
    return {
        "board": _wmic_value("baseboard", "serialnumber")
                 or _wmic_value("csproduct", "uuid"),
        "cpu": _wmic_value("cpu", "processorid"),
        "os": _wmic_value("csproduct", "uuid"),
    }


def _macos_parts() -> Dict[str, str]:
    raw = _run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"])
    board = serial = ""
    for line in raw.splitlines():
        if "IOPlatformUUID" in line and '"' in line:
            board = line.rsplit('"', 2)[-2]
        elif "IOPlatformSerialNumber" in line and '"' in line:
            serial = line.rsplit('"', 2)[-2]
    return {"board": serial, "cpu": platform.processor() or "", "os": board}


def _linux_parts() -> Dict[str, str]:
    def read(path: str) -> str:
        try:
            return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return ""
    return {
        "board": read("/sys/class/dmi/id/board_serial")
                 or read("/sys/class/dmi/id/product_uuid"),
        "cpu": read("/proc/cpuinfo").split("\n")[0] if read("/proc/cpuinfo") else "",
        "os": read("/etc/machine-id") or read("/var/lib/dbus/machine-id"),
    }


def fingerprint_parts() -> Dict[str, str]:
    """Три признака машины, каждый уже в виде хеша.

    Хешируются ПООТДЕЛЬНО, а не вместе: только так возможна проверка «совпало
    два из трёх». Общий хеш давал бы единственный ответ «да/нет», и любая
    замена детали означала бы потерю лицензии.
    """
    system = platform.system().lower()
    if system == "windows":
        raw = _windows_parts()
    elif system == "darwin":
        raw = _macos_parts()
    else:
        raw = _linux_parts()

    # запасной признак: если системные опросы не дали ничего (урезанный
    # контейнер, отсутствующие права), берётся хотя бы адрес узла — слабо, но
    # лучше пустоты, и в лицензии это будет видно
    if not any(raw.values()):
        raw = {"board": str(uuid.getnode()), "cpu": platform.machine(),
               "os": platform.node()}

    out: Dict[str, str] = {}
    for key, value in raw.items():
        value = (value or "").strip()
        out[key] = (hashlib.sha256(("iki-fp-" + key + "-" + value)
                                   .encode("utf-8")).hexdigest()
                    if value else "")
    return out


def machine_fingerprint(parts: Optional[Dict[str, str]] = None) -> str:
    """Короткий код машины для человека: его диктуют при выпуске лицензии."""
    parts = parts if parts is not None else fingerprint_parts()
    joined = "|".join(parts.get(k, "") for k in sorted(parts))
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest().upper()
    body = digest[:DISPLAY_LEN]
    return "-".join(body[i:i + 5] for i in range(0, len(body), 5))


def matches(licensed: Dict[str, str], current: Optional[Dict[str, str]] = None,
            required: int = REQUIRED_MATCHES) -> bool:
    """Та же ли это машина. Совпадения требуется по большинству признаков.

    Пустые признаки не засчитываются ни за совпадение, ни за расхождение:
    признак, который не удалось прочитать, ничего не доказывает в обе стороны.
    """
    current = current if current is not None else fingerprint_parts()
    hits = sum(1 for key, value in (licensed or {}).items()
               if value and current.get(key) == value)
    available = sum(1 for key, value in (licensed or {}).items()
                    if value and current.get(key))
    return hits >= min(required, max(1, available))


__all__ = ["fingerprint_parts", "machine_fingerprint", "matches",
           "REQUIRED_MATCHES", "DISPLAY_LEN", "PROBE_TIMEOUT"]
