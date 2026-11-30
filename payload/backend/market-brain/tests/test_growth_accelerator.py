# -*- coding: utf-8 -*-
"""Модуль 15: контур роста и замок, без которого он опасен.

ГЛАВНОЕ, ЧТО ЗДЕСЬ СТОРОЖИТСЯ. Индекс ускорения делится на уязвимость. У
такой дроби два способа выдать максимальную агрессию: когда риска правда нет
— и когда риск НЕ ПОСЧИТАН. Второе встречается чаще, и приказ наступать на
незнании хуже любого пропущенного роста.
"""
from __future__ import annotations

import pytest

from atlas_core import growth_accelerator as GA
from atlas_core.апокалипсис import уязвимость


def _филиалы():
    """Три филиала с разной маржой и разным объёмом."""
    return [
        {"регион": "Фергана", "договоров": 1400, "остаток": 6.9e9,
         "ставка": 40.0, "доля_плохих": 0.18, "маржа_пп": 8.2},
        {"регион": "Ташкент", "договоров": 1500, "остаток": 6.2e9,
         "ставка": 42.0, "доля_плохих": 0.08, "маржа_пп": 18.4},
        {"регион": "Бухарская область", "договоров": 380, "остаток": 1.9e9,
         "ставка": 41.0, "доля_плохих": 0.09, "маржа_пп": 16.6},
    ]


# --------------------------------------------------------------------------
# Замок: непосчитанная уязвимость — не разрешение
# --------------------------------------------------------------------------

def test_bez_omegi_otkaz_a_ne_maksimalnaya_agressiya():
    """САМАЯ ВАЖНАЯ ПРОВЕРКА ФАЙЛА.

    При ε = 1e-4 из задания непосчитанная уязвимость дала бы индекс в десять
    тысяч раз больше обычного: приказ наступать со всей силой ровно тогда,
    когда платформа знает о положении меньше всего.
    """
    g = GA.GrowthAccelerator(omega=None, свободные_деньги=1e9)
    итог = g.evaluate_market_opportunities(regional_data=_филиалы())
    assert итог["ok"] is False
    assert итог["status"] == GA.СТАТУС_НЕ_ЗНАЮ
    assert итог["need_ground_truth"] is True
    assert "НЕ «рисков нет»" in итог["words"]
    директива = g.get_allocation_directive(итог)
    assert директива["ok"] is False


def test_omega_iz_kontura_katastrof_pustaya_pri_pustyh_dannyh():
    """Ω возвращает None, а не ноль: источник замка — там."""
    assert уязвимость(cash=None, inflow=None, outflow=None)["omega"] is None


def test_znamenatel_imeet_pol_a_ne_epsilon():
    """Каталог — восемь эпизодов, а не все возможные.

    Компания, пережившая все восемь, уязвима не на ноль, а на «мы не нашли,
    чем её убить, среди восьми известных случаев». Без пола индекс мерил бы
    близость знаменателя к нулю — тот же дефект, из-за которого в модуле 13
    отказались от наивного RAROC.
    """
    g = GA.GrowthAccelerator(omega=0.0)
    assert g._знаменатель() == GA.МИНИМАЛЬНАЯ_УЯЗВИМОСТЬ
    # Индекс при нулевой уязвимости конечен и не улетает в тысячи
    п = g.индекс(доходность=18.0, вес_спроса=1.0, гео=1.0)
    assert п is not None and п < 1000


def test_indeks_pustoy_pri_neizvestnom_vhode():
    """Индекс с подставленной единицей вместо неизвестного выглядит точно
    так же, как настоящий, и в этом вся опасность."""
    g = GA.GrowthAccelerator(omega=0.2)
    assert g.индекс(доходность=None, вес_спроса=1.0, гео=1.0) is None
    assert GA.GrowthAccelerator(omega=None).индекс(18.0, 1.0, 1.0) is None


# --------------------------------------------------------------------------
# Пороги статуса
# --------------------------------------------------------------------------

@pytest.mark.parametrize("омега,ожидается", [
    (0.10, GA.СТАТУС_РОСТ),
    (0.45, GA.СТАТУС_ОСТОРОЖНО),
    (0.82, GA.СТАТУС_КОНСЕРВАЦИЯ),
])
def test_status_zavisit_ot_uyazvimosti(омега, ожидается):
    g = GA.GrowthAccelerator(omega=омега, свободные_деньги=3.6e9)
    д = g.get_allocation_directive(
        g.evaluate_market_opportunities(regional_data=_филиалы()))
    assert д["status"] == ожидается


def test_pri_konservatsii_deneg_ne_napravlyaetsya():
    g = GA.GrowthAccelerator(omega=0.82, свободные_деньги=3.6e9)
    д = g.get_allocation_directive(
        g.evaluate_market_opportunities(regional_data=_филиалы()))
    assert д["доля_ликвидности"] == 0.0 and д["сумма"] is None
    assert "Остановите расширение" in д["делайте"]


def test_otkaz_ot_rosta_tozhe_prikaz_so_srokom():
    """Консервация — не пустая строка: у неё есть шаг, срок и цена бездействия."""
    g = GA.GrowthAccelerator(omega=0.82, свободные_деньги=3.6e9)
    д = g.get_allocation_directive(
        g.evaluate_market_opportunities(regional_data=_филиалы()))
    assert д["срок_дней"] and д["если_не"] and д["почему"]
    from iki.распоряжение import одним_шагом
    assert одним_шагом(д["делайте"])


def test_ubytochnye_filialy_ne_poluchayut_deneg():
    """Наращивать убыток — не рост."""
    убыточные = [{**ф, "маржа_пп": -2.0} for ф in _филиалы()]
    g = GA.GrowthAccelerator(omega=0.05, свободные_деньги=3.6e9)
    д = g.get_allocation_directive(
        g.evaluate_market_opportunities(regional_data=убыточные))
    assert д["status"] == GA.СТАТУС_КОНСЕРВАЦИЯ
    assert "пересоберите условия выдачи" in д["делайте"]


# --------------------------------------------------------------------------
# Порядок и текст
# --------------------------------------------------------------------------

def test_spisok_otsortirovan_po_tomu_chto_obeshchaet_zagolovok():
    """ПОЙМАНО НА ЖИВОЙ ВЫГРУЗКЕ: подпись «по заработку», порядок по индексу.

    Список шёл 18,4 → 17,4 → 10,5 → 8,2 → 14,8 → 16,6 под заголовком «филиалы
    по заработку после риска».
    """
    g = GA.GrowthAccelerator(omega=0.2, свободные_деньги=1e9)
    строки = g.evaluate_market_opportunities(
        regional_data=_филиалы())["opportunities"]
    маржи = [с["маржа_пп"] for с in строки]
    assert маржи == sorted(маржи, reverse=True), маржи


def test_razryv_schitaetsya_mezhdu_nastoyashchimi_kontsami():
    """Первая редакция брала концы списка по индексу и называла худшим филиал
    с 16,6 при настоящем худшем в 8,2: разрыв выходил вшестеро меньше, и в
    успокаивающую сторону."""
    g = GA.GrowthAccelerator(omega=0.2, свободные_деньги=1e9)
    текст = g.evaluate_market_opportunities(
        regional_data=_филиалы())["words"]
    assert "Фергана" in текст, текст
    assert "10,2 пункта" in текст or "10,1 пункта" in текст, текст


def test_dolya_obyoma_ne_dvigaet_indeks():
    """Точка роста — где спроса больше, чем присутствия, а не наоборот.

    Крупный филиал со средней маржой не должен обгонять мелкий с высокой
    только потому, что он крупный.
    """
    g = GA.GrowthAccelerator(omega=0.2, свободные_деньги=1e9)
    строки = g.evaluate_market_opportunities(regional_data=_филиалы())
    по_индексу = sorted([с for с in строки["opportunities"]
                         if с["П"] is not None], key=lambda с: -с["П"])
    # Фергана крупнейшая по остатку и худшая по марже — она не должна быть
    # первой ни при каком весе спроса.
    assert по_индексу[0]["регион"] != "Фергана"


def test_spravochnik_regionov_pomechen_kak_ne_zamer():
    """Веса регионов — догадка о спросе, и файл обязан это говорить."""
    к = GA.регионы_справочно()
    assert к.get("_обеспечение") == "правило"
    assert "НЕ ЗАМЕР" in к.get("_что_это", "")


def test_neizvestnyy_region_ne_ubivaet_raschyot():
    """Филиал, которого нет в справочнике, считается по своим числам."""
    свой = [{"регион": "Неизвестная область", "договоров": 200,
             "остаток": 1e9, "ставка": 40.0, "доля_плохих": 0.1,
             "маржа_пп": 15.0}]
    g = GA.GrowthAccelerator(omega=0.2, свободные_деньги=1e9)
    итог = g.evaluate_market_opportunities(regional_data=свой)
    assert итог["ok"] and итог["opportunities"][0]["П"] is not None
    assert итог["opportunities"][0]["гео_известен"] is False


def test_bez_filialov_otkaz_a_ne_vydumannyy_region():
    g = GA.GrowthAccelerator(omega=0.2, свободные_деньги=1e9, записи=[])
    итог = g.evaluate_market_opportunities()
    assert итог["ok"] is False and итог["need_ground_truth"] is True


def test_drobi_zapyatoy_a_ne_tochkoy():
    import re

    g = GA.GrowthAccelerator(omega=0.82, свободные_деньги=3.6e9)
    в = g.evaluate_market_opportunities(regional_data=_филиалы())
    д = g.get_allocation_directive(в)
    for т in (в["words"], д["делайте"], д["если_не"], д["почему"]):
        assert not re.search(r"\d\.\d", т), т
