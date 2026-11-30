# -*- coding: utf-8 -*-
"""Общие пути и мелочи банковской платформы (20.11.2026).

ЗАЧЕМ ОТДЕЛЬНЫЙ МОДУЛЬ. Блоков схемы десять, и каждый пишет в свою папку. Если пути считать в
каждом блоке заново, однажды агент положит пакет туда, где приём его не ищет, и конвейер честно
скажет «новых данных нет» — при том, что данные лежат рядом. Поэтому все пути живут здесь.

Переменные окружения (для тестов и для второй установки на той же машине):
  IKI_BANK_DB            — база банка-источника (по умолчанию data/банк/банк.sqlite, условная);
  IKI_BANK_PLATFORM_DIR  — папка платформы (по умолчанию data/банк/платформа).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict


def база_источника() -> Path:
    явная = os.environ.get("IKI_BANK_DB", "").strip()
    if явная:
        return Path(явная)
    from ... import config
    return config.data_dir() / "банк" / "банк.sqlite"


def корень() -> Path:
    явный = os.environ.get("IKI_BANK_PLATFORM_DIR", "").strip()
    if явный:
        п = Path(явный)
    else:
        from ... import config
        п = config.data_dir() / "банк" / "платформа"
    п.mkdir(parents=True, exist_ok=True)
    return п


def папка(имя: str) -> Path:
    п = корень() / имя
    п.mkdir(parents=True, exist_ok=True)
    return п


def витрина() -> Path:
    """Своя копия данных банка внутри Атласа: её читает расчёт, а не базу банка напрямую."""
    return папка("витрина") / "витрина.sqlite"


def записать_json(путь: Path, данные: Any) -> None:
    """Атомарная запись: сначала во временный файл, потом замена.

    Реестр моделей и состояние агента читаются экраном в любой момент; полузаписанный
    JSON на экране — это «ошибка платформы» в глазах клиента, хотя расчёт был верен.
    """
    путь.parent.mkdir(parents=True, exist_ok=True)
    врем = путь.with_suffix(путь.suffix + ".tmp")
    врем.write_text(json.dumps(данные, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(врем, путь)


def прочитать_json(путь: Path, по_умолчанию: Any = None) -> Any:
    try:
        return json.loads(Path(путь).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return по_умолчанию


def сейчас() -> float:
    return time.time()


def когда(t: float) -> str:
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(t)) if t else "—"


def мб(путь: Path) -> float:
    """Размер файла или папки в мегабайтах (0, если нет)."""
    п = Path(путь)
    if п.is_file():
        return round(п.stat().st_size / 1048576, 2)
    if п.is_dir():
        return round(sum(f.stat().st_size for f in п.rglob("*") if f.is_file()) / 1048576, 2)
    return 0.0


def пометка_времени() -> str:
    return time.strftime("%Y%m%d_%H%M%S", time.localtime()) + f"_{int((time.time() % 1) * 1000):03d}"


Словарь = Dict[str, Any]
