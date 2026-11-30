"""Конфигурация АТЛАСА — флаг подсистемы и долговечные директории.

Как все доменные модули IKI (IKI_OSINT/IKI_FININT/IKI_QUANT): по умолчанию
ВЫКЛЮЧЕНО. Флаг гейтит ИНТЕГРАЦИЮ в поток Iki: при OFF ничего из ``atlas`` не
импортируется в пайплайн, выдача платформы байт-в-байт прежняя (инвариант 1
концепции). Сама библиотека остаётся импортируемой и тестируемой автономно —
запуск регламента не трогает внешний мир и не требует узды, в отличие от QUANT.

Включается ``IKI_ATLAS=1``.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUE = ("1", "true", "on", "yes")


def atlas_default() -> bool:
    """Включён ли контур регулярной отчётности АТЛАС (флаг окружения).

    По умолчанию ВЫКЛЮЧЕН. Подсистема ведёт регулярный аналитический цикл:
    расписание → сбор → проверка → расчёт → отклонения → документ, с
    воспроизводимым архивом прогонов. См. ``CONCEPT.md``."""
    return os.environ.get("IKI_ATLAS", "").strip().lower() in _TRUE


def data_dir() -> Path:
    """Корень долговечных данных Атласа. Переопределяется ``IKI_DATA_DIR``.

    По умолчанию якорится на компоненте (``components/atlas/data``). При установке
    пакета вне editable-режима задавать ``IKI_DATA_DIR`` явно (как в market-brain)."""
    env = os.environ.get("IKI_DATA_DIR", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data"


def atlas_dir() -> Path:
    """Хранилище Атласа: леджер прогонов, регламенты, архив выдач."""
    return data_dir() / "atlas"


__all__ = ["atlas_default", "data_dir", "atlas_dir"]
