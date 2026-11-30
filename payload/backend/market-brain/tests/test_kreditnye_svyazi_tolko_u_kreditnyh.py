# -*- coding: utf-8 -*-
"""Просрочка по портфелю — мера кредитной организации, а не всякого бизнеса.

Дефект аудита гран-038. В ОБЩЕЙ причинной карте (`iki/почему.py::СВЯЗИ`) и в
общей таблице сроков (`iki/кризис.py::ЛАГИ`) лежали три пары через
``ops.npl_ratio``:

    ("market.retail_turnover", "ops.npl_ratio"): 6
    ("central_bank.policy_rate", "ops.npl_ratio"): 9
    ("ops.npl_ratio", "regulation.capital_req"): 6

То есть учебному центру, оптовику и заводу платформа объясняла, что рост
ключевой ставки «выбивает слабых заёмщиков», а плохие активы «требуют больше
капитала под резервы». Заёмщиков и норматива достаточности капитала у них нет.

Отраслевой слой у обоих модулей БЫЛ (`ОТРАСЛЕВЫЕ_СВЯЗИ`, `связи_для(отрасль)`,
`волна(..., отрасль=...)`) — знание до него не доехало.
"""
import re
from pathlib import Path

import pytest

from iki.кризис import ЛАГИ
from iki.почему import ОТРАСЛЕВЫЕ_СВЯЗИ, СВЯЗИ, связи_для

КРЕДИТНЫЕ = {"ops.npl_ratio", "regulation.capital_req"}
НЕКРЕДИТНЫЕ = ("education", "manufacturing", "wholesale_and_trade",
               "logistics_and_supply_chain", "retail_and_ecommerce",
               "telecom", "energy_and_utilities")


def _пары(связи):
    return {(з["от"], з["к"]) for з in связи}


def _кредитная(пара):
    return пара[0] in КРЕДИТНЫЕ or пара[1] in КРЕДИТНЫЕ


def test_v_obshchey_karte_net_prosrochki_portfelya():
    """Общая карта — то, что верно ЛЮБОМУ бизнесу."""
    свои = [(з["от"], з["к"]) for з in СВЯЗИ
            if з["от"] in КРЕДИТНЫЕ or з["к"] in КРЕДИТНЫЕ]
    assert свои == [], f"кредитная мера в общей карте: {свои}"


def test_v_obshchey_tablice_srokov_tozhe_net():
    свои = [п for п in ЛАГИ if п[0] in КРЕДИТНЫЕ or п[1] in КРЕДИТНЫЕ]
    assert свои == [], f"срок кредитной связи в общей таблице: {свои}"


@pytest.mark.parametrize("отрасль", НЕКРЕДИТНЫЕ)
def test_nekreditnoy_otrasli_prosrochka_ne_dostayotsya(отрасль):
    пары = [п for п in _пары(связи_для(отрасль)) if _кредитная(п)]
    assert пары == [], f"{отрасль} получает кредитную связь: {пары}"


def test_kreditnoy_otrasli_ona_dostayotsya():
    """Отказ соседям не должен превращаться в потерю знания у своих."""
    пары = {п for п in _пары(связи_для("banking_and_finance"))
            if _кредитная(п)}
    assert ("central_bank.policy_rate", "ops.npl_ratio") in пары
    assert ("ops.npl_ratio", "regulation.capital_req") in пары


def test_kazhdaya_otraslevaya_svyaz_neset_svoy_srok():
    """Отраслевая связь везёт лаг в себе — иначе она молча не полетит."""
    без_срока = [(о, з["от"], з["к"])
                 for о, список in ОТРАСЛЕВЫЕ_СВЯЗИ.items()
                 for з in список if з.get("лаг") is None]
    assert без_срока == []


def test_klyuch_otrasli_ne_vstrechaetsya_v_slovare_dvazhdy():
    """Повтор ключа в литерале словаря МОЛЧА выбрасывает первый список.

    Поймано на этой самой правке: три кредитные связи были положены под
    ключом `banking_and_finance` в начале словаря, а такой ключ уже стоял в
    конце — Python оставил последний, и связи исчезли, не сказав ни слова.
    Проверить это в рантайме нельзя (словарь уже собран), поэтому смотрим
    ИСХОДНЫЙ ТЕКСТ.
    """
    файл = Path(__file__).resolve().parents[1] / "iki" / "почему.py"
    текст = файл.read_text(encoding="utf-8")
    начало = текст.index("ОТРАСЛЕВЫЕ_СВЯЗИ")
    конец = текст.index("ПОРОГ_ОТКРЫТОЙ", начало)
    ключи = re.findall(r'^    "([a-z_]+)":', текст[начало:конец], re.M)
    повторы = {к for к in ключи if ключи.count(к) > 1}
    assert not повторы, f"ключ отрасли встречается дважды: {повторы}"
