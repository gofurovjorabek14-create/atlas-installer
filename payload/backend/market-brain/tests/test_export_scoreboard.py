# -*- coding: utf-8 -*-
"""Экспорт клиента и итоговая таблица периода."""
import json
import time
import zipfile
from pathlib import Path

import pytest

from iki.decision.model import ForecastRecord, OutcomeRecord
from iki.decision.store import DecisionStore
from iki.experiments import Design, ExperimentStore
from iki.mandate import OverrideLedger, TriggerStore
from iki.mfi.export import (EXPORT_FORMAT, collect, export_zip, restore,
                            verify_zip)
from iki.strategic.scoreboard import MIN_PAIRS, build, render_text

NOW = 1_760_000_000.0


def _seed(root: Path, n=15):
    """Наполнить каталог данных как после года работы."""
    store = DecisionStore(root / "decisions")
    for i in range(n):
        r = ForecastRecord(geo="UZ", product_ref="microloan", family="credit",
                           scenario_hash="s%d" % i, decision_class="c",
                           base_yes_rate=0.2, equilibrium_yes_rate=0.2,
                           static_yes_rate=0.2, interval_low=0.15,
                           interval_high=0.25)
        r.created_at = NOW - 86400.0 * (n - i)
        pid = store.append_forecast(r)
        oc = OutcomeRecord(prediction_id=pid, actual_yes_rate=0.21,
                           actual_n=100)
        oc.observed_at = NOW - 86400.0 * (n - i) + 3600.0
        store.append_outcome("UZ", oc)

    gt = root / "groundtruth"
    gt.mkdir(parents=True, exist_ok=True)
    (gt / "observations.ndjson").write_text(
        '{"subject_id":"r1","channel":"hiring","value":3}\n', encoding="utf-8")
    wg = root / "wargame"
    wg.mkdir(parents=True, exist_ok=True)
    (wg / "beliefs.ndjson").write_text('{"rival_id":"r1"}\n', encoding="utf-8")
    return store


# ==========================================================================
# Экспорт
# ==========================================================================
def test_collect_gathers_parts(tmp_path):
    _seed(tmp_path)
    files, man = collect("UZ", root=tmp_path)
    assert "ledger/forecasts.ndjson" in files
    assert "ledger/outcomes.ndjson" in files
    assert man.parts["forecasts"]["records"] == 15


def test_empty_parts_are_declared_not_faked(tmp_path):
    files, man = collect("UZ", root=tmp_path)
    assert files == {}
    assert any("пуста" in w for w in man.warnings)


def test_salt_never_exported(tmp_path):
    _seed(tmp_path)
    (tmp_path / "salt").write_text("секретная-соль", encoding="utf-8")
    files, man = collect("UZ", root=tmp_path)
    blob = "\n".join(files.values())
    assert "секретная-соль" not in blob
    assert "salt" in man.excluded


def test_zip_has_manifest_and_readme(tmp_path):
    _seed(tmp_path)
    out = export_zip(str(tmp_path / "export.zip"), "UZ", root=tmp_path)
    with zipfile.ZipFile(out["path"]) as z:
        names = z.namelist()
        assert "MANIFEST.json" in names and "README.txt" in names
        readme = z.read("README.txt").decode("utf-8")
    assert "Соли псевдонимизации" in readme or "соли" in readme.lower()


def test_manifest_records_checksums(tmp_path):
    _seed(tmp_path)
    export_zip(str(tmp_path / "e.zip"), "UZ", root=tmp_path)
    with zipfile.ZipFile(tmp_path / "e.zip") as z:
        man = json.loads(z.read("MANIFEST.json").decode("utf-8"))
    assert man["format"] == EXPORT_FORMAT
    assert all("sha256" in p for p in man["parts"].values())


def test_verify_accepts_intact_archive(tmp_path):
    _seed(tmp_path)
    export_zip(str(tmp_path / "e.zip"), "UZ", root=tmp_path)
    v = verify_zip(str(tmp_path / "e.zip"))
    assert v.ok and v.parts_checked > 0


def test_verify_detects_tampered_archive(tmp_path):
    _seed(tmp_path)
    src = tmp_path / "e.zip"
    export_zip(str(src), "UZ", root=tmp_path)
    dst = tmp_path / "tampered.zip"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "ledger/forecasts.ndjson":
                data = data.replace(b'"base_yes_rate":0.2',
                                    b'"base_yes_rate":0.9')
            zout.writestr(item, data)
    v = verify_zip(str(dst))
    assert v.ok is False and "forecasts" in v.mismatched


def test_verify_rejects_missing_archive(tmp_path):
    assert verify_zip(str(tmp_path / "нет.zip")).ok is False


def test_restore_roundtrip(tmp_path):
    _seed(tmp_path)
    export_zip(str(tmp_path / "e.zip"), "UZ", root=tmp_path)
    target = tmp_path / "restored"
    res = restore(str(tmp_path / "e.zip"), str(target))
    assert res["restored"] is True
    back = DecisionStore(target / "decisions")
    assert len(back.load_forecasts("UZ")) == 15
    assert len(back.load_pairs("UZ")) == 15


def test_restore_refuses_broken_archive(tmp_path):
    (tmp_path / "broken.zip").write_bytes(b"not a zip archive")
    res = restore(str(tmp_path / "broken.zip"), str(tmp_path / "out"))
    assert res["restored"] is False


def test_restore_warns_about_salt(tmp_path):
    _seed(tmp_path)
    export_zip(str(tmp_path / "e.zip"), "UZ", root=tmp_path)
    res = restore(str(tmp_path / "e.zip"), str(tmp_path / "r"))
    assert "соль" in res["note"]


def test_include_filter(tmp_path):
    _seed(tmp_path)
    files, _man = collect("UZ", root=tmp_path, include=["forecasts"])
    assert list(files) == ["ledger/forecasts.ndjson"]


def test_scorecard_exported_when_given(tmp_path):
    import random
    from iki.mfi.scorecard import train
    rows = [{"dsti": random.Random(i).uniform(0.1, 0.9),
             "bad": i % 3 == 0} for i in range(600)]
    card = train(rows, "bad", ["dsti"], check_permutation=False)
    files, man = collect("UZ", root=tmp_path, scorecard=card)
    if card.trained:
        assert "models/scorecard.json" in files
        assert man.parts["scorecard"]["records"] == 1


# ==========================================================================
# Итоговая таблица
# ==========================================================================
def test_scoreboard_uses_ledger_not_input(tmp_path):
    store = _seed(tmp_path)
    sb = build(geo="UZ", now=NOW, decision_store=store)
    mae = sb.get("forecast_mae")
    assert mae is not None and mae.value == pytest.approx(0.01, abs=1e-6)
    assert mae.source == "леджер прогнозов"


def test_thin_history_reports_missing_not_zero(tmp_path):
    store = _seed(tmp_path, n=3)
    sb = build(geo="UZ", now=NOW, decision_store=store)
    assert sb.get("forecast_mae") is None
    assert any("закрытых пар" in m for m in sb.missing)


def test_metric_without_basis_is_marked(tmp_path):
    store = _seed(tmp_path)
    sb = build(geo="UZ", now=NOW, decision_store=store)
    cov = sb.get("interval_coverage")
    assert cov is not None and cov.basis == 0.9


def test_external_metrics_require_client_input(tmp_path):
    store = _seed(tmp_path)
    sb = build(geo="UZ", now=NOW, decision_store=store)
    assert any("стоимость риска" in m for m in sb.missing)
    sb2 = build(geo="UZ", now=NOW, decision_store=store,
                cost_of_risk=(0.13, 0.08))
    cor = sb2.get("cost_of_risk")
    assert cor is not None and cor.improved is True


def test_higher_is_better_direction_respected(tmp_path):
    store = _seed(tmp_path)
    sb = build(geo="UZ", now=NOW, decision_store=store,
               cost_of_risk=(0.08, 0.13), market_share=(0.10, 0.16))
    assert sb.get("cost_of_risk").improved is False
    assert sb.get("market_share").improved is True


def test_overrides_and_chain_checked(tmp_path):
    store = _seed(tmp_path)
    led = OverrideLedger(tmp_path / "mandate")
    sb = build(geo="UZ", now=NOW, decision_store=store, override_ledger=led)
    m = sb.get("mandate_overrides")
    assert m is not None and m.value == 0.0


def test_escalated_triggers_become_caveat(tmp_path):
    store = _seed(tmp_path)
    ts = TriggerStore(tmp_path / "mandate")
    from iki.mandate.triggers import TriggerEvent
    ts.log(TriggerEvent("T1", "dpd30_rate", "alarm", 0.2, 0.08, "escalated",
                        NOW - 3600.0, "cro", ""))
    sb = build(geo="UZ", now=NOW, decision_store=store, trigger_store=ts)
    assert any("эскалировано" in c for c in sb.caveats)


def test_experiments_counted(tmp_path):
    store = _seed(tmp_path)
    es = ExperimentStore(tmp_path / "experiments")
    es.register(Design(experiment_id="E1", hypothesis="h", unit="district",
                       metric="issuance",
                       treatment_units=tuple("T%d" % i for i in range(5)),
                       control_units=tuple("C%d" % i for i in range(5)),
                       mde=0.05, registered_at=NOW - 86400.0))
    sb = build(geo="UZ", now=NOW, decision_store=store, experiment_store=es)
    assert sb.get("experiments_registered").value == 1.0


def test_empty_period_is_honest(tmp_path):
    store = DecisionStore(tmp_path / "decisions")
    sb = build(geo="UZ", now=NOW, decision_store=store)
    assert any("отчитываться нечем" in c for c in sb.caveats)


def test_render_text_shows_basis_and_missing(tmp_path):
    store = _seed(tmp_path)
    sb = build(geo="UZ", now=NOW, decision_store=store,
               cost_of_risk=(0.13, 0.08))
    text = render_text(sb)
    assert "база" in text and "НЕ ПОСЧИТАНО" in text
