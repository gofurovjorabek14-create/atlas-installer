# -*- coding: utf-8 -*-
"""Ранние сигналы: поймать изменение до официальной статистики.

Две вещи здесь проверяются жёстче остального, потому что ошибка в них не даёт
ни исключения, ни подозрительного числа — она даёт УЛУЧШЕНИЕ метрик.

**Забегание вперёд.** Если свести ряды по периоду отчёта, а не по моменту
публикации, модель получит значение, которого в тот день не существовало.
Обучение станет блестящим, а в бою прогноз развалится: в бою будущего нет.

**Опережение, найденное перебором.** Перебирая двенадцать сдвигов, лучший
найдёшь и между независимыми рядами. Поэтому проверяется не только то, что
настоящее опережение находится, но и то, что выдуманное — нет.
"""

from __future__ import annotations

import math
import random

import pytest

from iki import signals
from iki.signals import lead, sources, timeline

DAY = 86400.0


def _obs(metric, occurred, known, value, src="тест:ряд"):
    return timeline.Observation(metric=metric, occurred_at=occurred,
                                known_at=known, value=value, source_ref=src)


# ─────────────────────────────── две метки времени
def test_an_observation_without_a_source_is_refused():
    """Непроверяемая запись хуже отсутствующей: на ней будут учиться."""
    with pytest.raises(ValueError):
        timeline.Observation(metric="x", occurred_at=0.0, known_at=0.0,
                             value=1.0, source_ref="")


def test_knowing_something_before_it_happened_is_refused():
    """Такая запись даёт опережение, которого в жизни не будет."""
    with pytest.raises(ValueError) as e:
        _obs("x", occurred=100 * DAY, known=50 * DAY, value=1.0)
    assert "известно до того" in str(e.value)


def test_the_publication_lag_is_visible_per_observation():
    o = _obs("x", occurred=0.0, known=30 * DAY, value=1.0)
    assert o.lag_days == pytest.approx(30.0)


# ─────────────────────────────── шкала «как было известно»
def test_the_timeline_never_shows_what_was_not_yet_published():
    """Главная проверка контура.

    Значение за январь, опубликованное в марте, в феврале ещё не существует.
    Шкала, которая его покажет, обучит модель на будущем.
    """
    s = timeline.Series(metric="индекс")
    s.add(_obs("индекс", occurred=0 * DAY, known=60 * DAY, value=10.0))
    s.add(_obs("индекс", occurred=31 * DAY, known=90 * DAY, value=20.0))

    assert timeline.as_known_at(s, 30 * DAY) == []
    got = timeline.as_known_at(s, 70 * DAY)
    assert [o.value for o in got] == [10.0]
    got = timeline.as_known_at(s, 100 * DAY)
    assert [o.value for o in got] == [10.0, 20.0]


def test_a_revised_value_does_not_leak_backwards():
    """Пересмотр не переписывает прошлое.

    Официальная статистика правится задним числом. Наивная шкала возьмёт
    последнюю цифру — ту, которой в прошлом не было.
    """
    s = timeline.Series(metric="ввп")
    s.add(_obs("ввп", occurred=0.0, known=30 * DAY, value=3.0))
    s.add(_obs("ввп", occurred=0.0, known=200 * DAY, value=5.0))

    assert timeline.latest_known(s, 100 * DAY).value == 3.0
    assert timeline.latest_known(s, 300 * DAY).value == 5.0


def test_revisions_are_reported_not_hidden():
    """Источник, правящий числа на десятки процентов, ранним быть не может."""
    s = timeline.Series(metric="ввп")
    s.add(_obs("ввп", occurred=0.0, known=30 * DAY, value=4.0))
    s.add(_obs("ввп", occurred=0.0, known=200 * DAY, value=5.0))
    r = timeline.revisions(s)
    assert len(r) == 1
    assert r[0]["сдвиг"] == 1.0
    assert r[0]["сдвиг, %"] == 25.0


def test_the_grid_cannot_reach_past_the_moment():
    """Смотреть в узлы позже «сейчас» нельзя даже задним числом."""
    s = timeline.Series(metric="x")
    s.add(_obs("x", occurred=0.0, known=0.0, value=1.0))
    with pytest.raises(timeline.LookAhead):
        timeline.align([s], moment=10 * DAY, grid=[0.0, 50 * DAY])


def test_a_gap_stays_a_gap():
    """Пропуск виден, а не заполнен догадкой."""
    s = timeline.Series(metric="x")
    s.add(_obs("x", occurred=40 * DAY, known=40 * DAY, value=7.0))
    got = timeline.align([s], moment=100 * DAY, grid=[10 * DAY, 50 * DAY])
    assert got["x"] == [None, 7.0]


def test_the_typical_lag_of_a_series_is_measured_not_declared():
    s = timeline.Series(metric="x")
    for i in range(5):
        s.add(_obs("x", occurred=i * 30 * DAY, known=i * 30 * DAY + 10 * DAY,
                   value=float(i)))
    assert s.typical_lag_days == pytest.approx(10.0)


# ─────────────────────────────── измеренное опережение
def _wave(n, seed=7, noise=0.15):
    random.seed(seed)
    return [math.sin(i / 5.0) + random.gauss(0, noise) for i in range(n)]


def test_a_real_lead_is_found_with_the_right_size():
    base = _wave(60)
    ref = base[:48]
    ahead = [base[i + 3] for i in range(48)]
    r = lead.measure(ahead, ref, candidate_name="фрахт",
                     reference_name="производство")
    assert r.verdict == "измерено"
    assert r.lead_steps == 3
    assert r.leads is True


def test_a_lagging_signal_is_named_lagging():
    """Связь сильная, а пользы для раннего предупреждения нет — так и пишем."""
    base = _wave(60)
    ref = base[:48]
    behind = [base[i - 2] if i >= 2 else None for i in range(48)]
    r = lead.measure(behind, ref)
    assert r.lead_steps == -2
    assert r.leads is False
    assert "ЗАПАЗДЫВАЕТ" in r.note


def test_independent_noise_does_not_become_a_leading_signal():
    """Перебором сдвигов лучший найдётся всегда — он не должен пройти."""
    random.seed(1)
    ref = _wave(60)[:48]
    noise = [random.gauss(0, 1) for _ in range(48)]
    r = lead.measure(noise, ref)
    assert r.verdict != "измерено"
    assert r.leads is False


def test_too_few_observations_produce_no_number_at_all():
    """На восьми точках корреляция 0,9 получается из шума.

    Показанное число запоминается, а оговорка про объём выборки — нет,
    поэтому число не показывается вовсе.
    """
    base = _wave(20)
    r = lead.measure(base[3:12], base[:9])
    assert r.verdict == "проверить не на чем"
    assert r.correlation is None and r.lead_steps is None


def test_a_shift_that_barely_beats_the_background_is_not_a_finding():
    """Связь держится на далёких сдвигах — значит ряды просто похожи.

    Сравнение идёт с ФОНОМ, а не с соседом: у настоящего опережения сосед
    почти так же хорош, и сравнение с ним отвергало бы верные находки.
    """
    ref = [float(i) for i in range(48)]
    cand = [float(i) + 0.01 for i in range(48)]
    r = lead.measure(cand, ref)
    assert not r.leads, "одинаковые ряды опережением не являются"


def test_levels_that_merely_grow_together_are_not_a_lead():
    """Два растущих ряда коррелируют почти всегда — оба растут.

    Опережение ищется по ИЗМЕНЕНИЯМ, иначе любой тренд выдаёт себя за связь.
    """
    ref = [float(i) for i in range(48)]
    cand = [float(i) * 3.0 + 5.0 for i in range(48)]
    r = lead.measure(cand, ref)
    assert not r.leads


def test_ranking_keeps_the_negative_results():
    """Без неподтверждённых список выглядел бы убедительнее, чем он есть."""
    base = _wave(60)
    ref = base[:48]
    random.seed(3)
    got = lead.rank({"опережающий": [base[i + 2] for i in range(48)],
                     "шум": [random.gauss(0, 1) for _ in range(48)]}, ref)
    assert len(got) == 2
    assert got[0].candidate == "опережающий" and got[0].leads
    assert any(not r.leads for r in got)


def test_series_of_different_length_are_refused_not_guessed():
    r = lead.measure([1.0, 2.0], [1.0, 2.0, 3.0])
    assert r.verdict == "проверить не на чем"
    assert "разной длины" in r.note


# ─────────────────────────────── реестр источников
def test_every_source_declares_an_honest_state():
    ok = {sources.OPEN, sources.NEEDS_KEY, sources.PAID,
          sources.FORBIDDEN, sources.NEEDS_DEP}
    for s in sources.SOURCES:
        assert s.status in ok, f"{s.key}: непонятное состояние {s.status}"
        assert s.lag_days >= 0 and s.frequency
        if s.status != sources.OPEN:
            assert s.note, f"{s.key}: не сказано, почему недоступен"
        else:
            assert s.license, f"{s.key}: открыт, но лицензия не названа"


def test_a_forbidden_source_is_declared_not_worked_around():
    """Поисковый интерес — сильнейший прокси, и обходить его условия нельзя."""
    s = sources.BY_KEY["search_interest"]
    assert s.status == sources.FORBIDDEN
    assert "услови" in s.note.lower()


def test_a_slow_source_is_not_offered_as_a_leading_one():
    """Ряд с запаздыванием в полтора года ранним сигналом быть не может."""
    keys = {s.key for s in sources.leading_candidates()}
    assert "worldbank_macro" not in keys
    assert "unctad_maritime" not in keys


def test_the_registry_says_plainly_what_is_missing():
    rep = sources.report()
    assert rep["работают сейчас"], "должен быть хоть один рабочий источник"
    assert rep["заблокированы"], "пробелы обязаны быть видны, а не скрыты"
    for item in rep["заблокированы"]:
        assert item["почему"]


def test_the_package_exports_the_whole_contour():
    for name in ("Observation", "Series", "align", "measure", "rank"):
        assert hasattr(signals, name)


def test_a_lucky_shift_among_many_is_rejected_as_chance():
    """Поправка на перебор. Проверив тринадцать сдвигов, «редкое» получаешь
    в тринадцать раз чаще; без поправки чистый шум давал связь −0.35 на
    шестом сдвиге и проходил как измеренное опережение."""
    random.seed(1)
    ref = _wave(60)[:48]
    noise = [random.gauss(0, 1) for _ in range(48)]
    r = lead.measure(noise, ref)
    assert r.verdict == "не подтвердилось"
    assert r.p_value is not None and r.p_value > lead.ALPHA / len(r.by_shift)
    assert "случайностью" in r.note


def test_a_strong_lead_survives_the_correction():
    """Поправка не должна глушить настоящее: она отсекает удачу, не находку."""
    base = _wave(60)
    r = lead.measure([base[i + 3] for i in range(48)], base[:48])
    assert r.verdict == "измерено" and r.lead_steps == 3
    assert r.p_value is not None and r.p_value < 0.001
