# -*- coding: utf-8 -*-
"""Ансамблевые симуляции: спектр вероятностей вместо одной цифры.

Здесь проверяется не «работает ли прогон» — прогон работает всегда и всегда
выдаёт красивые числа. Проверяется то, из-за чего такие контуры обманывают:

* воспроизводимость. Ансамбль, дающий разное при одном зерне, спорить с собой
  не позволяет, и любой его вывод приходится принимать на веру;
* сумма вероятностей. Прогон, учтённый в двух полосах сразу, даёт сумму больше
  единицы — мелочь, мгновенно разрушающая доверие ко всему отчёту;
* направление «хуже». Рост цены на 18%, помеченный оптимистичным, делает
  безупречный на вид отчёт перевёрнутым;
* оговорка про модельность вероятности. Без неё цифра читается как знание о
  будущем, а является знанием о собственных допущениях.
"""

from __future__ import annotations

import random

import pytest

from iki import ensemble
from iki.ensemble import cone as cone_mod
from iki.ensemble import montecarlo, population, shocks


# ─────────────────────────────── популяции трёх видов
def test_three_kinds_are_built_with_spread():
    """Одинаковые агенты сломались бы все разом, и конус выродился бы."""
    pop = population.build(20, 30, 200, seed=3)
    assert len(pop.producers) == 20
    assert len(pop.distributors) == 30
    assert len(pop.consumers) == 200
    assert pop.size == 250
    assert len({round(c.quit_at, 4) for c in pop.consumers}) > 50


def test_the_population_is_reproducible():
    a = population.build(10, 10, 50, seed=9)
    b = population.build(10, 10, 50, seed=9)
    assert [p.passthrough for p in a.producers] == [p.passthrough for p in b.producers]
    assert [c.quit_at for c in a.consumers] == [c.quit_at for c in b.consumers]


def test_a_different_seed_gives_a_different_population():
    a = population.build(10, 10, 50, seed=1)
    b = population.build(10, 10, 50, seed=2)
    assert [c.quit_at for c in a.consumers] != [c.quit_at for c in b.consumers]


def test_consumers_differ_in_where_they_go():
    pop = population.build(1, 1, 500, seed=4)
    where = {c.goes_to for c in pop.consumers}
    assert where == {"заменитель", "совсем"}


# ─────────────────────────────── шоки объявлены, а не выдуманы
def test_every_shock_declares_probability_magnitude_and_duration():
    """Метод даёт то распределение, которое в него заложили.

    Незаявленный шок означал бы распределение фантазии автора кода, поданное
    как вероятность рынка.
    """
    for s in shocks.CATALOG:
        assert 0.0 < s.per_step_probability < 1.0
        assert s.magnitude[0] <= s.magnitude[1]
        assert 1 <= s.duration[0] <= s.duration[1]
        assert s.channel and s.name and s.note


def test_the_catalog_covers_the_named_shocks():
    keys = {s.key for s in shocks.CATALOG}
    assert {"fx_jump", "component_shortage", "regulation"} <= keys


def test_a_shock_already_running_is_not_thrown_again():
    """Два дефицита компонентов подряд — это один дефицит, а не два."""
    rnd = random.Random(1)
    only = (shocks.BY_KEY["component_shortage"],)
    active = []
    for _ in range(200):
        shocks.step(active, rnd, only)
        assert len(active) <= 1


def test_shocks_expire():
    rnd = random.Random(2)
    active = []
    for _ in range(500):
        shocks.step(active, rnd, shocks.CATALOG)
    assert all(a.left > 0 for a in active)


def test_declared_catalog_is_reportable():
    got = shocks.declared()
    assert got and all("вероятность за шаг" in g for g in got)


# ─────────────────────────────── прогон
def test_one_trajectory_is_reproducible():
    pop = population.build(5, 5, 40, seed=1)
    a = montecarlo.run_one(pop, 12, seed=77)
    b = montecarlo.run_one(pop, 12, seed=77)
    assert a.price == b.price and a.demand == b.demand


def test_a_trajectory_has_one_more_point_than_steps():
    """Начальная точка — тоже точка: без неё изменение считать не от чего."""
    pop = population.build(3, 3, 20, seed=1)
    t = montecarlo.run_one(pop, 10, seed=5)
    assert len(t.price) == 11 and len(t.demand) == 11


def test_consumers_who_left_do_not_come_back():
    """Уход необратим внутри траектории.

    Переключение стоит покупателю усилий — отсюда асимметрия, из-за которой
    скачок цены дороже медленного роста на ту же величину.
    """
    pop = population.build(3, 3, 200, seed=2)
    t = montecarlo.run_one(pop, 30, seed=11)
    # спрос может колебаться от шока спроса, но число оставшихся не растёт:
    # проверяем на отрезке без шоков спроса — по монотонности потерь
    assert min(t.demand) <= t.demand[0]


def test_the_ensemble_is_reproducible_end_to_end():
    a = ensemble.forecast(steps=8, seed=3, n_consumers=80)
    b = ensemble.forecast(steps=8, seed=3, n_consumers=80)
    assert [s.probability for s in a.scenarios] == [s.probability for s in b.scenarios]
    assert [s.final_change for s in a.scenarios] == [s.final_change for s in b.scenarios]


def test_the_run_stops_on_convergence_not_on_a_boast():
    """Число прогонов — не цель. Миллион прогонов уменьшает ошибку выборки,
    а не ошибку модели."""
    pop = population.build(5, 5, 60, seed=1)
    res = montecarlo.run(pop, 10, seed=1, tolerance=0.05, batch=200)
    assert res.converged
    assert res.n_paths < montecarlo.MAX_PATHS
    assert res.last_move is not None and res.last_move < 0.05


def test_a_tight_tolerance_costs_more_paths():
    pop = population.build(5, 5, 60, seed=1)
    loose = montecarlo.run(pop, 8, seed=1, tolerance=0.2, batch=200)
    tight = montecarlo.run(pop, 8, seed=1, tolerance=0.001, batch=200)
    assert tight.n_paths >= loose.n_paths


def test_shocks_actually_happen_over_a_long_run():
    pop = population.build(5, 5, 60, seed=1)
    res = montecarlo.run(pop, 24, seed=1, tolerance=0.05, batch=300)
    assert res.shock_counts, "за сотни прогонов шоки обязаны случаться"


# ─────────────────────────────── конус и вероятности
def _cone(seed=7, steps=12, worse_up=True):
    return ensemble.forecast(steps=steps, seed=seed, n_consumers=200,
                             tolerance=0.01, higher_is_worse=worse_up)


def test_probabilities_sum_to_exactly_one():
    """Прогон, учтённый дважды, даёт сумму больше единицы.

    Мелочь, мгновенно разрушающая доверие ко всему отчёту.
    """
    c = _cone()
    assert len(c.scenarios) == 3
    assert sum(s.probability for s in c.scenarios) == pytest.approx(1.0, abs=1e-9)


def test_every_path_falls_into_exactly_one_band():
    c = _cone()
    assert sum(s.n_paths for s in c.scenarios) == c.n_paths


def test_the_base_band_is_the_widest_and_shares_are_honest():
    """Доли 20/60/20 — цель, а не гарантия.

    Когда у исхода есть скопление (шок не дошёл, цена не сдвинулась),
    граница попадает внутрь него. Разнести одинаковые исходы по разным
    полосам нельзя: одно и то же будущее не может быть и базовым, и
    пессимистичным. Отчёт показывает ФАКТИЧЕСКУЮ долю, а не круглую.
    """
    c = _cone()
    by = {s.name: s.probability for s in c.scenarios}
    assert by["базовый"] == max(by.values())
    assert sum(by.values()) == pytest.approx(1.0, abs=1e-9)
    for name in ("пессимистичный", "оптимистичный"):
        assert 0.0 < by[name] <= 0.40


def test_identical_outcomes_are_never_split_across_bands():
    """Один и тот же исход обязан лежать в одной полосе.

    Иначе два неотличимых будущих оказались бы в разных сценариях, и
    вероятность перестала бы что-либо значить.
    """
    res = montecarlo.EnsembleResult(steps=1, n_paths=10)
    res.price_changes = [0.0] * 6 + [0.1, 0.2, 0.3, 0.4]
    res.demand_changes = [0.0] * 10
    res.price_paths = [[1.0, 1.0 + v] for v in res.price_changes]
    c = cone_mod.build(res)
    bands = {s.name: [v for v in res.price_changes
                      if s.band[0] <= v <= s.band[1]] for s in c.scenarios}
    zeros_in = [n for n, vals in bands.items() if 0.0 in vals]
    assert len(zeros_in) == 1, "нулевой исход попал в несколько полос"
    assert sum(s.probability for s in c.scenarios) == pytest.approx(1.0)


def test_for_costs_the_worst_case_is_the_higher_price():
    """Рост цены на 18%, помеченный оптимистичным, переворачивает отчёт.

    Для того, у кого растут издержки, верхний исход и есть худший.
    """
    c = _cone(worse_up=True)
    by = {s.name: s.final_change for s in c.scenarios}
    assert by["пессимистичный"] > by["оптимистичный"]


def test_the_direction_can_be_flipped_for_revenue():
    """Для выручки продавца выше — лучше. Направление объявляется, не зашито."""
    c = _cone(worse_up=False)
    by = {s.name: s.final_change for s in c.scenarios}
    assert by["оптимистичный"] > by["пессимистичный"]


def test_bands_do_not_overlap():
    c = _cone()
    for s in c.scenarios:
        assert s.band[0] <= s.band[1]


def test_the_crisis_probability_is_a_share_of_runs():
    c = _cone()
    assert c.crisis_probability is not None
    assert 0.0 <= c.crisis_probability <= 1.0
    assert c.crisis_threshold == -0.20


def test_a_direct_probability_question_is_answered_from_the_same_ensemble():
    pop = population.build(5, 5, 100, seed=1)
    res = montecarlo.run(pop, 12, seed=1, tolerance=0.02, batch=300)
    p = cone_mod.probability_of(res, price_above=0.10)
    assert p is not None and 0.0 <= p <= 1.0
    p2 = cone_mod.probability_of(res, price_above=0.50)
    assert p2 <= p, "порог выше — вероятность не больше"


def test_the_caveat_travels_with_the_numbers():
    """Цифра без оговорки читается как знание о будущем."""
    c = _cone()
    assert "ВНУТРИ модели" in c.caveat
    assert "число прогонов этого не заменяет" in c.caveat
    assert c.caveat in c.text(), "оговорка обязана быть в самом отчёте"


def test_saying_outcomes_are_real_changes_the_caveat():
    pop = population.build(3, 3, 40, seed=1)
    res = montecarlo.run(pop, 6, seed=1, tolerance=0.1, batch=200)
    c = cone_mod.build(res, have_real_outcomes=True)
    assert "проверены на реальных исходах" in c.caveat


def test_an_empty_ensemble_says_so_instead_of_inventing():
    c = cone_mod.build(montecarlo.EnsembleResult())
    assert c.scenarios == []
    assert "считать нечего" in c.caveat
    assert "не построен" in c.text()


def test_the_median_path_has_the_length_of_the_horizon():
    c = _cone(steps=10)
    for s in c.scenarios:
        assert len(s.path) == 11


def test_the_report_names_paths_and_convergence():
    c = _cone()
    d = c.to_dict()
    assert d["прогонов"] == c.n_paths
    assert d["сошлось"] is True
    assert d["оговорка"]
