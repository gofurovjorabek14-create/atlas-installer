# -*- coding: utf-8 -*-
"""«Есть рекомендация» обязана означать, что рекомендация есть.

ПОЙМАНО ВЛАДЕЛЬЦЕМ, и назвал он это прямо: метка обещает совет, а внутри
события написано «пересчитывать нечего». Причина в том, что интерфейс ставил
метку по одному факту заполненности поля — а заполнено оно ВСЕГДА, потому что
платформа пишет туда и «делать ничего не нужно».

Обещание в списке, которого нет внутри, читатель замечает сразу и перестаёт
верить остальным меткам тоже — включая настоящие.

Здесь же вторая находка с того же экрана: оценка события писалась как
«Задет корень причинного графа «CENTRAL_BANK.INFLATION_RATE» (каналы: price)».
Для владельца это не оценка события, а обломок внутреннего устройства.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from iki.events import WorldEvent
from iki.events_recompute import build_signal_for_event

СТРАНИЦА = (Path(__file__).resolve().parents[1]
            / "iki" / "api" / "web" / "app_atlas.html")


class _БезРешений:
    def load_decisions(self, geo):
        return []


class _СРешением:
    def load_decisions(self, geo):
        return [{"id": "D-1", "decision_text": "поднять ставку",
                 "forecasts": [{"root_vector": {"central_bank.inflation_rate": 1.0}}]}]


def _событие():
    return WorldEvent(event_id="e1", ts=0.0, headline="US inflation eases",
                      summary="", source_key="intl.bbc.business",
                      root_key="central_bank.inflation_rate", link="")


def test_без_открытых_решений_совета_нет_и_это_записано():
    сиг = build_signal_for_event(_событие(), _БезРешений(), ["UZ"])

    assert сиг.есть_совет is False
    assert "ничего не нужно" in сиг.recommendation


def test_с_открытыми_решениями_совет_есть():
    сиг = build_signal_for_event(_событие(), _СРешением(), ["UZ"])

    assert сиг.есть_совет is True
    assert "Пересчитать" in сиг.recommendation
    assert "D-1" in сиг.recommendation


def test_оценка_называет_показатель_а_не_ключ():
    сиг = build_signal_for_event(_событие(), _БезРешений(), ["UZ"])

    assert "central_bank" not in сиг.assessment.lower()
    assert "Инфляция" in сиг.assessment


def test_признак_доезжает_до_словаря_события():
    сиг = build_signal_for_event(_событие(), _БезРешений(), ["UZ"])

    assert сиг.to_dict()["есть_совет"] is False


# ------------------------------------------------------- экран --

@pytest.fixture(scope="module")
def разметка() -> str:
    return СТРАНИЦА.read_text(encoding="utf-8")


def test_метка_читает_признак_а_не_наличие_поля(разметка):
    assert "function естьСовет(" in разметка
    assert 'sig?"есть рекомендация"' not in разметка, (
        "метка снова ставится по факту заполненности поля")


def test_счётчик_рекомендаций_считает_то_же_самое(разметка):
    assert "list.filter(e=>естьСовет(e.recommendation))" in разметка


def test_старые_записи_очеловечиваются_на_выдаче():
    """Оценки, записанные до правки, лежат в журнале готовыми строками с
    ключом внутри. Журнал переписывать нельзя — он журнал; значит, имена
    подставляются при выдаче."""
    from iki.по_русски import очеловечить_текст

    было = ("Задет корень причинного графа «central_bank.inflation_rate» "
            "(каналы: price).")
    стало = очеловечить_текст(было)

    assert "central_bank" not in стало
    assert "Инфляция" in стало
    assert "price" not in стало.lower(), "каналы тоже пишутся по-русски"
    assert "корень причинного графа" not in стало, (
        "жаргон разработчика — это описание устройства, а не события")


def test_обычный_текст_очеловечивание_не_портит():
    from iki.по_русски import очеловечить_текст

    assert очеловечить_текст("Обычный текст") == "Обычный текст"
    assert очеловечить_текст("") == ""


def test_старые_записи_без_признака_разбираются_по_тексту(разметка):
    """У событий, записанных до правки, поля нет — метку всё равно нельзя
    ставить обманом."""
    начало = разметка.index("function естьСовет(")
    кусок = разметка[начало:начало + 400]

    assert "делать ничего не нужно" in кусок
    assert "пересчитывать нечего" in кусок
