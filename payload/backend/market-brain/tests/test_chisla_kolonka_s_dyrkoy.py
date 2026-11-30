# -*- coding: utf-8 -*-
"""Одна нечитаемая ячейка не гасит числовую колонку целиком.

**Дефект контуры-019.** ``_looks_numeric`` требовал, чтобы читались ВСЕ
непустые значения: одно «н/д», «—», «нет данных» или «0 дн.» на тысячу
строк оставляло колонку строковой, и `transform` вставал в `"none"`.
Комментарий у ``_NUMERIC_PROPS`` в том же файле сам называет цену: «поле
уедет в категориальные, и вся числовая аналитика по нему выключится молча».

Ни на одном экране при этом не было сказано, что колонка осталась строкой.
Дальше судьба числа зависела от того, какой из разборщиков его встретит.

ЧТО ЗДЕСЬ ГЛАВНОЕ, КРОМЕ САМОГО ПОРОГА. Нечитаемая ячейка не становится
нулём: ``_apply_transform`` возвращает ``None``, то есть «не знаю». Ноль в
колонке дней просрочки означал бы «просрочки нет» — это ровно тот класс
ошибки, из-за которого платформа однажды показала «Проблемной задолженности
нет» при просрочке в четверть портфеля.
"""

from __future__ import annotations

from iki.integrations.autobind import ДОЛЯ_ЧИСЕЛ, infer_field
from iki.integrations.governance import _apply_transform

ДНИ = [str(120 if i < 150 else 0) for i in range(600)]


def _поле(значения):
    return infer_field("Количество просроченных дней", значения)


def test_GLAVNOE_odna_yacheyka_nd_ne_gasit_kolonku():
    """Одна «н/д» на шестьсот строк — колонка остаётся числовой."""
    п = _поле(["н/д"] + ДНИ)
    assert п["transform"] == "to_number", (
        "колонка дней просрочки уехала в приём строками из-за одной ячейки")
    assert п["ячеек_не_прочитано"] == 1


def test_nechitaemaya_yacheyka_stanovitsya_ne_nulyom_a_none():
    """Ноль здесь означал бы «просрочки нет». Это разные утверждения."""
    п = _поле(["н/д"] + ДНИ)
    assert _apply_transform("н/д", п["transform"]) is None
    assert _apply_transform("120", п["transform"]) == 120.0


def test_dolya_prochitannogo_nazyvaetsya_chislom():
    """Раньше об этом не говорилось нигде."""
    п = _поле(["н/д", "—", "нет данных"] + ДНИ)
    assert п["ячеек_не_прочитано"] == 3
    assert 0.99 < п["чисел_доля"] < 1.0


def test_tekstovaya_kolonka_chislovoy_ne_stanovitsya():
    """Порог защищает и с другой стороны: половина текста — не число."""
    п = _поле(["нет данных"] * 600 + ДНИ)
    assert п["transform"] == "none"
    assert п["чисел_доля"] < ДОЛЯ_ЧИСЕЛ


def test_na_koroktoy_kolonke_trebuyutsya_vse_znacheniya():
    """На трёх значениях доля ничего не значит: одна плохая даёт 67%."""
    assert _поле(["10", "20", "н/д"])["transform"] == "none"
    assert _поле(["10", "20", "30"])["transform"] == "to_number"


def test_pustaya_kolonka_ne_stanovitsya_chislovoy():
    assert _поле([None, "", "  "])["transform"] == "none"
