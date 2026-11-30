# -*- coding: utf-8 -*-
"""Загрузчики ранних сигналов и сквозной контур раннего предупреждения.

Ни один тест не ходит в сеть: транспорт подставной. Это проверка не удобства,
а свойства продукта — платформа обязана работать на машине без интернета и
говорить об этом прямо, а не висеть и не притворяться, что источники пусты.

Отдельно проверяется то, на чём такие контуры обычно и ломаются: разбор по
позиции в массиве вместо разбора по именам. Позиции меняются при смене состава
выборки, и разбор по ним начинает выдавать сдвинутые на период значения — без
единой ошибки в журнале.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from iki.signals import connectors, contour, internal, sources, timeline

DAY = 86400.0


def _ts(y, m, d):
    return dt.datetime(y, m, d).timestamp()


# ─────────────────────────────── период → его КОНЕЦ
def test_a_period_maps_to_its_end_not_its_start():
    """Значение за август относится ко всему августу.

    Взять начало периода — значит подарить ряду месяц несуществующего
    опережения, и опережение это не проявится ни в одной проверке.
    """
    end_aug = connectors._period_ts("2026-08")
    assert dt.datetime.utcfromtimestamp(end_aug).month == 8
    assert connectors._period_ts("2026-08") > _ts(2026, 8, 31) - DAY
    assert connectors._period_ts("2026-Q1") > _ts(2026, 3, 30)
    assert connectors._period_ts("2026") > _ts(2026, 12, 30)


# ─────────────────────────────── внимание и обсуждение
def test_wikipedia_interest_is_parsed_with_an_honest_lag():
    payload = json.dumps({"items": [
        {"timestamp": "2026080100", "views": 120},
        {"timestamp": "2026080200", "views": 340},
    ]})
    s = connectors.wikipedia_interest("Медь", "20260801", "20260802",
                                      fetch_fn=lambda url: payload)
    assert [p.value for p in s.points] == [120.0, 340.0]
    assert all(p.known_at > p.occurred_at for p in s.points)
    assert all(p.source_ref.startswith("wikimedia:") for p in s.points)


def test_community_activity_counts_posts_per_day():
    base = _ts(2026, 8, 1)
    payload = json.dumps({"hits": [
        {"created_at_i": base + 3600},
        {"created_at_i": base + 7200},
        {"created_at_i": base + DAY + 60},
    ]})
    s = connectors.community_activity("logistics", base, base + 3 * DAY,
                                      fetch_fn=lambda url: payload)
    assert [p.value for p in s.points] == [2.0, 1.0]


def test_a_source_that_fails_returns_an_empty_series_not_a_crash():
    def boom(url):
        raise OSError("сети нет")

    s = connectors.wikipedia_interest("Медь", "20260801", "20260802",
                                      fetch_fn=boom)
    assert s.points == []


def test_without_a_transport_nothing_goes_to_the_network():
    """Загрузчик без транспорта возвращает пустой ряд, а не лезет наружу."""
    for s in (connectors.wikipedia_interest("Медь", "20260801", "20260802"),
              connectors.ecb_series("курс_usd"),
              connectors.eurostat_series("производство"),
              connectors.weather_driver(41.3, 69.2, "2026-08-01", "2026-08-02")):
        assert s.points == []


# ─────────────────────────────── Eurostat и ЕЦБ
def test_eurostat_is_parsed_by_names_not_positions():
    """Разбор по позиции ломается молча при смене состава выборки."""
    payload = json.dumps({
        "value": {"0": 101.5, "1": 99.2},
        "dimension": {"time": {"category": {"index": {"2026-06": 0,
                                                      "2026-07": 1}}}},
    })
    s = connectors.eurostat_series("производство", fetch_fn=lambda u: payload)
    assert [p.value for p in s.points] == [101.5, 99.2]
    months = [dt.datetime.utcfromtimestamp(p.occurred_at).month
              for p in s.points]
    assert months == [6, 7]
    assert all(p.lag_days >= 45 for p in s.points)


def test_eurostat_survives_a_reordered_response():
    """Те же данные, другой порядок ключей — значения обязаны совпасть."""
    payload = json.dumps({
        "value": {"1": 99.2, "0": 101.5},
        "dimension": {"time": {"category": {"index": {"2026-07": 1,
                                                      "2026-06": 0}}}},
    })
    s = connectors.eurostat_series("производство", fetch_fn=lambda u: payload)
    got = {dt.datetime.utcfromtimestamp(p.occurred_at).month: p.value
           for p in s.points}
    assert got == {6: 101.5, 7: 99.2}


def test_ecb_is_parsed_by_column_names():
    csv = ("KEY,FREQ,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
           "EXR.D,D,2026-08-03,1.0912,A\n"
           "EXR.D,D,2026-08-04,1.0888,A\n")
    s = connectors.ecb_series("курс_usd", fetch_fn=lambda u: csv)
    assert [round(p.value, 4) for p in s.points] == [1.0912, 1.0888]


def test_an_unknown_dataset_is_refused_loudly():
    with pytest.raises(KeyError):
        connectors.eurostat_series("несуществующий набор")
    with pytest.raises(KeyError):
        connectors.ecb_series("несуществующий ряд")


def test_weather_is_parsed():
    payload = json.dumps({"daily": {"time": ["2026-08-01", "2026-08-02"],
                                    "temperature_2m_mean": [31.2, None]}})
    s = connectors.weather_driver(41.3, 69.2, "2026-08-01", "2026-08-02",
                                  name="Ташкент", fetch_fn=lambda u: payload)
    assert [p.value for p in s.points] == [31.2]


# ─────────────────────────────── свои данные: запаздывание ноль
def _orders(n_days=5, per_day=3, with_spares=True):
    rows = []
    base = _ts(2026, 8, 1)
    for d in range(n_days):
        for k in range(per_day):
            rows.append({"fetched_at": base + d * DAY + k * 60,
                         "amount": 100.0 + k,
                         "note": "замена подшипника" if (with_spares and k == 0)
                                 else "обычная поставка"})
    return rows


def test_own_data_has_no_publication_lag_at_all():
    """Самый ранний сигнал из возможных: заказ известен в момент появления."""
    s = internal.order_flow(_orders())
    assert s.points
    assert all(p.known_at == p.occurred_at for p in s.points)
    assert s.typical_lag_days == 0.0


def test_order_flow_and_size_are_separate_series():
    """Выручка держится на одном крупном контракте, пока мелкий поток сохнет.

    Два ряда это показывают, один — нет.
    """
    flow = internal.order_flow(_orders())
    size = internal.order_size(_orders())
    assert [p.value for p in flow.points] == [3.0] * 5
    assert all(p.value > 0 for p in size.points)
    assert flow.metric != size.metric


def test_spare_part_requests_are_counted_by_a_closed_vocabulary():
    s = internal.spare_part_requests(_orders())
    assert [p.value for p in s.points] == [1.0] * 5


def test_no_spare_requests_gives_an_empty_series_not_zeros():
    """Пустой ряд означает «признак не встретился» — это ответ, а не пробел."""
    s = internal.spare_part_requests(_orders(with_spares=False))
    assert s.points == []


def test_the_vocabulary_does_not_fire_on_numbers():
    """«Деталь» не должна находиться в артикуле."""
    rows = [{"fetched_at": _ts(2026, 8, 1), "article": 4728103,
             "note": "обычная поставка"}]
    assert internal.spare_part_requests(rows).points == []


# ─────────────────────────────── сквозной контур
def _series_from(metric, values, start, step_days, lag_days, unit="ед"):
    s = timeline.Series(metric=metric, unit=unit)
    for i, v in enumerate(values):
        occurred = start + i * step_days * DAY
        s.add(timeline.Observation(
            metric=metric, occurred_at=occurred,
            known_at=occurred + lag_days * DAY, value=float(v), unit=unit,
            source_ref=f"тест:{metric}"))
    return s


def test_the_contour_finds_a_planted_lead_end_to_end():
    """Подложенное опережение обязано находиться сквозным проходом."""
    import math

    start = _ts(2022, 1, 1)
    n = 40
    wave = [math.sin(i / 4.0) * 10 + 100 for i in range(n + 6)]
    ref = _series_from("официальный", wave[:n], start, 30, 40)
    early = _series_from("ранний", [wave[i + 2] for i in range(n)],
                         start, 30, 1)
    got = contour.analyse([ref, early], "официальный")
    assert got.grid_nodes > 4
    assert got.leaders, got.text()
    assert got.leaders[0].candidate == "ранний"
    assert got.leaders[0].lead_steps > 0


def test_the_report_names_what_is_missing_before_what_was_found():
    """Контур на двух рядах из одиннадцати и на десяти — разные вещи."""
    series, missing = contour.collect(fetch_fn=None, store=_EmptyStore())
    assert any("сеть не запрашивалась" in m["почему"] for m in missing)
    got = contour.analyse(series, "официальный")
    got.missing = missing
    text = got.text()
    assert "Источников молчит" in text
    assert text.index("Источников молчит") < len(text)


class _EmptyStore:
    def ingest_log(self, binding_id=None):
        return []


def test_no_reference_series_is_a_state_not_a_crash():
    got = contour.analyse([], "официальный")
    assert got.leaders == []
    assert "сравнивать не с чем" in got.note


def test_a_short_timeline_refuses_to_measure():
    start = _ts(2026, 1, 1)
    ref = _series_from("официальный", [1, 2], start, 30, 1)
    cand = _series_from("ранний", [1, 2], start, 30, 1)
    got = contour.analyse([ref, cand], "официальный")
    assert got.leaders == []
    assert "короче" in got.note


def test_readiness_tells_what_works_and_what_is_missing():
    rep = contour.readiness()
    assert rep["работают сейчас"]
    assert rep["заблокированы"]
    assert rep["коннекторы написаны"]


def test_every_declared_open_source_names_its_license():
    for s in sources.SOURCES:
        if s.status == sources.OPEN:
            assert s.license, f"{s.key}: открыт, но лицензия не названа"


def test_the_xlsx_source_is_not_mislabelled_as_needing_a_key():
    """Данные открыты, мешает формат. Спутав, владелец пойдёт за ключом."""
    s = sources.BY_KEY["worldbank_pinksheet"]
    assert s.status == sources.NEEDS_DEP
    assert "ключа не требуют" in s.note
