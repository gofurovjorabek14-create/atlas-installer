# -*- coding: utf-8 -*-
"""Модули 9 и 10: порог рентабельности и поведенческие сегменты.

ЧТО ЗДЕСЬ СТОРОЖИТСЯ — ОДНО И ТО ЖЕ В ДВУХ МОДУЛЯХ: **платформа не имеет
права выдавать за знание то, что не проверено.**

Модуль 9 (`capital_engine`) считает АРИФМЕТИКУ: ставка минус цена денег минус
потери. Это проверяемо на бумаге за минуту. Он НЕ предсказывает ставку ЦБ —
такой контур в платформе уже строился (`iki/реакция_регулятора.py`) и проверку
не прошёл: на 565 страно-годах отрыв 0,4 / 1,8 / 6,8 п.п. при собственной
погрешности 5,6 п.п.

Модуль 10 (`segment_marketing`) режет базу на поведенческие кластеры — и
кластеры не значат НИЧЕГО, пока не отличились по исходу на клиентах, которых
кластеризация не видела. Алгоритм не умеет отказываться: он разложит на четыре
группы и чистый шум, а человек найдёт в портретах смысл. Замерено на живой
выгрузке: кластеры показали отрывы 5–6 пунктов на половине поиска и НЕ устояли
на 203 отложенных клиентах. Без этой проверки модуль выдал бы четыре уверенных
сегмента и директивы на пустом месте.
"""

from __future__ import annotations

import hashlib
import random

import pytest

from atlas_core import capital_engine as ce
from atlas_core import segment_marketing as sm


# --------------------------------------------------------------------------
# Данные для проверок
# --------------------------------------------------------------------------

def _contract(i, *, rate, bad, product="Микрозайм", balance=1_000_000.0,
              client=None):
    return {"binding_id": "b", "pk": f"NM-{i:06d}", "props": {
        "pk": f"NM-{i:06d}", "overdue_days": 120.0 if bad else 0.0,
        "outstanding_balance": balance, "balance": balance,
        "loan_rate": rate, "product_ref": product,
        "name": client or f"CL-{i:06d}", "region": "Фергана"}}


def _cash(month, rate=15.0):
    return {"binding_id": "c", "pk": f"K-{month}", "props": {
        "period": month, "balance": 3_600_000_000.0, "loan_rate": rate,
        "name": 0}}


def _portfolio(*, rate=40.0, bad_share=0.10, n=200, product="Микрозайм",
               funding=15.0):
    из = [_cash(f"2026-{m:02d}", funding) for m in range(1, 9)]
    for i in range(n):
        из.append(_contract(i, rate=rate, bad=(i % 100) < bad_share * 100,
                            product=product))
    return из


# --------------------------------------------------------------------------
# Модуль 9: порог рентабельности
# --------------------------------------------------------------------------

def test_bezubytochnost_eto_prostaya_arifmetika():
    """Порог = ставка − ожидаемые потери. Проверяемо на бумаге за минуту."""
    assert ce.breakeven(40.0, 0.10) == pytest.approx(30.0)
    assert ce.breakeven(33.0, 0.196) == pytest.approx(13.4, abs=0.05)
    assert ce.breakeven(None, 0.1) is None


def test_segment_v_minuse_nahoditsya():
    """Ставка 33%, потери 19,6%, деньги 15% → маржа отрицательная."""
    о = ce.analyze(_portfolio(rate=33.0, bad_share=0.20, funding=15.0))
    assert о["ok"], о
    с = о["segments"][0]
    assert с["margin_pp"] < 0, с
    д = [x for x in о["directives"] if x["action"] == "остановить выдачу"]
    assert д, о["directives"]
    assert "увеличивает убыток" in д[0]["why"]


def test_pribylnyy_segment_poluchaet_narashchivat():
    о = ce.analyze(_portfolio(rate=46.0, bad_share=0.10, funding=15.0))
    д = [x for x in о["directives"] if x["action"] == "наращивать"]
    assert д, о["directives"]


def test_scenarii_eto_voprosy_a_ne_predskazaniya():
    """Платформа не говорит «ставка вырастет». Она говорит «при росте на N».

    Разница в том, кто отвечает за «если»: во втором случае — рынок.
    """
    о = ce.analyze(_portfolio(rate=20.0, bad_share=0.03, funding=15.0))
    с = о["segments"][0]
    сдвиги = [сц["shift_pp"] for сц in с["scenarios"]]
    assert 0.0 in сдвиги, "нет точки «сейчас» — не с чем сравнивать"
    маржи = [сц["margin_pp"] for сц in с["scenarios"]]
    assert маржи == sorted(маржи, reverse=True), "маржа обязана падать с ростом"
    # ни одно поле не утверждает, что сдвиг ПРОИЗОЙДЁТ
    assert "prediction" not in с and "forecast" not in с


def test_bez_vygruzok_zapros_ground_truth_a_ne_vydumannye_chisla():
    """ГЛАВНАЯ ПРОВЕРКА ЧЕСТНОСТИ. Модуль, печатающий правдоподобные цифры
    без данных, опаснее модуля, который молчит."""
    о = ce.analyze([])
    assert о["ok"] is False and о["need_ground_truth"] is True
    assert "реестр договоров" in о["columns"]
    assert "касса" in о["columns"]
    assert "не станет подставлять" in о["words"]


def test_bez_stavki_fondirovaniya_otkaz():
    без_кассы = [_contract(i, rate=40.0, bad=False) for i in range(200)]
    о = ce.analyze(без_кассы)
    assert о["ok"] is False and о["need_ground_truth"]


def test_stavka_vzveshena_po_ostatku_a_ne_po_dogovoram():
    """Сто мелких займов под 60% и один крупный под 20%: деньги лежат под 20."""
    из = [_cash(f"2026-{m:02d}") for m in range(1, 9)]
    for i in range(100):
        из.append(_contract(i, rate=60.0, bad=False, balance=10_000.0))
    for i in range(100, 200):
        из.append(_contract(i, rate=20.0, bad=False, balance=1_000_000.0))
    с = ce.segments(из)[0]
    assert с["rate"] < 25.0, (
        f"ставка {с['rate']} посчитана по договорам, а не по деньгам")


def test_dopushchenie_o_poteryah_nazvano():
    о = ce.analyze(_portfolio())
    assert "не измерена" in о["assumption"]
    assert "худший случай" in о["assumption"]


def test_v_slovah_net_tochek_v_drobyah():
    import re

    о = ce.analyze(_portfolio(rate=33.0, bad_share=0.20))
    тексты = [о["words"], о["assumption"]] + [д["why"] for д in о["directives"]]
    for т in тексты:
        assert not re.search(r"\d\.\d", т), т


# --------------------------------------------------------------------------
# Модуль 10: поведенческие сегменты
# --------------------------------------------------------------------------

def _ops(client, *, per_month, amount, jitter, months=8, seed=1):
    """Операции одного клиента с заданным ритмом и разбросом."""
    # НЕ `hash(client)`: встроенный хеш строки в Python свой в КАЖДОМ запуске
    # процесса. Стенд от него получался разным при каждом прогоне, и проверка
    # директив падала в одиночку, а в паре с другим файлом проходила — потому
    # что зависела от того, что успело израсходовать общий генератор. Замер
    # модуля по такому стенду был одной попыткой из многих, а не замером.
    устойчивый = int(hashlib.sha256(client.encode("utf-8")).hexdigest()[:8], 16)
    r = random.Random(устойчивый % 10000 + seed)
    из = []
    день = 1
    for м in range(months):
        for _ in range(per_month):
            день += max(1, int(30 / per_month * (1 + r.uniform(-jitter, jitter))))
            месяц = 1 + (день // 30) % 12
            год = 2026 + (день // 365)
            д = 1 + день % 28
            из.append({"binding_id": "k", "pk": f"C-{client}-{len(из)}",
                       "props": {"name": client, "balance": amount * (
                           1 + r.uniform(-jitter, jitter)),
                           "period": f"{год}-{месяц:02d}-{д:02d} 10:00:00"}})
    return из


def _behavioural(n=400, signal=True, seed=1):
    """База, где ритмичные клиенты платят лучше — если ``signal``."""
    r = random.Random(seed)
    из = [_cash(f"2026-{m:02d}") for m in range(1, 9)]
    for i in range(n):
        ритмичный = i % 2 == 0
        клиент = f"CL-{i:05d}"
        риск = 0.06 if (signal and ритмичный) else (0.34 if signal else 0.20)
        из.append(_contract(i, rate=40.0, bad=r.random() < риск, client=клиент))
        из += _ops(клиент, per_month=(2 if ритмичный else 9),
                   amount=(3_000_000.0 if ритмичный else 300_000.0),
                   jitter=(0.05 if ритмичный else 0.9), seed=seed)
    return из


def test_nahodit_podstroennyy_povedencheskiy_signal():
    """ГЛАВНАЯ ПРОВЕРКА НАХОДКИ. Ритмичные платят вчетверо лучше — это должно
    подтвердиться на клиентах, которых кластеризация не видела."""
    о = sm.analyze(_behavioural(signal=True), funding_cost=15.0)
    assert о["ok"], о
    assert о["confirmed"] >= 1, о["words"]
    подтв = [к for к in о["clusters"] if к["confirmed"]]
    assert any(abs(к["gap_pp"]) >= sm.MIN_GAP_PP for к in подтв)
    assert о["directives"], "подтверждённый кластер без директивы"


def test_bez_signala_molchit_i_ne_vydayot_direktiv():
    """ГЛАВНАЯ ПРОВЕРКА ЧЕСТНОСТИ.

    Кластеры красиво раскладываются и на чистом шуме. Модуль обязан показать
    портреты и НЕ выдать директив.
    """
    о = sm.analyze(_behavioural(signal=False), funding_cost=15.0)
    assert о["ok"]
    assert о["confirmed"] == 0, [к["name"] for к in о["clusters"] if к["confirmed"]]
    assert о["directives"] == []
    assert "не найдено" in о["words"] or "не отличился" in о["words"]


def test_klasterizaciya_ustoychiva():
    """Один и тот же портфель обязан дать одно и то же разбиение.

    Со случайным стартом k-means клиент открыл бы платформу дважды и увидел
    два разных разбиения своей базы.
    """
    база = _behavioural(signal=True)
    а = [(к["clients"], к["bad_share"]) for к in sm.analyze(база)["clusters"]]
    б = [(к["clients"], к["bad_share"]) for к in sm.analyze(база)["clusters"]]
    assert а == б


def test_imena_klasterov_razlichayutsya():
    """ПОЙМАНО НА ЖИВЫХ ДАННЫХ: все четыре кластера получили одно имя.

    Абсолютные пороги на однородной базе называют всех одинаково, и отчёт из
    четырёх одинаковых строк не различает ничего.
    """
    о = sm.analyze(_behavioural(signal=True))
    имена = [к["name"] for к in о["clusters"]]
    assert len(set(имена)) == len(имена), имена


def test_stavka_ne_nizhe_stoimosti_deneg():
    """Маркетинг, не знающий цены денег, продаёт убыток."""
    о = sm.analyze(_behavioural(signal=True), funding_cost=15.0)
    привлекать = [д for д in о["directives"] if д["action"] == "привлекать"]
    assert привлекать
    assert привлекать[0]["rate_floor"] == pytest.approx(15.0)
    assert "не ниже" in привлекать[0]["rate_note"]


def test_bez_ceny_deneg_stavka_ne_nazyvaetsya():
    о = sm.analyze(_behavioural(signal=True), funding_cost=None)
    привлекать = [д for д in о["directives"] if д["action"] == "привлекать"]
    if привлекать:
        assert "rate_floor" not in привлекать[0]
        assert "неизвестна" in привлекать[0]["rate_note"]


def test_bez_operaciy_zapros_ground_truth():
    только_договоры = [_contract(i, rate=40.0, bad=False) for i in range(300)]
    о = sm.analyze(только_договоры)
    assert о["ok"] is False and о["need_ground_truth"]
    assert "операции по картам" in о["columns"]


def test_operacii_opoznayutsya_polozhitelno():
    """Касса и платежи не должны попадать в операции по картам: опознание от
    противного в этой платформе трижды приводило к тому, что считалось не то."""
    из = [_cash("2026-01")] + _ops("CL-1", per_month=3, amount=1e6, jitter=0.1)
    из.append({"binding_id": "p", "pk": "P-1", "props": {
        "pk": "NM-000001", "balance": 500.0, "period": "2026-01-05"}})
    операции, _ = sm.split_records(из)
    assert all(str(о.get("name") or "").startswith("CL-") for о in операции)
    assert all(о.get("loan_rate") is None for о in операции)


def test_v_slovah_segmentov_net_tochek_v_drobyah():
    import re

    о = sm.analyze(_behavioural(signal=True), funding_cost=15.0)
    тексты = [о["words"]] + [к["words"] for к in о["clusters"]]
    тексты += [д["why"] for д in о["directives"]]
    for т in тексты:
        assert not re.search(r"\d\.\d", т), т


def test_holdout_trebuet_znachimosti_a_ne_tolko_znaka():
    """ПОЙМАНО НА ДАННЫХ БЕЗ СИГНАЛА: знака мало, кластер подтверждался шумом.

    Пока от проверочной половины требовался только совпавший знак, база, где
    поведение НИЧЕГО не говорит о возврате, всё равно давала подтверждённый
    кластер и директиву по нему. У шума знак совпадает в половине случаев, а
    кластеров четыре — ложное подтверждение почти неизбежно.

    Здесь проверяется не порог сам по себе, а его следствие: молчание там,
    где говорить не о чем.
    """
    о = sm.analyze(_behavioural(signal=False), funding_cost=15.0)
    assert о["ok"]
    подтверждённые = [к["name"] for к in о["clusters"] if к["confirmed"]]
    assert подтверждённые == [], подтверждённые
    assert о["directives"] == []


def test_stend_odinakov_v_raznykh_zapuskakh():
    """Стенд обязан быть одним и тем же в КАЖДОМ процессе.

    Первая редакция сеяла генератор через `hash(client)`, а встроенный хеш
    строки в Python свой в каждом запуске. Проверки падали поодиночке и
    проходили в паре, а замер модуля по такому стенду был одной попыткой из
    многих. Отпечаток ниже посчитан на исправленном стенде и прибит гвоздём.
    """
    слепок = hashlib.sha256(
        repr([(з.get("pk"), sorted((з.get("props") or {}).items()))
              for з in _behavioural(signal=True)[:40]]).encode("utf-8")
    ).hexdigest()[:16]
    # Отпечаток ПРИБИТ ЧИСЛОМ, а не сравнением с собой же: два сбора внутри
    # одного процесса совпадут и при `hash()`, потому что в пределах процесса
    # он постоянен. Именно поэтому дефект и прожил незамеченным.
    assert слепок == "2149177d167dd02c", (
        f"стенд изменился ({слепок}). Если правка стенда намеренная — "
        f"пересчитайте отпечаток В ДВУХ РАЗНЫХ запусках и убедитесь, что они "
        f"совпадают между собой, иначе замеры по нему ничего не значат.")
