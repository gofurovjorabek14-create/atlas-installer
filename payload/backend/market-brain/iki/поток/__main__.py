# -*- coding: utf-8 -*-
"""Запуск потока с командной строки.

    python -m iki.поток --состояние
    python -m iki.поток --разрешить --кто "ИТ-служба вуза" --области D:\\данные E:\\база.sqlite
    python -m iki.поток --обработать
    python -m iki.поток --отозвать --кто "ИТ-служба вуза"
"""
from __future__ import annotations

import argparse
import json
import sys

from . import ОшибкаРазрешения, Поток, отозвать, разрешение, разрешить


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ап = argparse.ArgumentParser(description="Поток: часть → копия → разбор → выжимка → копия стёрта")
    ап.add_argument("--данные", help="папка данных Атласа (по умолчанию — штатная)")
    ап.add_argument("--области", nargs="*", default=[], help="папки и базы, на которые даётся разрешение")
    ап.add_argument("--кто", default="", help="кто разрешает или отзывает")
    ап.add_argument("--разрешить", action="store_true")
    ап.add_argument("--отозвать", action="store_true")
    ап.add_argument("--обработать", action="store_true")
    ап.add_argument("--состояние", action="store_true")
    а = ап.parse_args(argv)
    if а.разрешить:
        print(json.dumps(разрешить(а.кто, а.области, а.данные), ensure_ascii=False, indent=1))
    if а.отозвать:
        print(json.dumps(отозвать(а.данные, а.кто), ensure_ascii=False, indent=1))
    п = Поток(а.данные)
    if а.обработать:
        try:
            с = п.обработать()
        except ОшибкаРазрешения as e:
            print("ОТКАЗ: %s" % e)
            return 2
        с.pop("источники", None)
        print(json.dumps(с, ensure_ascii=False, indent=1))
    if а.состояние or not (а.разрешить or а.отозвать or а.обработать):
        print(json.dumps({"разрешение": разрешение(а.данные), "сводка": п.сводка()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
