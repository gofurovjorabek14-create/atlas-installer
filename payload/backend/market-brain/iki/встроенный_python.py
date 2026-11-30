# -*- coding: utf-8 -*-
"""Собрать встроенный Python, чтобы Атлас работал на машине без Python.

ЗАЧЕМ. Атлас — приложение Windows, и на любой Windows 10 и новее у него есть
всё, кроме одного: .NET Framework 4 стоит в системе, движок окна WebView2
приходит с браузером Edge, а Python — нет. Сегодня на чистой машине окно
открывается и честно пишет «Python не найден, установите с python.org». Для
клиента это означает, что продукт не работает: он купил платформу, а не
задание установить интерпретатор.

ЧТО ДЕЛАЕТСЯ. В поставку кладётся встраиваемая сборка Python — это не
установка в систему, а папка: интерпретатор, стандартная библиотека одним
архивом и ничего больше. Ни реестра, ни прав администратора, ни конфликта с
тем Python, который у клиента, может быть, уже стоит для чего-то своего.

ПОЧЕМУ ИМЕННО В ПАПКУ ``.venv\\Scripts``. Окно (Atlas.exe) — готовый двоичный
файл, исходников которого в поставке нет, и оно ищет интерпретатор ровно по
двум путям: сначала ``.venv\\Scripts\\pythonw.exe``, потом ``python.exe`` в
системе. Первый путь — единственная точка, куда можно положить свой Python,
не трогая само окно. Выглядит непривычно, работает точно.

ЧТО В НЁМ БУДЕТ. Стандартная библиотека, наши собственные пакеты (через файл
путей, а не установкой) и numpy, если для этой версии Python есть колесо в
поставке. numpy необязателен: платформа считает и без него, только медленнее
на больших выборках.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Версия встраиваемой сборки. Двенадцатая ветка выбрана не случайно: под неё
#: в поставке есть колёса numpy и llama-cpp (см. backend/wheels), а под самые
#: свежие ветки их часто ещё нет.
ВЕТКА = "3.12"
ТЕГ = "cp312"


def корень_атласа() -> Path:
    """Папка установки: на два уровня выше market-brain."""
    return Path(__file__).resolve().parents[3]


def собрать(архив: Path, куда: Optional[Path] = None, *,
            колёса: Optional[Path] = None) -> Dict[str, Any]:
    """Распаковать встраиваемый Python и настроить пути.

    ``архив`` — скачанный python-3.12.x-embed-amd64.zip.
    ``куда`` — папка установки Атласа (по умолчанию определяется сама).
    """
    куда = Path(куда) if куда else корень_атласа()
    цель = куда / ".venv" / "Scripts"
    колёса = Path(колёса) if колёса else (куда / "backend" / "wheels")

    if цель.exists():
        # Прежнее окружение не удаляется, а отодвигается: если что-то пойдёт
        # не так, возврат — это переименование папки, а не переустановка.
        запас = куда / ".venv" / "Scripts-прежний"
        if запас.exists():
            shutil.rmtree(запас, ignore_errors=True)
        цель.rename(запас)
    цель.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(архив) as z:
        z.extractall(цель)

    # Файл путей. Встраиваемая сборка НЕ смотрит в site-packages и не видит
    # ничего за пределами своей папки, пока это не написано здесь явно.
    пути = list(цель.glob("python*._pth"))
    строки = [
        f"python{ВЕТКА.replace('.', '')}.zip",
        ".",
        "Lib\\site-packages",
        "..\\..\\backend",
        "..\\..\\backend\\market-brain",
        "",
        "# import site нужен, чтобы заработали пакеты из site-packages:",
        "# без него встраиваемая сборка их игнорирует молча.",
        "import site",
    ]
    for п in пути:
        п.write_text("\n".join(строки), encoding="utf-8")
    (цель / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)

    поставлено = _разложить_колёса(колёса, цель / "Lib" / "site-packages")

    есть_python = (цель / "python.exe").exists()
    есть_pythonw = (цель / "pythonw.exe").exists()
    return {
        "куда": str(цель),
        "python": есть_python,
        "pythonw": есть_pythonw,
        "файлов_путей": len(пути),
        "пакетов": поставлено,
        "готово": есть_python and есть_pythonw and bool(пути),
    }


def _подходит_колесо(имя: str) -> bool:
    """Колесо годится встроенной сборке: собрано под её версию (`cp312`), универсальное (`py3-none-any`) или «abi3» для неё и
    более старой версии (cryptography выходит одним колесом `cp311-abi3-win_amd64` на все версии от 3.11; 11.10.2026 это колесо
    нужно шифрованию SQL Server, без этого правила оно молча не попало бы в поставку)."""
    if ТЕГ in имя or "py3-none-any" in имя:
        return True
    м = re.search(r"-cp3(\d+)-abi3-win_amd64\.whl$", имя)
    return bool(м and int(м.group(1)) <= int(ВЕТКА.split(".")[1]))


def _разложить_колёса(откуда: Path, куда: Path) -> List[str]:
    """Разложить нужные колёса прямо в site-packages.

    Колесо — это zip с уже готовым деревом пакета: pip для установки не нужен,
    а его во встраиваемой сборке и нет. Берутся только те, что собраны под
    нашу версию Python; чужие молча пропускаются — поставить колесо от другой
    версии хуже, чем не поставить вовсе.
    """
    поставлено: List[str] = []
    if not откуда.exists():
        return поставлено
    for колесо in sorted(откуда.glob("*.whl")):
        имя = колесо.name
        if not _подходит_колесо(имя):
            continue
        try:
            with zipfile.ZipFile(колесо) as z:
                z.extractall(куда)
            поставлено.append(имя.split("-")[0])
        except (zipfile.BadZipFile, OSError):
            continue
    return поставлено


def проверить(куда: Optional[Path] = None) -> Dict[str, Any]:
    """Запустить встроенный Python и убедиться, что он видит платформу."""
    import subprocess

    куда = Path(куда) if куда else корень_атласа()
    интерпретатор = куда / ".venv" / "Scripts" / "python.exe"
    if not интерпретатор.exists():
        return {"работает": False, "почему": "встроенного Python нет"}
    проба = ("import sys, importlib.util as u; "
             "print(sys.version.split()[0]); "
             "print('iki:', bool(u.find_spec('iki'))); "
             "print('atlas_core:', bool(u.find_spec('atlas_core'))); "
             "print('numpy:', bool(u.find_spec('numpy')))")
    try:
        from .подпроцесс import без_окна
        вышло = subprocess.run([str(интерпретатор), "-c", проба],
                               capture_output=True, text=True, timeout=90,
                               cwd=str(куда), **без_окна())
    except Exception as беда:                                # noqa: BLE001
        return {"работает": False, "почему": f"{type(беда).__name__}: {беда}"}
    текст = (вышло.stdout or "") + (вышло.stderr or "")
    return {
        "работает": вышло.returncode == 0 and "iki: True" in текст,
        "вывод": текст.strip(),
        "код": вышло.returncode,
    }


if __name__ == "__main__":
    архив = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if not архив or not архив.exists():
        print("использование: встроенный_python.py <python-3.12.x-embed-amd64.zip>")
        raise SystemExit(2)
    print(собрать(архив))
    print(проверить())
