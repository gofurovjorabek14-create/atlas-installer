# -*- coding: utf-8 -*-
"""Собрать папку банковской поставки Атласа для разработчиков (28.11.2026).

Источник кода — дерево C:\\Iki\\Atlas-1004 (новее установленной копии: там
банковская платформа 20.11). Источник окружения, модели и оболочки окна —
установленная копия %LOCALAPPDATA%\\Atlas (в дереве нет .venv и models).

НЕ ЕДЕТ (решение владельца 28.11 + CLAUDE.md дерева):
  * госконтур: Метатрон и его подконтуры (finint, linkgraph, integrity, osint,
    sovereign), кабинет app_metatron.html, run_metatron.bat;
  * вуз, аудитории, геостратегия, спутник, сон, сканы — не нужны банку;
  * data целиком, кроме условной банковской базы и двух каталогов продукта;
  * data\\ключи (секретное зерно лицензий), keys, ключи платформы банка;
  * исследования (ретро_проверка, кроме трёх банковских сценариев), хроника,
    ПЕРЕДАЧА, внутренние заметки, черновые скрипты, кэш.
"""
import os
import re
import shutil
import sys
from pathlib import Path

ДЕРЕВО = Path(r"C:\Iki\Atlas-1004")
УСТАНОВЛЕННАЯ = Path(os.environ["LOCALAPPDATA"]) / "Atlas"
ЦЕЛЬ = Path(r"C:\Iki\Сборка-Атлас-Банк\stage")

ИСКЛЮЧИТЬ_ПАКЕТЫ = {"metatron", "finint", "linkgraph", "integrity", "osint",
                    "sovereign", "вуз", "аудитории", "геостратегия", "спутник",
                    "сон", "сканы"}
ИСКЛЮЧИТЬ_ВЕБ = {"app_metatron.html", "app_university.html", "athena_widget.js"}
ФАЙЛЫ_КОРНЯ_ДВИЖКА = {"start_pc.py", "conftest.py", "envcheck.py", "main.py",
                      "pyproject.toml", "run_demo.py"}
ФАЙЛЫ_КОРНЯ_ПРОДУКТА = ["Atlas.exe", "Microsoft.Web.WebView2.Core.dll",
                        "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll",
                        "MicrosoftEdgeWebview2Setup.exe", "atlas.ico", "значок.png",
                        "run_atlas.bat", "Диагностика-Atlas.ps1"]
БАНК_СЦЕНАРИИ = ["собрать_банк.py", "собрать_банк_абс.py",
                 "проверка_как_настоящий_банк.py"]
МУСОР = {"__pycache__", ".pytest_cache", ".mypy_cache"}

# Тест уходит, если касается вырезанного: импорт пакета, кабинет или профиль госконтура.
_ИМЕНА = "|".join(sorted(ИСКЛЮЧИТЬ_ПАКЕТЫ, key=len, reverse=True))
ТЕСТ_ВЫРЕЗАННОГО = re.compile(
    r"iki[./\\](?:%s)\b|from\s+iki\s+import\s+[^\n]*\b(?:%s)\b|from\s+\.\.?(?:%s)\b"
    r"|app_metatron|app_university|metatron\.profile|university\.profile|run_metatron"
    r"|ретро_проверка" % (_ИМЕНА, _ИМЕНА, _ИМЕНА))


