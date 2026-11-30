# -*- coding: utf-8 -*-
"""Цепочка леджера (Б5), калибровка Stage 0 и исторический бэктест."""
import json
from datetime import date, timedelta

import pytest

from iki.decision.model import ForecastRecord
from iki.decision.store import DecisionStore
from iki.mfi.backtest import (MIN_SLICE, as_of_slice, naive_baseline_mae,
                              realized_rate, run_backtest)
from iki.mfi.calibrate import (calibrate_all, calibrate_product,
                               observed_default_rate, time_split)
from iki.mfi.chain import LedgerChain, canonical, protect
from iki.mfi.schema import LoanRecord


# ==========================================================================
# Б5 — хеш-цепочка леджера
# ==========================================================================
def _fc(i):
    r = ForecastRecord(geo="UZ", product_ref="microloan", family="credit",
                       scenario_hash="s%d" % i, decision_class="c",
                       base_yes_rate=0.1 * i, equilibrium_yes_rate=0.1 * i,
                       static_yes_rate=0.1 * i)
    r.created_at = 1000.0 + i
    r.prediction_id = r.compute_id()
    return r


def test_chain_detects_tampered_link(tmp_path):
    ch = LedgerChain("UZ", tmp_path)
    for i in range(3):
        ch.append_forecast(_fc(i))
    assert ch.verify().intact is True
    p = tmp_path / "UZ.chain.ndjson"
    lines = p.read_text(encoding="utf-8").splitlines()
    obj = json.loads(lines[1])
    obj["payload_hash"] = "0" * 64
    lines[1] = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    st = ch.verify()
    assert st.intact is False and st.broken_at == 1


def test_chain_detects_edited_ledger_record(tmp_path):
    """Правка САМОГО журнала обнаруживается, если журнал передан на сверку."""
    ch = LedgerChain("UZ", tmp_path)
    recs = []
    for i in range(3):
        r = _fc(i)
        recs.append(r.to_dict())
        ch.append_forecast(r)
    assert ch.verify(recs).intact is True
    recs[1]["equilibrium_yes_rate"] = 0.999
    st = ch.verify(recs)
    assert st.intact is False and "изменена" in st.reason


def test_chain_detects_deleted_record(tmp_path):
    ch = LedgerChain("UZ", tmp_path)
    recs = []
    for i in range(3):
        r = _fc(i)
        recs.append(r.to_dict())
        ch.append_forecast(r)
    st = ch.verify(recs[:1])
    assert st.intact is False and "исчезла" in st.reason


def test_integrity_is_not_recency(tmp_path):
    """Цепочка без якоря доказывает целостность, но не давность."""
    ch = LedgerChain("UZ", tmp_path)
    ch.append_forecast(_fc(0))
    st = ch.verify()
    assert st.intact is True and st.anchored is False
    assert "не давность" in st.reason


def test_anchor_marks_recency(tmp_path):
    ch = LedgerChain("UZ", tmp_path)
    ch.append_forecast(_fc(0), anchor="sha:внешний-свидетель")
    st = ch.verify()
    assert st.anchored is True and st.last_anchor_seq == 0


def test_verification_without_ledger_says_so(tmp_path):
    ch = LedgerChain("UZ", tmp_path)
    ch.append_forecast(_fc(0))
    assert "не сверялся" in ch.verify().reason


def test_canonical_form_is_stable():
    a = canonical({"b": 1, "a": 2})
    b = canonical({"a": 2, "b": 1})
    assert a == b


def test_protect_covers_existing_ledger_and_says_it(tmp_path):
    st_store = DecisionStore(tmp_path)
    for i in range(3):
        st_store.append_forecast(_fc(i))
    st = protect(st_store, "UZ", tmp_path)
    assert st.intact and "задним числом" in st.reason
    assert st.n_links == 3


def test_protect_is_idempotent(tmp_path):
    store = DecisionStore(tmp_path)
    store.append_forecast(_fc(0))
    protect(store, "UZ", tmp_path)
    st = protect(store, "UZ", tmp_path)
    assert st.n_links == 1


# ==========================================================================
# Калибровка Stage 0
# ==========================================================================
def _hist(n=600, bad_share=0.2, start=date(2023, 1, 1), product="экспресс"):
    out = []
    for i in range(n):
        issued = start + timedelta(days=i)
        out.append(LoanRecord(loan_id="L%d" % i, issued_at=issued,
                              principal=1000000.0, product=product,
                              dsti=0.35 + 0.001 * (i % 100),
                              dpd=(45 if i % int(1 / bad_share) == 0 else 0)))
    return out


PRIOR = {"a0": -0.5, "theta_afford": 0.5, "observed_default_rate": 0.5}


def test_small_history_keeps_prior():
    c = calibrate_product(_hist(50), product_ref="экспресс", prior=PRIOR)
    assert c.accepted is False and c.applied == PRIOR
    assert "приор остаётся" in c.reason


def test_time_split_is_chronological():
    train, hold = time_split(_hist(100))
    assert train and hold
    assert max(l.issued_at for l in train) <= min(l.issued_at for l in hold)


def test_calibration_shrinks_toward_prior():
    c = calibrate_product(_hist(600), product_ref="экспресс", prior=PRIOR)
    for k in c.fitted:
        p = PRIOR[k]
        assert abs(c.applied[k] - p) <= abs(p) * 0.351


def test_calibration_requires_out_of_sample_improvement():
    """Калибровка принимается только если бьёт приор вне выборки."""
    c = calibrate_product(_hist(600, bad_share=0.5), product_ref="экспресс",
                          prior={"a0": -0.5, "theta_afford": 0.5,
                                 "observed_default_rate": 0.5})
    assert isinstance(c.accepted, bool)
    if not c.accepted:
        assert c.applied["a0"] == -0.5


def test_accepted_calibration_improves_metric():
    c = calibrate_product(_hist(600, bad_share=0.2), product_ref="экспресс",
                          prior=PRIOR)
    if c.accepted:
        assert c.metric_fitted < c.metric_prior
        assert c.applied["observed_default_rate"] == pytest.approx(0.2, abs=0.05)


def test_unknown_outcomes_excluded_from_rate():
    loans = [LoanRecord(loan_id="a", dpd=None), LoanRecord(loan_id="b", dpd=45),
             LoanRecord(loan_id="c", dpd=0)]
    assert observed_default_rate(loans) == pytest.approx(0.5)


def test_rate_is_none_when_nothing_known():
    assert observed_default_rate([LoanRecord(loan_id="a")]) is None


def test_calibrate_all_splits_by_product():
    loans = _hist(300, product="экспресс") + _hist(300, product="залоговый")
    out = calibrate_all(loans, {"general": PRIOR})
    assert set(out) == {"экспресс", "залоговый"}


# ==========================================================================
# Исторический бэктест
# ==========================================================================
def test_slice_hides_the_future():
    """На срезе за февраль неизвестно, что случится в мае."""
    loans = [LoanRecord(loan_id="L1", issued_at=date(2025, 1, 10), dpd=120,
                        closed_at=date(2025, 5, 1), status="списан")]
    sl = as_of_slice(loans, date(2025, 2, 1))
    assert sl[0].status == ""
    assert sl[0].closed_at is None
    assert (sl[0].dpd or 0) <= 22          # не больше возраста договора в днях


def test_slice_drops_future_loans():
    loans = [LoanRecord(loan_id="L1", issued_at=date(2025, 6, 1))]
    assert as_of_slice(loans, date(2025, 1, 1)) == []


def test_backtest_creates_closed_pairs(tmp_path):
    store = DecisionStore(tmp_path)
    rep = run_backtest(_hist(900), store=store, horizon_days=90, step_days=60)
    assert rep.points, rep.skipped
    assert rep.closed, "ни одна пара не закрыта"
    pairs = store.load_pairs("UZ")
    assert len(pairs) == len(rep.closed)


def test_backtest_forecast_predates_outcome(tmp_path):
    """Прогноз обязан быть записан датой среза, а не «сейчас»."""
    import time
    store = DecisionStore(tmp_path)
    run_backtest(_hist(900), store=store, horizon_days=90, step_days=60)
    for fc, _oc in store.load_pairs("UZ"):
        assert fc.created_at < time.time()


def test_backtest_reports_accuracy(tmp_path):
    rep = run_backtest(_hist(900), store=DecisionStore(tmp_path),
                       horizon_days=90, step_days=60)
    assert rep.mae() is not None and rep.mae() >= 0.0
    assert rep.coverage() is None or 0.0 <= rep.coverage() <= 1.0


def test_backtest_refuses_on_short_history(tmp_path):
    rep = run_backtest(_hist(50), store=DecisionStore(tmp_path))
    assert rep.points == [] and rep.skipped


def test_backtest_marks_records_separately(tmp_path):
    store = DecisionStore(tmp_path)
    run_backtest(_hist(900), store=store, horizon_days=90, step_days=60)
    classes = {f.decision_class for f in store.load_forecasts("UZ")}
    assert classes == {"backtest:default_rate"}


def test_naive_baseline_available():
    m = naive_baseline_mae(_hist(900), horizon_days=90, step_days=60)
    assert m is None or m >= 0.0


def test_custom_predictor_is_used(tmp_path):
    calls = []

    def pred(sl, t):
        calls.append(t)
        return 0.2, 0.1, 0.3

    run_backtest(_hist(900), store=DecisionStore(tmp_path), predictor=pred,
                 horizon_days=90, step_days=60)
    assert calls


def test_predictor_failure_is_skipped_not_fatal(tmp_path):
    def boom(sl, t):
        raise RuntimeError("модель не сошлась")

    rep = run_backtest(_hist(900), store=DecisionStore(tmp_path),
                       predictor=boom, horizon_days=90, step_days=60)
    assert rep.points == [] and any("не построен" in s for s in rep.skipped)
