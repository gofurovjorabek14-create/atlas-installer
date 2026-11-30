# -*- coding: utf-8 -*-
"""Оболочка Метатрона из оболочки Атласа: замены той же длины, все и по разу."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import оболочка_метатрона as о  # noqa: E402


def _оболочка(строки=None) -> bytes:
    """Подобие сборки .NET: пользовательские строки в UTF-16 среди мусора."""
    строки = [б for б, _ in о.ЗАМЕНЫ] if строки is None else строки
    куски = [b"MZ\x90\x00" + bytes(range(64))]
    for s in строки:
        куски.append(s.encode("utf-16le") + b"\x00\x00" + bytes(range(16)))
    return b"".join(куски)


def test_zameny_odnoy_dliny_v_utf16():
    for было, стало in о.ЗАМЕНЫ:
        assert len(было.encode("utf-16le")) == len(стало.encode("utf-16le")), (было, стало)
        assert "Atlas" not in стало or стало == "Открыть окно "


def test_patch_menyaet_vse_stroki_i_ne_dlinu():
    тело = _оболочка()
    новое = о.пропатчить(тело)
    assert len(новое) == len(тело)
    for было, стало in о.ЗАМЕНЫ:
        assert было.encode("utf-16le") not in новое
        assert стало.encode("utf-16le") in новое
    assert "Local\\MetatronSingleton".encode("utf-16le") in новое


def test_chuzhaya_obolochka_ne_patchitsya_napolovinu():
    без_замка = _оболочка([б for б, _ in о.ЗАМЕНЫ if "Singleton" not in б])
    with pytest.raises(ValueError, match="Singleton"):
        о.пропатчить(без_замка)


def test_raznaya_dlina_otvergaetsya():
    with pytest.raises(ValueError, match="длины"):
        о.пропатчить(_оболочка(["Atlas"]), [("Atlas", "Метатрон")])


def test_sobrat_yadro_pishet_fayl(tmp_path):
    исх = tmp_path / "Atlas.exe"
    исх.write_bytes(_оболочка())
    итог = о.собрать_ядро(исх, tmp_path / "MetatronCore.exe")
    assert (tmp_path / "MetatronCore.exe").stat().st_size == исх.stat().st_size
    assert итог["замен"] == len(о.ЗАМЕНЫ)
