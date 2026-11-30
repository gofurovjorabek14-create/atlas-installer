# -*- coding: utf-8 -*-
"""Вернуть в поставку тесты, отсеянные прежним (слишком широким) правилом про ретро_проверка."""
import importlib.util
import shutil
from pathlib import Path

сп = importlib.util.spec_from_file_location("сп", r"C:\Iki\Сборка-Атлас-Банк\собрать_папку.py")
м = importlib.util.module_from_spec(сп)
сп.loader.exec_module(м)
из = м.ДЕРЕВО / "backend" / "market-brain" / "tests"
в = м.ЦЕЛЬ / "backend" / "market-brain" / "tests"
ушло = Path(r"C:\Iki\Сборка-Атлас-Банк\убранные_тесты.txt").read_text(encoding="utf-8").split("\n")
вернул, осталось = [], []
for отн in filter(None, ушло):
    текст = (из / отн).read_text(encoding="utf-8", errors="replace")
    текст = "\n".join(с for с in текст.splitlines() if not any(б in с for б in м.БАНК_СЦЕНАРИИ))
    if м.ТЕСТ_ВЫРЕЗАННОГО.search(текст):
        осталось.append(отн)
    else:
        (в / отн).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(из / отн, в / отн)
        вернул.append(отн)
print("вернул:", вернул)
print("убрано итого:", len(осталось))
Path(r"C:\Iki\Сборка-Атлас-Банк\убранные_тесты.txt").write_text("\n".join(осталось), encoding="utf-8")
