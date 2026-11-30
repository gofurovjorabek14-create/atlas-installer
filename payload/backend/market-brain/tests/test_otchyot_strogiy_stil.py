# -*- coding: utf-8 -*-
"""Отчёт для руководства оформлен как строгий документ ведомства.

Владелец показал образец: сравнительный анализ с подписями «Рисунок 2. …»,
«Таблица 1. …», сквозной нумерацией и таблицами в рамке. Требование к
оформлению — такое же.

Сторожится ПОВЕДЕНИЕ, а не формулировка: номера идут подряд и растут сами,
рисунок подписан снизу, таблица сверху. Тест, привязанный к дословной фразе,
роняет сборку при каждом улучшении текста, и текст перестают улучшать.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki.reports.docx_writer import DocxBuilder


def _текст(b: DocxBuilder) -> str:
    """Плоский текст документа: разметка убрана, порядок сохранён."""
    xml = "".join(b._body)
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


def test_nomera_risunkov_rastut_sami():
    """Три подписи — три разных номера подряд, без ручного счёта."""
    b = DocxBuilder("Отчёт")
    for имя in ("Первый", "Второй", "Третий"):
        b.подпись_рисунка(имя)
    t = _текст(b)
    assert "Рисунок 1. Первый" in t
    assert "Рисунок 2. Второй" in t
    assert "Рисунок 3. Третий" in t


def test_risunki_i_tablicy_schitayutsya_otdelno():
    """У рисунков свой счёт, у таблиц свой — как в любом документе ведомства."""
    b = DocxBuilder("Отчёт")
    b.подпись_рисунка("Динамика")
    b.подпись_таблицы("Сводка")
    b.подпись_рисунка("Структура")
    t = _текст(b)
    assert "Рисунок 1. Динамика" in t
    assert "Таблица 1. Сводка" in t
    assert "Рисунок 2. Структура" in t


def test_podpis_tablicy_stoit_nad_ney():
    """Таблицу подписывают сверху: читатель должен знать, что перед ним."""
    b = DocxBuilder("Отчёт")
    b.table(["Показатель", "Значение"], [["Просрочка", "6,4%"]],
            название="Состояние портфеля")
    xml = "".join(b._body)
    assert xml.index("Таблица 1.") < xml.index("<w:tbl>")


def test_bez_nazvaniya_tablica_ne_numeruetsya():
    """Служебная разбивка на колонки — не таблица документа.

    Иначе сквозной счёт разъедется: «Таблица 4» в тексте будет указывать на
    вёрстку, а не на данные.
    """
    b = DocxBuilder("Отчёт")
    b.table(["а", "б"], [["1", "2"]])
    assert "Таблица" not in _текст(b)


def test_podpis_ne_kursivom_i_ne_serym():
    """Строгий документ подписей курсивом и серым не носит."""
    b = DocxBuilder("Отчёт")
    b.подпись_рисунка("Динамика")
    xml = "".join(b._body)
    assert "<w:i/>" not in xml
    assert "595959" not in xml


def test_tablica_v_ramke():
    """Все шесть границ — иначе таблица читается как список с отступами."""
    b = DocxBuilder("Отчёт")
    b.table(["а"], [["1"]])
    xml = "".join(b._body)
    for грань in ("top", "left", "bottom", "right", "insideH", "insideV"):
        assert f'<w:{грань} w:val="single"' in xml
