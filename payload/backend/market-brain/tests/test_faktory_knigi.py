# -*- coding: utf-8 -*-
"""Одна книга риска — арифметика долей по факторам, лимиты, сценарии через факторы.

Сторожится не пересказ, а поведение: доля под сбором берётся максимумом узлов,
а не суммой (один мигрант — один остаток); неизмеренный фактор — None, не ноль,
и в сумму удара не входит; лимит превышен — строка с ценой; дроби без точки.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import факторы_книги as фк


def _реестр():
    з = []
    for i in range(10):
        p = {"outstanding_balance": 100.0, "employment": "Наёмный работник",
             "product_ref": "Микрозайм на потребление", "loan_rate": 30.0}
        if i < 4:
            p["employment"] = "Трудовой мигрант"
        elif i < 6:
            p["product_ref"] = "Займ под залог золота"
            p["loan_rate"] = 18.0
        elif i < 7:
            p["product_ref"] = "Агрозайм сезонный"
        з.append({"props": p})
    return з


def test_dolya_pod_sborom_maksimum_a_ne_summa():
    к = фк.факторы(_реестр())
    assert к["есть"]
    # Мигранты 0,4 (RU и KZ — те же люди), агро 0,1: максимум 0,4, не 0,9.
    assert к["факторы"]["сбор"]["доля"] == 0.4
    assert к["факторы"]["залог"]["доля"] == 0.2


def test_neizmerennyy_faktor_none_a_ne_nol():
    к = фк.факторы(_реестр())
    assert к["факторы"]["курс"]["доля"] is None
    assert к["факторы"]["курс"]["обеспечение"] == "ОТКАЗ"
    assert к["факторы"]["ставка"]["доля"] is None       # цена денег не передана


def test_tonkaya_marzha_schitaetsya_pri_cene_deneg():
    к = фк.факторы(_реестр(), стоимость_денег_пп=15.0)
    # Золото 18% при цене денег 15 — запас 3 < 5: тонкие; остальные 30%.
    assert к["факторы"]["ставка"]["доля"] == 0.2


def test_limit_prevyshen_stroka_s_cenoy():
    к = фк.факторы(_реестр())
    н = фк.лимиты(к)
    имена = {с["фактор"] for с in н}
    assert "сбор" in имена                      # 0,4 > 0,35
    с = next(x for x in н if x["фактор"] == "сбор")
    assert с["сверх_лимита"] == 50 and с["обеспечение_лимита"] == "ПРАВИЛО"
    assert not re.search(r"\d\.\d", с["словами"]), с["словами"]


def test_svoy_limit_pomechen_nablyudeniem():
    к = фк.факторы(_реестр())
    н = фк.лимиты(к, {"залог": 0.1})
    с = next(x for x in н if x["фактор"] == "залог")
    assert с["обеспечение_лимита"] == "НАБЛЮДЕНИЕ"


def test_scenarii_cherez_faktory_ne_summiruyut_neizmerennoe():
    к = фк.факторы(_реестр())
    с = фк.сценарии_по_факторам(к, отрасль="mfi")
    assert с["есть"] and с["сценарии"]
    for э in с["сценарии"]:
        for имя, v in э["удар_по_факторам"].items():
            if v is None:
                assert имя in э["не_измерено"]
        assert э["всего_измерено"] == round(sum(
            v for v in э["удар_по_факторам"].values() if v is not None))


def test_v_povestku_stroka_s_cenoy_i_hodom():
    п = фк.в_повестку(_реестр())
    assert [с["ключ"] for с in п] == ["книга:лимит-сбор"]
    с = п[0]
    assert с["на_кону"] == 50 and с["период"] == "в остатке долга"
    assert с["что_делать"] and с["срок_дней"] == 30 and с["если_не"]
    assert "отраслевое правило" in с["откуда"]
    assert not re.search(r"\d\.\d", с["заголовок"]), с["заголовок"]


def test_stavka_i_nadzor_ne_idut_v_povestku_dazhe_za_limitom():
    # Все продукты тонкие (18% при цене денег 15) — фактор «ставка» 100% и за
    # лимитом; «надзор» = «сбор» = 40% и тоже за лимитом. В повестку идёт
    # только «сбор»: остальное — двойной счёт того же знания.
    з = _реестр()
    for р in з:
        р["props"]["loan_rate"] = 18.0
    к = фк.факторы(з, стоимость_денег_пп=15.0)
    assert к["факторы"]["ставка"]["доля"] == 1.0
    свои = {"надзор": 0.1}                       # надзор 0,4 > 0,1 — за лимитом
    assert {н["фактор"] for н in фк.лимиты(к, свои)} >= {"ставка", "надзор", "сбор"}
    assert [с["ключ"] for с in фк.в_повестку(з, стоимость_денег_пп=15.0,
                                             свои_лимиты=свои)] == ["книга:лимит-сбор"]


def test_v_povestku_pusto_bez_narusheniy():
    з = [{"props": {"outstanding_balance": 100.0, "employment": "Наёмный работник",
                    "product_ref": "Микрозайм"}} for _ in range(5)]
    assert фк.в_повестку(з) == []


def test_bez_ostatkov_otkaz():
    к = фк.факторы([{"props": {"employment": "Трудовой мигрант"}}])
    assert к["есть"] is False and к["почему"]
    assert фк.лимиты(к) == []
