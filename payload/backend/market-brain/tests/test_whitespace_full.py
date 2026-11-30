# -*- coding: utf-8 -*-
"""Три части шага №4, которые сначала были подменены решениями за владельца.

Владелец просил авто-оценку затрат, географический перенос и текстовый разбор
локальной моделью. Вместо этого сперва было сделано: диапазоны задаются
вручную, гео честно отказывается, текст разбирается закрытым словарём.

Здесь всё три сделаны как просили — и проверено, что при этом не потерялась
разница между посчитанным и предположенным. Именно она, а не отказ от работы,
защищает от уверенной бессмыслицы.
"""

from __future__ import annotations

import pytest

from iki import whitespace as ws
from iki.whitespace import autocost, geo, launch, textual


# ─────────────────────────────── авто-оценка затрат
def _rows(n=60, with_costs=True):
    out = []
    for i in range(n):
        r = {"обращение": "нет в наличии" if i % 4 == 0 else "обычная продажа"}
        if with_costs:
            r.update({"цена": 100.0 + i % 20, "себестоимость": 55.0 + i % 10,
                      "доставка": 12.0 + i % 5, "аренда": 900.0})
        out.append(r)
    return out


def test_costs_are_derived_from_the_clients_own_columns():
    """Затраты берутся из данных, а не спрашиваются."""
    a, origin = autocost.estimate_assumptions(_rows())
    assert origin["price"].startswith("из данных")
    assert origin["production"].startswith("из данных")
    assert origin["logistics"].startswith("из данных")
    assert a["price"][0] >= 100.0 and a["price"][1] <= 120.0


def test_what_could_not_be_derived_is_marked_as_an_assumption():
    """Разница между расчётом и догадкой обязана быть видна построчно."""
    _a, origin = autocost.estimate_assumptions(_rows())
    assert origin["marketing"] == "допущение"
    assert origin["market_share"] == "допущение"


def test_fixed_costs_are_summed_not_ranged():
    """Месячная аренда, взятая диапазоном, стала бы расходом на весь запуск."""
    a, origin = autocost.estimate_assumptions(_rows(n=10))
    assert "сумма по всем записям" in origin["fixed"]
    assert a["fixed"][0] >= 900.0 * 10 * 0.8 - 1


def test_an_outlier_does_not_stretch_the_range():
    """Минимум и максимум после одного выброса перестают ограничивать."""
    rows = _rows(n=40)
    rows.append({"цена": 999999.0})
    a, _ = autocost.estimate_assumptions(rows)
    assert a["price"][1] < 1000.0


def test_too_few_values_stay_an_assumption():
    rows = [{"цена": 100.0}, {"цена": 110.0}]
    _a, origin = autocost.estimate_assumptions(rows)
    assert origin["price"] == "допущение"


def test_market_size_is_estimated_and_its_weak_spot_is_shown():
    """Ошибка в доле входит в объём линейно — и доля не прячется."""
    size, note = autocost.estimate_market_size(_rows(n=50), share_of_market=0.05)
    assert size == pytest.approx(1000.0)
    assert "линейно" in note and "5%" in note


def test_halving_the_share_doubles_the_market():
    a, _ = autocost.estimate_market_size(_rows(n=50), share_of_market=0.10)
    b, _ = autocost.estimate_market_size(_rows(n=50), share_of_market=0.05)
    assert b == pytest.approx(a * 2)


def test_auto_simulation_needs_no_manual_numbers():
    e = autocost.simulate_auto("ниша", _rows(), seed=3)
    d = e.to_dict()
    assert d["посчитано по данным"] >= 4
    assert d["откуда объём рынка"]
    assert 0.0 <= d["вероятность убытка"] <= 1.0


def test_the_report_says_which_lines_are_calculated():
    e = autocost.simulate_auto("ниша", _rows(), seed=3)
    d = e.to_dict()
    assert "из данных" in d["оговорка"] or "«из данных»" in d["оговорка"]
    assert set(d["происхождение статей"]) == set(d["допущения"])


def test_without_data_everything_stays_an_assumption():
    a, origin = autocost.estimate_assumptions([])
    assert all(v == "допущение" for v in origin.values())
    assert a == launch.DEFAULT_ASSUMPTIONS


# ─────────────────────────────── географический перенос
class _Ev:
    def __init__(self, category, geos):
        self.category = category
        self.geos = list(geos)


class _Archive:
    def __init__(self, events):
        self._e = events

    def all(self):
        return self._e


def _archive():
    return _Archive([
        _Ev("logistics", ["кз"]), _Ev("logistics", ["кз"]),
        _Ev("logistics", ["кз"]), _Ev("commodity", ["кз"]),
        _Ev("commodity", ["кз"]), _Ev("fintech", ["кз"]),
        _Ev("commodity", ["уз"]), _Ev("commodity", ["уз"]),
        _Ev("commodity", ["уз"]), _Ev("commodity", ["уз"]),
        _Ev("commodity", ["уз"]), _Ev("commodity", ["уз"]),
        # зона с двумя событиями: её молчание неотличимо от отсутствия темы
        _Ev("commodity", ["кг"]), _Ev("commodity", ["кг"]),
    ])


def test_a_geo_map_is_built_from_the_archive():
    """Гео-разметка в платформе есть — в архиве, у каждого события."""
    by_geo, coverage = geo.map_from_archive(_archive())
    assert by_geo["кз"] == {"logistics", "commodity", "fintech"}
    assert coverage["уз"] == 6


def test_topics_present_elsewhere_and_absent_here_are_found():
    got = geo.find("уз", archive=_archive())
    topics = {c.topic for c in got}
    assert "logistics" in topics and "fintech" in topics
    assert "commodity" not in topics


def test_a_thinly_covered_zone_makes_the_verdict_unreliable():
    """Молчание архива и молчание рынка выглядят одинаково.

    У зоны «кг» в архиве два события: вывод об отсутствии темы там опирается
    не на рынок, а на наше незнание.
    """
    got = geo.find("кг", archive=_archive())
    assert got and all(not c.reliable for c in got)
    assert "неотличимо" in got[0].note


def test_each_geo_finding_carries_its_evidence():
    got = geo.find("уз", archive=_archive())
    assert all(c.evidence > 0 for c in got)
    assert all(c.target_coverage == 6 for c in got)


def test_the_geo_report_warns_before_it_lists():
    rep = geo.report("уз", archive=_archive())
    assert rep["кандидатов всего"] >= 2
    assert "второе вероятнее" in rep["оговорка"]


def test_an_empty_archive_yields_nothing_rather_than_guesses():
    assert geo.find("уз", archive=_Archive([])) == []


def test_geo_transfer_runs_on_the_real_archive():
    """На настоящем архиве платформы это тоже должно работать."""
    rep = geo.report("сша")
    assert rep["целевая зона"] == "сша"
    assert isinstance(rep["кандидатов всего"], int)


# ─────────────────────────────── текстовый разбор моделью
class _Answer:
    ok = True
    data = {"темы": [
        {"тема": "рассрочка", "корни": ["рассроч", "части"]},
        {"тема": "выдумка", "корни": []},
        {"тема": "", "корни": ["чтото"]},
    ]}


class _Session:
    available = True

    def ask_json(self, *a, **k):
        return _Answer()


def _mixed():
    rows = [{"текст": "спрашивали рассрочку"} for _ in range(7)]
    rows += [{"текст": "нет в наличии, ушёл"} for _ in range(6)]
    rows += [{"текст": "обычная продажа"} for _ in range(30)]
    return rows


def test_the_model_names_topics_the_dictionary_cannot_know(monkeypatch):
    """«Рассрочка» в закрытый словарь не внесена и внесена быть не могла."""
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    topics, note = textual.ask_model(_mixed(), session=_Session())
    assert [t.name for t in topics] == ["рассрочка"]
    assert "отброшено негодных 2" in note


def test_a_topic_without_usable_roots_is_dropped():
    """Тема, не умеющая себя искать, — название без содержания."""
    t = textual.Topic(name="х", roots=[])
    assert not t.matches("что угодно")


def test_short_roots_are_refused():
    """Короткий корень находится внутри чужих слов и набирает упоминаний
    из ничего."""
    assert textual._clean_root("дос") == ""
    assert textual._clean_root("рассроч") == "рассроч"


def test_the_engine_counts_over_the_whole_dump_not_the_sample():
    """Модель влияет на то, ЧТО искать, и не влияет на то, СКОЛЬКО нашлось."""
    topics = [textual.Topic(name="рассрочка", roots=["рассроч"])]
    got = textual.count(_mixed(), topics)
    assert len(got) == 1 and got[0].mentions == 7


def test_a_topic_below_the_threshold_is_dropped():
    rows = [{"текст": "спрашивали рассрочку"} for _ in range(2)]
    topics = [textual.Topic(name="рассрочка", roots=["рассроч"])]
    assert textual.count(rows, topics, min_mentions=3) == []


def test_the_report_shows_whether_the_model_added_anything(monkeypatch):
    """Если темы модели не дают ничего сверх словаря — она здесь не нужна."""
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    got, rep = textual.extract(_mixed(), session=_Session())
    assert rep["словарём найдено"] >= 1
    assert rep["модель добавила сверх словаря"] == 1
    assert "движок" in rep["кто считал"]
    assert any(n.topic == "рассрочка" for n in got)


def test_without_the_flag_the_dictionary_works_alone(monkeypatch):
    monkeypatch.delenv("IKI_HYPOTHESES", raising=False)

    class _Boom:
        available = True

        def ask_json(self, *a, **k):
            raise AssertionError("модель не должна спрашиваться")

    got, rep = textual.extract(_mixed(), session=_Boom())
    assert rep["модель предложила тем"] == 0
    assert "выключена флагом" in rep["как прошло"]
    assert got, "словарь обязан работать сам по себе"


# ─────────────────────────────── сквозной проход
def test_the_scan_now_does_all_three(monkeypatch):
    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    out = ws.scan(_rows(), target_geo="уз", session=_Session(),
                  archive=_archive())
    assert "текстовый разбор" in out
    assert "географический перенос" in out
    assert "экономика ниши" in out
    assert out["экономика ниши"]["посчитано по данным"] >= 4
