# -*- coding: utf-8 -*-
"""Флаги — в одном месте, и оба пути запуска дают один набор.

ЗАЧЕМ (09.10.2026, ТЗ «автоматический приём данных», этап 1). Платформу запускают
двумя путями: окно ``Atlas.exe`` (у Метатрона — ``MetatronCore.exe``, та же
оболочка с заменой строк; у Телеграм-сборки — ``AtlasCore.exe``) и запасной
``run_atlas.bat``. Оба зовут ``start_pc.py``. Флаги же жили в трёх местах: в .bat,
в ``start_pc.py`` и зашитыми в бинарник окна, — и двенадцать из них (фоновая
синхронизация систем клиента, слой масштаба, лента мировых событий…) в
``start_pc.py`` отсутствовали: прямой запуск файла поднимался без них.

Исходников окна нет. Проверено запуском копии окна с подложенным ``start_pc.py``:
оно ставит свои флаги в «1» БЕЗУСЛОВНО, даже поверх явного «0». Здесь эти флаги
читаются прямо из бинарника — из кучи строк .NET (#US), — и наборы сверяются.
"""
from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

import start_pc

КОРЕНЬ = Path(start_pc.__file__).resolve().parents[2]
#: Окно включает их безусловно, владелец решил держать выключенными (решено
#: 09.10.2026): start_pc.py снимает их при запуске окном.
ЗЕРКАЛО_ОКНА = set(start_pc.ОКНО_ВКЛЮЧАЕТ_ВОПРЕКИ_РЕШЕНИЮ)
СЛУЖЕБНЫЕ = {"IKI_NO_BROWSER"}            # окно не открывает браузер само — не контур
ОКНА = ("Atlas.exe", "Atlas-с-прежним-значком.exe")


def флаги_bat(путь: Path) -> dict:
    итог = {}
    for строка in путь.read_text(encoding="ascii").splitlines():
        м = re.match(r"\s*set\s+((?:IKI|ATLAS)_[A-Z0-9_]+)=(.*)$", строка, re.I)
        if м:
            итог[м.group(1)] = м.group(2).strip()
    return итог


def строки_net(путь: Path) -> list:
    """Куча пользовательских строк (#US) сборки .NET — по порядку хранения."""
    b = путь.read_bytes()
    корень = b.find(b"BSJB")
    assert корень > 0, f"{путь.name}: не сборка .NET"
    длина_версии = struct.unpack_from("<I", b, корень + 12)[0]
    п = корень + 16 + длина_версии
    _ф, потоков = struct.unpack_from("<HH", b, п)
    п += 4
    потоки = {}
    for _ in range(потоков):
        смещ, разм = struct.unpack_from("<II", b, п)
        п += 8
        конец = b.index(b"\0", п)
        потоки[b[п:конец].decode()] = (корень + смещ, разм)
        п = (конец + 4) & ~3
    смещ, разм = потоки["#US"]
    куча, i, итог = b[смещ:смещ + разм], 1, []
    while i < len(куча):
        н = куча[i]
        if н & 0x80 == 0:
            дл, i = н, i + 1
        elif н & 0xC0 == 0x80:
            дл, i = ((н & 0x3F) << 8) | куча[i + 1], i + 2
        else:
            дл = ((н & 0x1F) << 24) | (куча[i + 1] << 16) | (куча[i + 2] << 8) | куча[i + 3]
            i += 4
        if дл:
            итог.append(куча[i:i + дл - 1].decode("utf-16-le", "replace"))
            i += дл
    return итог


def флаги_окна(путь: Path) -> set:
    return {s for s in строки_net(путь)
            if re.fullmatch(r"(?:IKI|ATLAS)_[A-Z0-9_]+", s)} - СЛУЖЕБНЫЕ


def _окно(имя: str) -> Path:
    путь = КОРЕНЬ / имя
    if not путь.exists():
        pytest.skip(f"{имя} нет в этом дереве")
    return путь


def test_bat_флагов_не_ставит():
    бат = флаги_bat(КОРЕНЬ / "run_atlas.bat")
    assert not бат, (
        "флаги задаются в start_pc.py (ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ); run_atlas.bat своих "
        f"не ставит, а там: {sorted(бат)}")


@pytest.mark.parametrize("имя", ОКНА)
def test_всё_что_включает_окно_есть_в_одном_месте(имя):
    окно = флаги_окна(_окно(имя))
    assert len(окно) >= 20, f"разбор строк окна сломан: {sorted(окно)}"
    нет = sorted(ф for ф in окно - ЗЕРКАЛО_ОКНА
                 if start_pc.ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ.get(ф) != "1")
    assert not нет, f"окно включает, а start_pc.py — нет: {нет}"


def _итог(начальное: dict, окном: bool, monkeypatch=None) -> set:
    """Включённые флаги после start_pc.py: окружение от лаунчера → умолчания →
    снятие навязанного окном. Считается тем же кодом, что в main().

    Окружение возвращается целиком (``mock.patch.dict``): _включить_контуры
    ставит десятки флагов напрямую, и без этого они утекали бы в следующие
    проверки процесса — monkeypatch откатывает только то, что трогал сам."""
    from unittest import mock
    with mock.patch.dict(start_pc.os.environ):
        for k in list(start_pc.os.environ):
            if k.startswith(("IKI_", "ATLAS_")):
                del start_pc.os.environ[k]
        start_pc.os.environ.update(начальное)
        start_pc._включить_контуры()
        start_pc._снять_навязанное_окном(запущен_окном=окном)
        return {k for k, v in start_pc.os.environ.items()
                if k.startswith(("IKI_", "ATLAS_")) and v == "1"} - СЛУЖЕБНЫЕ


@pytest.mark.parametrize("имя", ОКНА)
def test_оба_пути_запуска_дают_один_набор(имя, monkeypatch):
    через_bat = _итог(флаги_bat(КОРЕНЬ / "run_atlas.bat"), False, monkeypatch)
    через_окно = _итог({ф: "1" for ф in флаги_окна(_окно(имя))}, True, monkeypatch)
    assert через_bat == через_окно, sorted(через_bat ^ через_окно)
    assert not (через_окно & ЗЕРКАЛО_ОКНА), "решение владельца: у клиента выключены"


def test_намеренное_решение_не_починено_молча():
    """IKI_FEDERATION и IKI_INDUSTRY выключены в start_pc.py решением владельца.
    Включить их здесь «для сходимости» — значит перебить решение тихо."""
    for ф in ЗЕРКАЛО_ОКНА:
        assert ф not in start_pc.ВКЛЮЧИТЬ_ПО_УМОЛЧАНИЮ


def test_явное_включение_на_установке_работает(monkeypatch):
    итог = _итог({"IKI_FEDERATION": "1", "IKI_INDUSTRY": "1", "IKI_FEDERATION_ON": "1"},
                 True, monkeypatch)
    assert "IKI_FEDERATION" in итог and "IKI_INDUSTRY" not in итог


def test_без_окна_ничего_не_снимается(monkeypatch):
    """run_atlas.bat с явным IKI_INDUSTRY=1 — выбор того, кто запускает."""
    assert "IKI_INDUSTRY" in _итог({"IKI_INDUSTRY": "1"}, False, monkeypatch)


def test_под_pytest_окно_не_мерещится():
    assert start_pc._запущен_окном() is False


def test_ядро_метатрона_флагов_не_меняет():
    """MetatronCore.exe собирается из Atlas.exe заменой строк той же длины: ни одна
    замена не должна задевать имена флагов, иначе у Метатрона был бы свой набор."""
    from iki.оболочка_метатрона import ЗАМЕНЫ
    for было, стало in ЗАМЕНЫ:
        assert not re.search(r"(?:IKI|ATLAS)_", было + стало), (было, стало)
