# -*- coding: utf-8 -*-
"""Поиск скрытых рынков: белые пятна, перенос моделей, экономика ниши.

Главное, что здесь проверяется, — что контур НЕ выдаёт незнание за
возможность. Любая карта имеет пустые места, и каждое можно объявить голубым
океаном; отчёт получится красивый, а ошибка обнаружится через год деньгами.

Поэтому больше половины проверок — на отказ: «не проверено», «ловушка»,
«условия не выполняются», «затраты заданы, а не выведены».
"""

from __future__ import annotations

import pytest

from iki import whitespace as ws
from iki.whitespace import gaps, launch, needs, transfer


# ─────────────────────────────── потребности из следов
def _rows(n_unmet=5, n_friction=4, n_plain=20):
    rows = [{"текст": "нет в наличии, клиент ушёл"} for _ in range(n_unmet)]
    rows += [{"текст": "сделали вручную, пришлось переделать"}
             for _ in range(n_friction)]
    rows += [{"текст": "обычная продажа"} for _ in range(n_plain)]
    return rows


def test_unmet_demand_and_process_friction_are_told_apart():
    """Это разные потребности и разные решения."""
    got = needs.extract(_rows())
    kinds = {n.kind for n in got}
    assert "неудовлетворённый спрос" in kinds
    assert "сбой процесса" in kinds


def test_a_rare_topic_is_not_a_need():
    """Три записи — это три случая, а не спрос."""
    got = needs.extract(_rows(n_unmet=2, n_friction=0), min_mentions=3)
    assert all(n.kind != "неудовлетворённый спрос" for n in got)


def test_needs_carry_their_share_and_samples():
    got = needs.extract(_rows())
    n = got[0]
    assert n.mentions > 0 and 0 < n.share <= 1
    assert n.samples and isinstance(n.samples[0], str)


def test_no_traces_is_an_honest_empty_answer():
    got = needs.extract([{"текст": "обычная продажа"} for _ in range(30)])
    assert got == []


def test_numbers_are_not_scanned_for_words():
    rows = [{"артикул": 4728103, "сумма": 900.0} for _ in range(10)]
    assert needs.extract(rows) == []


# ─────────────────────────────── белые пятна: три разные пустоты
def test_unknown_supply_is_not_called_an_opportunity():
    """Самая частая и самая опасная причина пустоты.

    Считая незнание нулём, самой перспективной нишей всегда окажется та, о
    которой известно меньше всего.
    """
    found = needs.extract(_rows())
    got = gaps.find(found, supply=None)
    assert all(g.reason == gaps.UNKNOWN for g in got)
    assert all(not g.actionable for g in got)
    assert all(g.supply_count is None for g in got)


def test_zero_supply_is_an_opportunity_but_unknown_is_not():
    """Ноль предложений и отсутствие сведений в арифметике равны, в жизни нет."""
    found = needs.extract(_rows())
    topic = found[0].topic
    known = gaps.find(found, supply={topic: 0})
    other = [g for g in known if g.need == topic][0]
    assert other.reason == gaps.OPPORTUNITY and other.actionable
    rest = [g for g in known if g.need != topic]
    assert all(g.reason == gaps.UNKNOWN for g in rest)


def test_existing_supply_is_marked_served():
    found = needs.extract(_rows())
    topic = found[0].topic
    got = [g for g in gaps.find(found, supply={topic: 7}) if g.need == topic][0]
    assert got.reason == gaps.SERVED and not got.actionable


def test_an_empty_niche_with_a_known_blocker_is_a_trap():
    """Ниша пуста, потому что там уже похоронены деньги."""
    found = needs.extract(_rows())
    topic = found[0].topic
    got = [g for g in gaps.find(found, supply={topic: 0},
                                blockers={topic: "запрет"})
           if g.need == topic][0]
    assert got.reason == gaps.TRAP
    assert not got.actionable
    assert got.blocker


def test_the_summary_says_what_is_unverified_first():
    found = needs.extract(_rows())
    s = gaps.summary(gaps.find(found, supply=None))
    assert s["не проверено"] == s["всего пятен"]
    assert s["стоит считать"] == []
    assert "пробел в данных" in s["оговорка"]


# ─────────────────────────────── перенос из смежных отраслей
class _Cand:
    def __init__(self, sg, fn, name, roots=(), metric=""):
        self.supergroup_key = sg
        self.function_key = fn
        self.domain_name = name
        self.root_texts = list(roots)
        self.metric = metric


def _catalog():
    return [
        _Cand("telecom", "retention", "Программа лояльности по трафику",
              ("частые контакты с абонентом", "тарифная гибкость"), "отток, %"),
        _Cand("telecom", "retention", "Удержание при переносе номера",
              ("регуляторная возможность переноса",), "доля ушедших, %"),
        _Cand("education", "retention", "Доходимость курса до конца",
              ("сопровождение",), "доля завершивших, %"),
        _Cand("education", "hr", "Удержание преподавателей", (), ""),
    ]


def test_a_neighbours_model_absent_here_becomes_a_candidate():
    """Домен есть у соседа в той же функции и отсутствует у нас."""
    got = transfer.find("education", catalog=_catalog())
    names = {c.domain for c in got}
    assert "Программа лояльности по трафику" in names
    assert "Доходимость курса до конца" not in names


def test_a_function_we_do_not_have_is_not_mined():
    """Сравниваются только те функции, что есть у нас: иначе переносится всё."""
    cat = _catalog() + [_Cand("telecom", "supply", "Оптимизация закупок SIM")]
    got = transfer.find("education", catalog=cat)
    assert all(c.function != "supply" for c in got)


def test_candidates_carry_the_conditions_they_stand_on():
    got = transfer.find("education", catalog=_catalog())
    top = got[0]
    assert top.conditions, "переносится идея вместе с условиями, а не название"


def test_conditions_unmet_cancel_the_transfer():
    """Знать, что модель не сработает, дешевле, чем узнать это деньгами."""
    c = transfer.find("education", catalog=_catalog())[0]
    got = transfer.check(c, {cond: False for cond in c.conditions})
    assert got.verdict == "условия не выполняются"
    assert not got.transferable and got.unmet


def test_silence_is_not_consent():
    """Условие, о котором ничего не сказано, считается непроверенным."""
    c = transfer.find("education", catalog=_catalog())[0]
    got = transfer.check(c, {c.conditions[0]: True})
    assert got.verdict == "условия не проверены"
    assert not got.transferable


def test_all_conditions_met_makes_a_candidate():
    c = transfer.find("education", catalog=_catalog())[0]
    got = transfer.check(c, {cond: True for cond in c.conditions})
    assert got.verdict == "кандидат" and got.transferable


def test_a_candidate_without_conditions_is_just_a_name():
    c = transfer.Candidate(domain="нечто", from_group="a", to_group="b",
                           function="f")
    got = transfer.check(c, {})
    assert not got.transferable
    assert "кроме названия" in got.note


def test_geographic_transfer_admits_it_has_no_data():
    """Отраслевой перенос не выдаётся за географический."""
    got, why = transfer.geographic("UZ")
    assert got == []
    assert "географической разметки нет" in why


def test_geographic_transfer_works_when_geo_data_is_given():
    got, why = transfer.geographic("UZ", by_geo={"UZ": {"a"}, "KZ": {"a", "b"}})
    assert got == ["b"] and "найдено 1" in why


# ─────────────────────────────── экономика ниши
def test_profit_is_a_band_not_a_number():
    """«Чистая прибыль 4,2 млн» — один бросок, выглядящий как расчёт."""
    e = launch.simulate("ниша", market_size=100_000, seed=2)
    d = e.to_dict()
    assert d["прибыль, пессимистично (10%)"] < d["прибыль, середина (50%)"]
    assert d["прибыль, середина (50%)"] < d["прибыль, оптимистично (90%)"]


def test_loss_probability_is_computed_and_shown():
    """Единственное число, ради которого владелец читает такой отчёт."""
    e = launch.simulate("ниша", market_size=100_000, seed=2)
    assert 0.0 <= e.loss_probability <= 1.0
    assert "вероятность убытка" in e.to_dict()


def test_the_simulation_is_reproducible():
    a = launch.simulate("ниша", 50_000, seed=5)
    b = launch.simulate("ниша", 50_000, seed=5)
    assert a.profits == b.profits


def test_assumptions_are_shown_not_hidden():
    """Отчёт различает посчитанное по данным и оставшееся допущением.

    Без этого различения владелец, увидев одну цифру прибыли, не отличит
    расчёт от догадки — а в этой задаче это и есть главный вопрос.
    """
    e = launch.simulate("ниша", 50_000, seed=1)
    d = e.to_dict()
    assert d["допущения"], "диапазоны обязаны быть видны"
    assert "из данных" in d["оговорка"]
    assert "допущение" in d["оговорка"]


def test_narrow_assumptions_narrow_the_band():
    wide = launch.simulate("ниша", 50_000, seed=3)
    tight = launch.simulate("ниша", 50_000, seed=3, assumptions={
        "price": (100.0, 102.0), "production": (60.0, 61.0),
        "logistics": (10.0, 11.0), "marketing": (20.0, 21.0),
        "market_share": (0.05, 0.051), "fixed": (100_000.0, 101_000.0)})
    w = wide._q(0.90) - wide._q(0.10)
    t = tight._q(0.90) - tight._q(0.10)
    assert t < w, "уже допущения — уже полоса"


def test_a_hopeless_niche_shows_a_high_loss_probability():
    e = launch.simulate("крошечная", market_size=200, seed=1)
    assert e.loss_probability > 0.9


def test_ranking_puts_risk_before_profit():
    """Ниша с большой средней прибылью и сорока процентами убытка хуже
    скромной и надёжной; список по прибыли это скрывает."""
    got = launch.rank({"крошечная": 200.0, "большая": 500_000.0}, seed=1)
    assert got[0].loss_probability <= got[-1].loss_probability


# ─────────────────────────────── сквозной проход
def test_the_scan_reports_ignorance_before_findings():
    out = ws.scan(_rows(), target_group="education", catalog=_catalog())
    assert out["потребностей найдено"] > 0
    assert out["белые пятна"]["не проверено"] > 0
    assert out["белые пятна"]["стоит считать"] == []
    assert out["кандидаты на перенос"]
    assert "молчание не согласие" in out["перенос: примечание"]


def test_the_scan_works_without_a_target_group():
    out = ws.scan(_rows())
    assert "кандидаты на перенос" not in out
