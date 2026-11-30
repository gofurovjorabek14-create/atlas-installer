# -*- coding: utf-8 -*-
"""Какие колёса встроенная сборка кладёт в поставку (`iki/встроенный_python.py`).

11.10.2026 в `backend\\wheels` добавлены драйверы СУБД и библиотека шифрования SQL Server. Одно из колёс — `cryptography` —
выходит как `cp311-abi3-win_amd64` (одно на все версии от 3.11) и по прежнему правилу «тег cp312 или py3-none-any» не попало бы
в установщик молча. Эти тесты держат правило и проверяют, что все нужные колёса действительно раскладываются."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from iki import встроенный_python as В

КОЛЁСА = Path(__file__).resolve().parents[2] / "wheels"


@pytest.mark.parametrize("имя,ждём", [
    ("numpy-2.5.1-cp312-cp312-win_amd64.whl", True),
    ("numpy-2.4.6-cp311-cp311-win_amd64.whl", False),
    ("pg8000-1.31.5-py3-none-any.whl", True),
    ("six-1.17.0-py2.py3-none-any.whl", True),
    ("cryptography-50.0.2-cp311-abi3-win_amd64.whl", True),
    ("cryptography-50.0.2-cp38-abi3-win_amd64.whl", True),
    ("cryptography-50.0.2-cp313-abi3-win_amd64.whl", False),
    ("cryptography-50.0.2-cp311-abi3-manylinux_2_34_x86_64.whl", False),
    ("cffi-2.1.1-cp312-cp312-win_amd64.whl", True),
    ("cffi-2.1.1-cp311-cp311-win_amd64.whl", False),
])
def test_какие_колёса_годятся_встроенной_сборке(имя, ждём):
    assert В._подходит_колесо(имя) is ждём


def test_драйверы_и_шифрование_раскладываются_в_поставку(tmp_path):
    нужные = ("pg8000", "scramp", "asn1crypto", "python_dateutil", "six", "pymysql", "python_tds", "pyopenssl", "cryptography", "cffi",
              "pycparser", "typing_extensions")
    выборка = tmp_path / "колёса"
    выборка.mkdir()
    for ф in КОЛЁСА.glob("*.whl"):
        if ф.name.lower().split("-")[0] in нужные and В._подходит_колесо(ф.name):
            shutil.copy2(ф, выборка)
    site = tmp_path / "site-packages"
    site.mkdir()
    положено = В._разложить_колёса(выборка, site)
    assert {п.lower() for п in положено} >= set(нужные), f"в поставку не попали: {set(нужные) - {п.lower() for п in положено}}"
    for каталог in ("pg8000", "pymysql", "pytds", "OpenSSL", "cryptography", "scramp", "dateutil", "six.py", "cffi"):
        assert (site / каталог).exists(), каталог
    assert any((site / "cryptography").glob("hazmat/bindings/_rust*.pyd")), "скомпилированная часть cryptography на месте"
