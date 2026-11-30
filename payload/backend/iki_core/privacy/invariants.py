"""Единые privacy-инварианты платформы — общие гарантии для всех компонентов.

Централизует правила, которые каждый компонент проверял по-своему: в
аналитическом контуре нет прямых идентификаторов; нигде нет распознавания
лиц/биометрии и полной транскрипции речи. Компоненты, переведённые на iki_core,
переиспользуют эти проверки — гармонизация приватности в одном месте.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterable, Mapping

# Единый источник истины — см. iki_core.events.classes.DIRECT_IDENTIFIERS.
from iki_core.events.classes import DIRECT_IDENTIFIERS  # noqa: F401 (re-export для совместимости)

#: Запрещённые библиотеки: распознавание лиц/биометрия И полный ASR/транскрипция.
#: ВАЖНО: запрет действует в ОБЕЗЛИЧЕННЫХ контурах (телефоны/локаторы) — там речь
#: и лица принципиально не распознаются. Платформа субтитров (IDENTIFIED_CONTENT)
#: — осознанное исключение: она легитимно расшифровывает речь и опознаёт спикеров
#: ПО ЯВНОМУ СОГЛАСИЮ и хранит результат ИЗОЛИРОВАННО (content vault, доступ по
#: правам + аудит). Поэтому `scan_sources_for_forbidden` применяют к обезличенным
#: пакетам, а не к изолированному контентному контуру субтитров.
FORBIDDEN_IMPORT_ROOTS = frozenset({
    "face_recognition", "insightface", "facenet", "deepface", "dlib", "mediapipe",
    "whisper", "vosk", "speech_recognition",
})

#: Метка-контракт: аналитические записи не содержат прямых идентификаторов.
ANALYTICS_HAS_NO_DIRECT_IDS = True


def assert_no_direct_identifiers(record: Mapping) -> None:
    """Бросает ValueError, если в записи присутствует прямой идентификатор."""
    present = [f for f in DIRECT_IDENTIFIERS if f in record]
    if present:
        raise ValueError(f"direct identifiers forbidden in analytics contour: {present}")


def scan_sources_for_forbidden(package_dir: str | Path) -> list[str]:
    """Статически ищет запрещённые импорты (лица/биометрия/ASR) в исходниках пакета.
    Возвращает список нарушений (имя файла: импорт). Пусто — чисто."""
    root = Path(package_dir)
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                        offenders.append(f"{path.name}: import {a.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                    offenders.append(f"{path.name}: from {node.module}")
    return offenders


def all_forbidden_roots() -> Iterable[str]:
    return sorted(FORBIDDEN_IMPORT_ROOTS)
