# -*- coding: utf-8 -*-
"""Прогон СЛЕПОГО эталона опознания отрасли (iki/эталон_отраслей_слепой.py).

Тот же оценщик и та же печать, что у tests/эталон_прогон.py — меняется только набор.

    set PYTHONIOENCODING=utf-8
    ..\\..\\.venv\\Scripts\\python.exe tests\\эталон_прогон_слепой.py [--старый|--новый] [--тихо] [--json путь]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

_ЗДЕСЬ = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_ЗДЕСЬ))
sys.path.insert(0, _ЗДЕСЬ)

from iki import эталон_отраслей as э  # noqa: E402  (оценщик и старый опознаватель)
from iki import эталон_отраслей_слепой as сл  # noqa: E402
import эталон_прогон as прогон  # noqa: E402  (печать)


def main() -> int:
    ап = argparse.ArgumentParser()
    ап.add_argument("--старый", action="store_true")
    ап.add_argument("--новый", action="store_true")
    ап.add_argument("--тихо", action="store_true")
    ап.add_argument("--json", default="")
    а = ап.parse_args()
    оба = not а.старый and not а.новый

    t0 = time.perf_counter()
    набор = сл.случаи()
    print(f"СЛЕПОЙ эталон: {len(сл.отрасли())} отраслей, {len(набор)} случаев, "
          f"записей {sum(len(с.записи) for с in набор) // 2} на режим; сборка {time.perf_counter() - t0:.2f} с")

    прогоны = []
    if а.старый or оба:
        прогоны.append(("СТАРЫЙ atlas_core.профиль_бизнеса.определить_профиль", э.старый_опознаватель))
    if а.новый or оба:
        try:
            from iki.опознание_отрасли import опознать
            прогоны.append(("НОВЫЙ iki.опознание_отрасли.опознать", опознать))
        except Exception as e:                                   # noqa: BLE001
            print(f"\n[новый опознаватель недоступен: {type(e).__name__}: {e}]")

    сохранить = {}
    for имя, f in прогоны:
        рез = э.оценить(f, набор)
        if not а.тихо:
            print(f"\n--- по случаям: {имя} ---")
            прогон._печать_строк(рез["строки"])
        прогон._печать_итогов(имя, рез["итог"])
        сохранить[имя] = рез
    if а.json:
        with open(а.json, "w", encoding="utf-8") as fh:
            json.dump(сохранить, fh, ensure_ascii=False, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
