# -*- coding: utf-8 -*-
"""Самостоятельный приём (iki/ingestion/auto_ingest.py) на синтетической площадке, где
ответ известен заранее: форматы, роли столбцов, треки, циклы, связи."""

from __future__ import annotations

import struct

import numpy as np
import pytest

from iki.ingestion import auto_ingest as ai
from iki.optimization import demo_data


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    d = tmp_path_factory.mktemp("площадка")
    truth = demo_data.make_demo(d)
    return d, truth, ai.ingest(d)


def _table(res, name):
    return next(t for t in res.tables if t.name == name)


def test_formats_by_bytes_not_extension(site, tmp_path):
    d, truth, res = site
    fmt = {p.name: ai.sniff(p)[0] for p in d.iterdir()}
    assert fmt == {"fleet.csv": "delimited", "registry.db": "sqlite", "roads.csv": "delimited",
                   "orders.csv": "delimited", "sensors.csv": "delimited", "machine.nc": "gcode",
                   "gps.nmea": "nmea", "plc.bin": "binary", "events.log": "logfmt"}
    assert len(res.files) == truth["files"] and not any(f.get("error") for f in res.files)
    wrong = tmp_path / "отчёт.xlsx"                       # расширение врёт: внутри NMEA
    wrong.write_bytes((d / "gps.nmea").read_bytes())
    assert ai.sniff(wrong)[0] == "nmea"


def test_headerless_telemetry_roles_come_from_values(site):
    _, _, res = site
    t = _table(res, "fleet")
    assert t.kind == "track" and t.unnamed
    roles = {c.name: c.role for c in t.columns.values()}
    assert roles == {"c0": "entity", "c1": "time", "c2": "lat", "c3": "lon"}
    assert t.columns["c2"].confidence == 0.6 and "соглашению" in t.columns["c2"].evidence
    assert "м/с" in t.columns["c2"].evidence, "скорость при таком чтении проверена и записана"


def test_sensor_floats_are_not_mistaken_for_coordinates(site, tmp_path):
    d, _, res = site
    s = _table(res, "sensors")
    assert s.kind == "timeseries" and s.col("lat") is None
    assert [c.name for c in s.by_role("measure")] == ["давление", "расход", "температура"]
    # тот же ряд без заголовка и с временем Unix: пара дробных столбцов в диапазоне широт,
    # но как координаты она дала бы километры в секунду — отвергается
    lines = (d / "sensors.csv").read_text(encoding="utf-8").splitlines()[1:]
    bare = tmp_path / "bare.csv"
    bare.write_text("\n".join(f"{demo_data.T0 + i},{float(l.split(',')[2]):.3f},{float(l.split(',')[3]):.3f}"
                              for i, l in enumerate(lines)), encoding="utf-8")
    t = ai.build_table(ai.read_file(bare)[0])
    assert t.unnamed and t.col("time") is not None and t.col("lat") is None and t.kind == "timeseries"


def test_tracks_outliers_stops_and_delay_place(site):
    _, truth, res = site
    tr = {t.entity: t for t in res.tracks}
    assert len(res.tracks) == truth["tracks"] and {"TRK-1", "TRK-2", "TRK-3"} <= set(tr)
    assert sum(t.outliers for t in res.tracks) == truth["fleet_outliers"]
    assert [s["place"].rsplit(":", 1)[1].upper() for s in tr["TRK-1"].stops] == demo_data.ROUTES["TRK-1"]
    first = tr["TRK-1"].trips[0]
    assert abs(first["distance_m"] / 1000 - demo_data.km("D1", "D2")) < 0.3
    assert all(3.0 < t.noise_m < 6.0 for t in (tr["TRK-1"], tr["TRK-2"], tr["TRK-3"])), "шум 4 м найден по треку"
    hot = [h for h in res.hotspots if h["bottleneck"]]
    la, lo, _ = demo_data.DEPOTS[truth["slow_depot"]]
    assert len(hot) == 1 and abs(hot[0]["lat"] - la) < 1e-3 and abs(hot[0]["lon"] - lo) < 1e-3
    g = tr["объект"]                                       # NMEA: 120 фиксов, одна фраза с плохой суммой отброшена
    assert len(g.t) == 120 and abs(g.lat[0] - demo_data.DEPOTS["D1"][0]) < 1e-3
    assert any("контрольной суммой: 1" in n for n in _table(res, "gps").notes)


def test_binary_records_layout_is_recovered(site):
    d, truth, res = site
    data = (d / "plc.bin").read_bytes()
    assert ai.record_length(data) == truth["plc_record"]
    t = _table(res, "plc")
    assert [c.name for c in t.columns.values()] == ["i4@0", "f4@4", "f4@8", "i2@12"]
    ts, vib, cur, temp = struct.unpack("<Iffh", data[:14])
    assert t.col("time").values[0] == ts and t.columns["i2@12"].values[0] == temp
    assert abs(t.columns["f4@4"].values[0] - vib) < 1e-6 and abs(t.columns["f4@8"].values[0] - cur) < 1e-5
    assert t.kind == "timeseries" and any("гипотеза" in n for n in t.notes)


def test_workflows_from_gcode_and_event_log(site):
    _, truth, res = site
    w = {x["table"]: x for x in res.workflows}
    m = w["machine"]
    assert m["dominant"] == truth["gcode_bottleneck"] and abs(m["states"][0]["total_s"] - 6 * 45) < 1e-6
    assert any("оценено" in n for n in _table(res, "machine").notes)
    e = w["events"]
    slow = e["slow_entities"][0]
    assert (slow["entity"], slow["state"]) == ("M2", "WAIT_MATERIAL") and slow["median_s"] > 5 * slow["others_median_s"]
    assert e["unstable"] == "WAIT_MATERIAL" and e["entities"] == 3


def test_ontology_links_sources_together(site):
    _, _, res = site
    rel = {(r["kind"], r["from"], r["to"]) for r in res.ontology["relations"]}
    for src in ("roads.откуда", "roads.куда", "orders.откуда", "orders.куда"):
        assert ("ссылка", src, "registry:депо.код") in rel
    assert any(k == "рядом" for k, _, _ in rel)
    assert res.ontology["types"][0]["type"] == "registry:депо" and res.ontology["types"][0]["geo"]
    visits = {(e["from"], e["to"]): e["visits"] for e in res.ontology["edges"]}
    assert visits[("объект:TRK-1", "registry:депо:d2")] == 2
    nv = res.network_view()
    assert len(nv["arcs"]) == 14 and sorted(nv["demands"]) == sorted((a, b, float(q)) for a, b, q in demo_data.ORDERS)
    assert set(nv["coords"]) == set(demo_data.DEPOTS)
    assert isinstance(res.to_dict()["tables"], list) and "трек «TRK-1»" in res.summary()


def test_geo_formats_and_hostile_xml(tmp_path):
    (tmp_path / "a.gpx").write_text(
        '<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><wpt lat="41.31" lon="69.28">'
        '<name>База</name></wpt><trk><name>рейс 7</name><trkseg>'
        + "".join(f'<trkpt lat="{41.31 + i * 1e-4}" lon="{69.28 + i * 1e-4}"><ele>455</ele>'
                  f'<time>2026-11-10T08:00:{i:02d}Z</time></trkpt>' for i in range(30))
        + "</trkseg></trk></gpx>", encoding="utf-8")
    (tmp_path / "b.geojson").write_text(
        '{"type":"FeatureCollection","features":[' + ",".join(
            f'{{"type":"Feature","properties":{{"код":"S{i}","мощность":{10 + i}}},'
            f'"geometry":{{"type":"Point","coordinates":[{69.2 + i / 100},{41.3 + i / 100}]}}}}' for i in range(6))
        + "]}", encoding="utf-8")
    (tmp_path / "c.kml").write_text(
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><name>Линия</name><LineString>'
        "<coordinates>69.20,41.30,400 69.21,41.31,401 69.22,41.32,402</coordinates></LineString></Placemark>"
        "</Document></kml>", encoding="utf-8")
    (tmp_path / "d.json").write_text('{"rows":[' + ",".join(
        f'{{"id":{i},"meta":{{"цех":"A{i % 2}"}},"temp":{20 + i / 10}}}' for i in range(12)) + "]}", encoding="utf-8")
    (tmp_path / "e.gpx").write_text('<?xml version="1.0"?><!DOCTYPE gpx [<!ENTITY a "aaaa">]><gpx>&a;</gpx>',
                                    encoding="utf-8")
    res = ai.ingest(tmp_path)
    by = {t.name: t for t in res.tables}
    assert by["a"].kind == "track" and by["a"].col("entity").values[0] == "рейс 7"
    assert by["a:waypoints"].col("key") is not None
    assert by["b"].col("lat").values[0] == 41.3 and by["b"].col("lon").values[0] == 69.2
    assert by["c"].col("lon").values[1] == 69.21 and by["c"].col("alt").values[2] == 402
    assert "meta.цех" in by["d"].columns and by["d"].n_rows == 12
    err = [f for f in res.files if f.get("error")]
    assert len(err) == 1 and "DOCTYPE" in err[0]["error"], "враждебный XML отклонён, приём не упал"


def test_column_kinds_from_value_shapes():
    f = lambda v: ai.infer_column("x", v)
    assert f(["1,5", "2,25", "", "3"]).kind == "float" and f(["1,5", "2,25", "", "3"]).missing == 0.25
    assert f(["1 234,56", "7"]).values[0] == 1234.56 and f(["1,234.56", "7"]).values[0] == 1234.56
    assert f(["12", "7", "0"]).kind == "int"
    d = f(["10.11.2026", "11.11.2026 08:30", "12.11.2026"])
    assert d.kind == "datetime" and d.values[1] - d.values[0] == 86400 + 8.5 * 3600
    assert f(["да", "нет", "да"]).kind == "bool"
    assert f([f"AB-{i:04d}" for i in range(50)]).kind == "id" and f([f"AB-{i:04d}" for i in range(50)]).key_like
    assert f(["цех А", "цех Б"] * 20).kind == "category"
    assert f(["длинное описание поломки номер %d на линии" % i for i in range(20)]).kind == "text"
    phones = [str(998900000000 + int(x)) for x in np.random.default_rng(0).integers(0, 9_999_999, 200)]
    assert f(phones).kind == "int", "телефоны в диапазоне миллисекунд Unix, но не идут по порядку — это не время"
    epoch = f([str(1794300000 + 10 * i) for i in range(50)])
    assert epoch.kind == "datetime" and epoch.confidence == 0.8


def test_cleaning_marks_and_keeps_rows(tmp_path):
    rng = np.random.default_rng(0)
    v = 50 + 30 * np.sin(np.arange(400) / 20) * np.exp(-np.arange(400) / 150) + rng.normal(0, 0.2, 400)
    v[137] += 25
    p = tmp_path / "ряд.csv"
    p.write_text("время;уровень\n" + "\n".join(f"{demo_data.T0 + i};{x:.3f}" for i, x in enumerate(v)), encoding="utf-8")
    t = ai.build_table(ai.read_file(p)[0])
    rep = ai.clean(t)
    c = t.columns["уровень"]
    assert rep["anomalies"] == {"уровень": 1} and bool(c.anomalies[137]) and t.n_rows == 400
    assert c.values[137] == pytest.approx(v[137], abs=1e-3), "значение на месте: помечено, а не удалено"
