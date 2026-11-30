# -*- coding: utf-8 -*-
"""Запуск дочерних программ БЕЗ чёрного окна — один помощник на платформу.

ЗАЧЕМ. Атлас работает как оконное приложение (pythonw, без своей консоли).
Когда из него стартует консольная программа — tasklist, wmic, icacls,
powershell, openssl, — Windows заводит для неё conhost и рисует настоящее
чёрное окно на долю секунды. Владелец видел, как «терминал сам включается и
выключается», и первое, что приходит в голову, — программа делает за спиной
то, чего не показывает.

Помощник существовал в `licensing/fingerprint.py`, но остальные четыре
места вызывали `subprocess` без него — каждое было написано в своё время и
про соседа не знало. Теперь помощник один, и у каждого вызова дочерней
программы в платформе он обязан стоять (`tests/test_bez_chyornogo_okna.py`
сторожит это по тексту модулей).
"""
from __future__ import annotations

import os
import subprocess
from typing import Dict


def без_окна() -> Dict[str, object]:
    """Именованные аргументы для `subprocess.run/Popen`: не создавать
    консоль (CREATE_NO_WINDOW) и на всякий случай прятать окно (SW_HIDE) —
    флаг иногда игнорируется, если дочерняя программа сама открывает консоль."""
    if os.name != "nt":
        return {}
    настройки: Dict[str, object] = {"creationflags": 0x08000000}   # CREATE_NO_WINDOW
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        настройки["startupinfo"] = si
    except Exception:                                        # noqa: BLE001
        pass
    return настройки


__all__ = ["без_окна"]
