# -*- coding: utf-8 -*-
"""Модули 11–14: реестр, стресс-тест, фильтр-вето, командный пункт.

ЧТО ЗДЕСЬ СТОРОЖИТСЯ. Все четыре модуля отвечают уверенным тоном, и в этом
их опасность: неверный вердикт выглядит ровно так же убедительно, как верный.
Поэтому проверки нацелены не на «работает ли», а на «молчит ли там, где надо
молчать» и «не расходятся ли два модуля в одном числе».

Каждый случай ниже — след настоящего дефекта, найденного глазами на живой
выгрузке при зелёных тестах.
"""
from __future__ import annotations

import datetime as _dt

import pytest

from atlas_core import c_suite_cockpit as CK
from atlas_core import risk_gatekeeper as GK
from atlas_core import risk_ledger as RL
from atlas_core import stress_engine as SE
from atlas_core.текст import безубыточная_ставка


# --------------------------------------------------------------------------
# Данные
# --------------------------------------------------------------------------

def _реестр(n=300, дублей=0, без_исхода=0):
    """Реестр договоров: одна строка на номер."""
    из = []
    for i in range(n):
        из.append({"binding_id": "b", "pk": f"NM-{i:05d}", "props": {
            "pk": f"NM-{i:05d}", "product_ref": "Микрозайм",
            "outstanding_balance": 1_000_000.0, "loan_rate": 40.0,
            "overdue_days": (None if i < без_исхода
                             else (120.0 if i % 10 == 0 else 0.0)),
            "period": "2026-01"}})
    # Второй реестр с теми же номерами — ровно тот дефект, что занижал
    # просрочку вдвое (6069 договоров превращались в 11 942).
    for i in range(дублей):
        из.append({"binding_id": "b", "pk": f"NM-{i:05d}", "props": {
            "pk": f"NM-{i:05d}", "product_ref": "Микрозайм",
            "outstanding_balance": 1_000_000.0, "issue_date": "2026-01-01",
            "period": "2026-01"}})
    return из


def _журнал(n=300, платежей=8):
    """Журнал платежей: номер договора повторяется многократно."""
    из = []
    for i in range(n):
        for k in range(платежей):
            из.append({"binding_id": "b", "pk": f"P-{i}-{k}", "props": {
                "pk": f"NM-{i:05d}", "product_ref": "Микрозайм",
                "balance": 100_000.0, "maturity_date": "2027-01-01",
                "region": "Фергана", "period": f"2026-{1 + k:02d}"}})
    return из


РОВНАЯ_ИСТОРИЯ = [1_000_000.0 * (1 + 0.02 * i) for i in range(12)]


# --------------------------------------------------------------------------
# Модуль 11: реестр
# --------------------------------------------------------------------------

def test_chistyy_reestr_prohodit():
    о = RL.validate_and_sync_ledger(_реестр())
    assert о["status"] == RL.СТАТУС_ОК, о["issues"]
    assert о["ground_truth"]["contracts"] == 300


def test_platezhi_ne_schitayutsya_dogovorami():
    """ГЛАВНАЯ ПРОВЕРКА МОДУЛЯ, и она поймала его первую редакцию.

    Платёж НАЗЫВАЕТ свой договор тем же полем, что договор называет себя.
    Опознание «есть номер и есть сумма» подмело 47 838 платежей в договоры.
    Различает их только ФОРМА: в реестре номер один раз, в журнале — много.
    """
    о = RL.validate_and_sync_ledger(_реестр() + _журнал())
    assert о["status"] == RL.СТАТУС_ОК, о["issues"]
    assert о["ground_truth"]["contracts"] == 300, (
        "в договоры попали строки журнала платежей")


def test_odin_dogovor_v_dvuh_reestrah_blokiruet():
    """Дубль занижает просрочку — блокировка, а не предупреждение."""
    о = RL.validate_and_sync_ledger(_реестр(дублей=100))
    assert о["status"] == RL.СТАТУС_ОШИБКА
    коды = {н["код"] for н in о["issues"]}
    assert "keys_duplicated" in коды, коды
    assert о["ground_truth"] is None, "вектор выдан на несошедшемся реестре"


def test_metka_faila_blokiruet():
    """Метка BOM съедает первую колонку, а первой всегда идёт ключ."""
    из = _реестр(n=100)
    из[0]["props"]["﻿pk"] = из[0]["props"].pop("pk")
    о = RL.validate_and_sync_ledger(из)
    assert о["status"] == RL.СТАТУС_ОШИБКА
    assert "bom_in_field" in {н["код"] for н in о["issues"]}


def test_stroka_bez_ishoda_eto_ne_znayu():
    """Незаполненный исход — «не знаю», а не «платит вовремя»."""
    о = RL.validate_and_sync_ledger(_реестр(без_исхода=200))
    assert о["status"] == RL.СТАТУС_ОШИБКА
    assert "outcome_coverage" in {н["код"] for н in о["issues"]}


def test_pustoy_vhod_otkaz_s_adresom():
    о = RL.validate_and_sync_ledger([])
    assert о["status"] == RL.СТАТУС_ОШИБКА
    assert "не станет подставлять" in о["words"]


def test_otpechatok_odinakov_pri_povtornom_schyote():
    """Один и тот же реестр обязан давать один и тот же отпечаток."""
    а = RL.validate_and_sync_ledger(_реестр())["ground_truth"]["fingerprint"]
    б = RL.validate_and_sync_ledger(_реестр())["ground_truth"]["fingerprint"]
    assert а == б


# --------------------------------------------------------------------------
# Модуль 12: стресс-тест
# --------------------------------------------------------------------------

def test_bez_istorii_stress_ne_zapuskaetsya():
    """Конус на выдуманном разбросе не отличить от настоящего."""
    о = SE.run_stress_test(cash=1e9, inflow=1e8, outflow=9e7, history=[1, 2])
    assert о["ok"] is False and о["need_ground_truth"]
    assert "не станет его подставлять" in о["words"]


def test_bez_kassy_otkaz():
    о = SE.run_stress_test(cash=None, inflow=1e8, outflow=9e7,
                           history=РОВНАЯ_ИСТОРИЯ)
    assert о["ok"] is False


def test_tonkaya_podushka_ryvyotsya_a_tolstaya_net():
    """Смысл теста в разнице, а не в абсолютном числе."""
    тонкая = SE.run_stress_test(cash=5e7, inflow=1e8, outflow=1.1e8,
                                history=РОВНАЯ_ИСТОРИЯ, paths=1500)
    толстая = SE.run_stress_test(cash=5e9, inflow=1e8, outflow=1.1e8,
                                 history=РОВНАЯ_ИСТОРИЯ, paths=1500)
    assert тонкая["worst"]["gap_probability"] > толстая["worst"]["gap_probability"]


def test_udar_treh_faktorov_tyazhelee_odnogo():
    """Портфель ломает совпадение, а не один фактор — ради этого модуль."""
    о = SE.run_stress_test(cash=2e8, inflow=1e8, outflow=1.05e8,
                           history=РОВНАЯ_ИСТОРИЯ, paths=1500)
    по_имени = {с["scenario"]: с for с in о["results"] if с["days"] == 180}
    вместе = по_имени["всё сразу: ставка, собираемость, курс"]
    порознь = max(по_имени[и]["gap_probability"] for и in по_имени
                  if и not in ("спокойно",
                               "всё сразу: ставка, собираемость, курс"))
    assert вместе["gap_probability"] >= порознь


def test_odni_i_te_zhe_dannye_dayut_odno_chislo():
    """Случайное зерно давало бы «23%» и «26%» на одних данных."""
    парам = dict(cash=2e8, inflow=1e8, outflow=1.05e8,
                 history=РОВНАЯ_ИСТОРИЯ, paths=1200)
    assert (SE.run_stress_test(**парам)["worst"]["gap_probability"]
            == SE.run_stress_test(**парам)["worst"]["gap_probability"])


def test_pri_nulevykh_veroyatnostyah_hudshiy_ne_nazyvaetsya():
    """ПОЙМАНО НА ЭКРАНЕ: «самый тяжёлый случай — „спокойно“».

    `max` по одинаковым нулям возвращает первый попавшийся. Спокойный
    сценарий, объявленный самым тяжёлым, обесценивает всю таблицу разом.
    """
    о = SE.run_stress_test(cash=1e12, inflow=1e8, outflow=1e6,
                           history=РОВНАЯ_ИСТОРИЯ, paths=1000)
    assert о["worst"]["gap_probability"] == 0.0
    assert "спокойно" not in о["words"]
    assert "Ни один из проверенных сценариев" in о["words"]


def test_nezavisimost_faktorov_nazvana():
    о = SE.run_stress_test(cash=2e8, inflow=1e8, outflow=1.05e8,
                           history=РОВНАЯ_ИСТОРИЯ, paths=1000)
    assert "ЗАНИЖАЕТ хвост" in о["independence_note"]


# --------------------------------------------------------------------------
# Модуль 13: фильтр-вето
# --------------------------------------------------------------------------

def _капитал(доля_потерь=0.196, ставка=33.0, цена=15.0):
    return {"ok": True, "funding_cost": цена, "basis": "правило",
            "segments": [{"segment": "Займ под залог золота", "rate": ставка,
                          "bad_share": доля_потерь, "balance": 1e9,
                          "contracts": 400, "margin_pp": ставка - цена
                                                        - доля_потерь * 100,
                          "headroom_pp": 1.0}]}


def test_sboy_dannyh_blokiruet_lyubuyu_zayavku():
    """ТРЕБОВАНИЕ ТЗ. Вето стоит на ДАННЫХ, и это сказано отдельным полем.

    Иначе комитет примется чинить хорошую заявку вместо выгрузки.
    """
    сторож = GK.RiskGatekeeper(ledger=RL.validate_and_sync_ledger(
        _реестр(дублей=100)), capital=_капитал())
    в = сторож.judge({"product": "Микрозайм", "amount": 1e6, "rate": 90.0})
    assert в["verdict"] == GK.REJECT
    assert в["blocked_by"] == "ledger"
    assert "не по чему" in в["why"]


def test_ubytochnaya_vydacha_poluchaet_veto():
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital=_капитал())
    в = сторож.judge({"product": "Займ под залог золота",
                      "amount": 5e8, "rate": 33.0})
    assert в["verdict"] == GK.REJECT and в["blocked_by"] is None
    # 33,0 − 15,0 − 19,6 = −1,6 → в ноль выходит на 34,6%. Число посчитано
    # от стенда, а не переписано с живой выгрузки: там доля потерь другая, и
    # первая редакция проверки ждала 34,7% просто потому, что видела его на
    # экране. Проверка, списанная с экрана, сторожит экран, а не расчёт.
    assert "34,6" in в["action"]


def test_pribylnaya_vydacha_prohodit():
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital=_капитал())
    в = сторож.judge({"product": "Займ под залог золота",
                      "amount": 1e6, "rate": 60.0})
    assert в["verdict"] == GK.APPROVE


def test_slishkom_krupnaya_vydacha_pravitsya_a_ne_zapreshchaetsya():
    """«Нельзя» без «а как можно» комитет обходит, а не исполняет."""
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital=_капитал(),
                               free_cash=1e8)
    в = сторож.judge({"product": "Займ под залог золота",
                      "amount": 1e9, "rate": 60.0})
    assert в["verdict"] == GK.MODIFY
    assert "уменьшить" in в["action"]


def test_dolya_poter_beryotsya_po_produktu_a_ne_po_portfelyu():
    """ПОЙМАНО В ОТЧЁТЕ: вето пропускало продукт, который командный пункт
    строкой ниже объявлял убыточным. Число существовало и не бралось.
    """
    реестр = {"status": "OK", "ground_truth": {"bad_share": 0.126}}
    сторож = GK.RiskGatekeeper(ledger=реестр, capital=_капитал(0.196))
    в = сторож.judge({"product": "Займ под залог золота",
                      "amount": 5e8, "rate": 33.0})
    assert в["verdict"] == GK.REJECT, (
        "взята общая доля потерь 12,6% вместо продуктовой 19,6%")


def test_novyy_produkt_poluchaet_ogovorku_vsluh():
    реестр = {"status": "OK", "ground_truth": {"bad_share": 0.126}}
    сторож = GK.RiskGatekeeper(ledger=реестр, capital=_капитал())
    в = сторож.judge({"product": "Совсем новый", "amount": 1e6, "rate": 60.0})
    assert в["caveat"] and "нет" in в["caveat"]
    assert в["caveat"] in в["words"], "оговорка не дошла до текста вердикта"


def test_raroc_eto_zapros_dannyh_a_ne_chislo():
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital=_капитал())
    в = сторож.judge({"product": "Займ под залог золота",
                      "amount": 1e6, "rate": 60.0})
    assert в["raroc"]["value"] is None
    assert в["raroc"]["need_ground_truth"] is True


def test_ogovorka_ne_perehodit_na_sleduyushchuyu_zayavku():
    реестр = {"status": "OK", "ground_truth": {"bad_share": 0.126}}
    сторож = GK.RiskGatekeeper(ledger=реестр, capital=_капитал())
    сторож.judge({"product": "Совсем новый", "amount": 1e6, "rate": 60.0})
    второй = сторож.judge({"product": "Займ под залог золота",
                           "amount": 1e6, "rate": 60.0})
    assert второй["caveat"] is None


# --------------------------------------------------------------------------
# Модуль 14: командный пункт
# --------------------------------------------------------------------------

def test_nehvatka_dannyh_nikogda_ne_zelyonaya():
    """ГЛАВНОЕ ПРАВИЛО МОДУЛЯ. Зелёный там, где нечего было посчитать,
    ЗАКРЫВАЕТ вопрос, который никто не открывал."""
    итог = CK.build_cockpit()
    assert итог["overall"] == CK.СЕРЫЙ
    assert итог["unknown_zones"] == 4
    assert all(з["color"] == CK.СЕРЫЙ for з in итог["zones"])


def test_seroe_nazyvaetsya_dazhe_pri_zelyonom_obshchem():
    """Зелёный при двух серых — это «половину не смотрели»."""
    итог = CK.build_cockpit(
        ledger=RL.validate_and_sync_ledger(_реестр()),
        stress=SE.run_stress_test(cash=1e12, inflow=1e8, outflow=1e6,
                                  history=РОВНАЯ_ИСТОРИЯ, paths=800))
    assert итог["overall"] == CK.ЗЕЛЁНЫЙ
    assert итог["unknown_zones"] == 2
    assert "не «хорошо»" in итог["words"]


def test_sboy_reestra_krasit_krasnym():
    итог = CK.build_cockpit(ledger=RL.validate_and_sync_ledger(
        _реестр(дублей=100)))
    assert итог["overall"] == CK.КРАСНЫЙ
    assert итог["zones"][0]["color"] == CK.КРАСНЫЙ


def test_kazhdaya_seraya_zona_govorit_chego_ey_ne_hvataet():
    """Отказ без адреса бесполезен: серая зона обязана назвать выгрузку."""
    for з in CK.build_cockpit()["zones"]:
        assert з["need"], f"зона «{з['zone']}» молчит о том, что ей нужно"


def test_padezh_v_schyote_zayavok():
    """«1 заявок проходят» директор читает как небрежность."""
    одна = CK._зона_решений([{"verdict": "APPROVE", "basis": "правило"}])
    assert "1 заявка проходит" in одна["fact"]


def test_minus_a_ne_defis():
    """Дефис в роли минуса читается как перенос."""
    капитал = _капитал(0.196)
    зона = CK._зона_маржи(капитал)
    assert "−" in зона["fact"] and "-" not in зона["fact"]


def test_porog_stavki_odin_vo_vseh_modulyah():
    """ПОЙМАНО В ОТЧЁТЕ: в соседних строках стояли 34,7% и 35,7%.

    Каждое число было по-своему верным, но директор видит два ответа на
    один вопрос и справедливо не верит обоим.
    """
    капитал = _капитал(0.196)
    с = капитал["segments"][0]
    в_ноль = безубыточная_ставка(с["rate"], с["margin_pp"])
    зона = CK._зона_маржи(капитал)
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital=капитал)
    вердикт = сторож.judge({"product": с["segment"], "amount": 1e6,
                            "rate": с["rate"]})
    метка = f"{в_ноль:.1f}".replace(".", ",")
    assert метка in зона["action"]
    assert метка in вердикт["action"]


def test_shagi_idut_ot_krasnogo_k_zelyonomu():
    итог = CK.build_cockpit(
        ledger=RL.validate_and_sync_ledger(_реестр(дублей=100)),
        capital=_капитал(0.196))
    цвета = [з["zone"] for з in итог["zones"]]
    assert итог["steps"], "красный статус без единого шага"
    assert итог["steps"][0]["zone"] in цвета


if __name__ == "__main__":                                   # pragma: no cover
    pytest.main([__file__, "-q"])


def test_podpis_demonstracii_ne_nazyvaet_dannye_klienta_vydumannymi():
    """Подпись под показом зависит от того, ЧЬИ это числа.

    `_демо_портфель` берёт живые выгрузки клиента, если они подключены, — и
    прежняя фраза «вход демонстрации, а не чей-то измеренный портфель»
    говорила клиенту, что его собственные 6069 договоров выдуманы. Хуже
    неверной похвалы только неверное самоуничижение: оно обесценивает
    верный расчёт.
    """
    from run_demo import _свои_данные
    демо = [{"binding_id": "демо-реестр", "props": {}} for _ in range(50)]
    свои = [{"binding_id": "b_0d0283da2a37f0", "props": {}} for _ in range(50)]
    assert _свои_данные(демо) is False
    assert _свои_данные(свои) is True


# --------------------------------------------------------------------------
# Падение маржинальности и RAROC
# --------------------------------------------------------------------------

def _два_сегмента():
    """Портфель из двух продуктов с разной маржой и разным весом."""
    return {"ok": True, "funding_cost": 15.0, "basis": "правило", "segments": [
        {"segment": "Крупный", "rate": 46.0, "bad_share": 0.12,
         "balance": 9e9, "contracts": 3000, "margin_pp": 19.0,
         "headroom_pp": 19.0},
        {"segment": "Мелкий", "rate": 33.0, "bad_share": 0.196,
         "balance": 1e9, "contracts": 400, "margin_pp": -1.6,
         "headroom_pp": -1.6}]}


def test_srednyaya_marzha_vzveshena_po_ostatku():
    """Простое среднее приравняло бы продукт на 400 договоров к продукту на
    3000. Директора интересует, сколько зарабатывают ЕГО ДЕНЬГИ."""
    from atlas_core.capital_engine import средняя_маржа
    м = средняя_маржа(_два_сегмента()["segments"])
    # Взвешенная: (19,0×9 + (−1,6)×1) / 10 = 16,94. Простая была бы 8,7.
    assert м == pytest.approx(16.94, abs=0.05)


def test_padenie_marzhinalnosti_v_konkretnyh_cifrah():
    """ТРЕБОВАНИЕ ТЗ. Одна маржа сама по себе директору мало что говорит:
    «18 пунктов» — много или мало, зависит от остального его портфеля."""
    from atlas_core.capital_engine import падение_маржи
    о = падение_маржи(-1.6, _два_сегмента()["segments"], сумма=5e8)
    assert о["delta_pp"] == pytest.approx(-18.54, abs=0.05)
    assert о["cost_per_year"] == pytest.approx(92_700_000, rel=0.01)
    assert "НИЖЕ" in о["words"]


def test_zayavka_luchshe_portfelya_nazyvaetsya_vyshe():
    from atlas_core.capital_engine import падение_маржи
    о = падение_маржи(25.0, _два_сегмента()["segments"], сумма=1e8)
    assert о["delta_pp"] > 0 and "ВЫШЕ" in о["words"]


def test_bez_marzhi_portfelya_sravnenie_otkazyvaetsya():
    from atlas_core.capital_engine import падение_маржи
    о = падение_маржи(10.0, [], сумма=1e8)
    assert о["delta_pp"] is None and "сравнить не с чем" in о["words"]


def test_verdikt_neset_otryv_ot_portfelya():
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"},
                               capital=_два_сегмента())
    в = сторож.judge({"product": "Мелкий", "amount": 5e8, "rate": 33.0})
    assert в["margin_vs_portfolio"]["delta_pp"] is not None
    assert "НИЖЕ" in в["margin_vs_portfolio"]["words"]


def test_raroc_obyasnyaet_pochemu_naivnoe_chislo_vryot():
    """RAROC не считается, и отказ НАЗЫВАЕТ причину числом.

    При независимых дефолтах капитал уходит в ноль с ростом числа договоров:
    на выгрузке МФО выходит −39% у продукта на 448 договоров и 1095% у
    продукта на 2000. Второе не означает ничего, кроме размера сегмента.
    Такой RAROC ранжировал бы продукты по величине, выдавая это за поправку
    на риск, — то есть был бы опаснее своего отсутствия.
    """
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"},
                               capital=_два_сегмента())
    r = сторож.judge({"product": "Мелкий", "amount": 1e6,
                      "rate": 60.0})["raroc"]
    assert r["value"] is None and r["need_ground_truth"] is True
    assert "1095" in r["why"], "отказ не показывает, почему число врёт"
    assert any("помесячн" in к.lower() for к in r["columns"]), (
        "отказ не называет выгрузку, которая его снимет")


def test_naivnyy_raroc_deystvitelno_razletaetsya():
    """Проверка САМОГО ДОВОДА, а не пересказа его словами.

    Если бы капитал считался по независимым дефолтам, доходность у крупного
    сегмента была бы в разы выше только из-за числа договоров. Здесь это
    воспроизведено арифметикой: довод в отказе обязан быть верным, иначе
    отказ — просто удобная отговорка.
    """
    import math

    def наивный(p, N, сумма, маржа):
        капитал = сумма * 2.326 * math.sqrt(p * (1 - p) / N)
        return (сумма * маржа / 100.0) / капитал

    мелкий = наивный(0.196, 448, 5e8, 8.0)
    крупный = наивный(0.123, 3000, 5e8, 8.0)
    assert крупный > мелкий * 2, (
        "довод неверен: капитал не разлетается с ростом числа договоров")


# --- два места, найденных глазами на живом экране (19.09.2026) ---------------

def test_otkaz_veto_nazyvaet_svoy_predmet():
    """Строка вето БЕЗ НАЗВАНИЯ: сумма и запрет есть, предмет — нет.

    Имя заявки известно вызывающему коду и терялось ровно в ветке «не
    хватает данных»: отказ возвращал `product: None`. На экране владельца
    третья строка вето стояла с пустой первой колонкой.
    """
    сторож = GK.RiskGatekeeper(ledger={"status": "OK"}, capital={"ok": True},
                               stress={"ok": True}, free_cash=1e9)
    в = сторож.judge({"product": "Выдача на всю свободную кассу",
                      "amount": 2_570_000_000.0, "rate": None})
    assert в["verdict"] == GK.REJECT
    assert "не хватает данных" in в["why"]
    assert в["product"] == "Выдача на всю свободную кассу", в


def test_bez_razryva_hudshiy_ne_nazyvaetsya():
    """«Худший сценарий — „спокойно“» обесценивает таблицу разом.

    Когда ни один сценарий не доводит до разрыва, `max` по одинаковым нулям
    возвращает первый попавшийся — и спокойный объявляется самым тяжёлым.
    Отсутствие разрыва — это свой ответ, а не худший случай с нулём.
    """
    спокойно = {"ok": True, "any_gap": False, "basis": "ПРАВИЛО",
                "results": [{"scenario": "спокойно", "days": 30,
                             "gap_probability": 0.0},
                            {"scenario": "втроём", "days": 180,
                             "gap_probability": 0.0}],
                "worst": {"scenario": "спокойно", "days": 30,
                          "gap_probability": 0.0}}
    зона = CK._зона_ликвидности(спокойно)
    assert "спокойно" not in зона["fact"], зона
    assert "не доводит до кассового разрыва" in зона["fact"], зона

    # И обратная сторона: там, где разрыв есть, худший обязан быть назван.
    сразрывом = dict(спокойно)
    сразрывом["any_gap"] = True
    сразрывом["worst"] = {"scenario": "втроём", "days": 180,
                          "gap_probability": 0.07}
    зона2 = CK._зона_ликвидности(сразрывом)
    assert "втроём" in зона2["fact"], зона2
