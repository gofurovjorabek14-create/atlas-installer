# -*- coding: utf-8 -*-
"""Доменный слой МФО: схемы, склейка (Б1/Б2), винтажи, поведение, Б3/Б4."""
from datetime import date

import pytest

from iki.mfi import (Behavior, JoinResult, MissingSalt, coverage, build_rollrate,
                     build_vintages, choose_level, compute, compute_all,
                     detect_fields, join_journals, parse_date, parse_number,
                     pseudonymize, review_flags, split_geo, to_loan, to_payment)
from iki.mfi.schema import check_completeness
from iki.mfi.vintage import bucket_of, snapshots_from_loans

SALT = "очень-длинная-соль-клиента"


# --- схемы ----------------------------------------------------------------
def test_detects_local_column_names():
    m = detect_fields(["№ договора", "Дата выдачи", "Сумма", "Срок", "Ставка"])
    assert m["loan_id"] == "№ договора"
    assert m["issued_at"] == "Дата выдачи"
    assert m["principal"] == "Сумма"


def test_detects_uzbek_names():
    m = detect_fields(["shartnoma_raqami", "berilgan_sana", "kredit_summasi"])
    assert "loan_id" in m and "issued_at" in m and "principal" in m


def test_missing_field_is_absent_not_empty():
    m = detect_fields(["contract_no", "amount"])
    assert "issued_at" not in m
    ok, missing = check_completeness(m, "loans")
    assert ok is False and "issued_at" in missing


def test_pseudonymize_requires_long_salt():
    with pytest.raises(MissingSalt):
        pseudonymize("12345678901234", "")
    with pytest.raises(MissingSalt):
        pseudonymize("12345678901234", "short")


def test_pseudonymize_is_stable_and_hides_source():
    a = pseudonymize("31234567890123", SALT)
    b = pseudonymize("31234567890123", SALT)
    assert a == b and "31234567890123" not in a


def test_empty_number_is_none_not_zero():
    assert parse_number("") is None
    assert parse_number(None) is None
    assert parse_number("0") == 0.0


def test_local_number_formats():
    assert parse_number("1 250 000") == 1250000.0
    assert parse_number("12,5") == 12.5


def test_local_date_formats():
    assert parse_date("15.03.2025") == date(2025, 3, 15)
    assert parse_date("2025-03-15") == date(2025, 3, 15)
    assert parse_date("не дата") is None


def test_loan_pii_is_hashed():
    row = {"contract_no": "L1", "client_id": "31234567890123",
           "issue_date": "01.02.2025", "amount": "1000000"}
    rec = to_loan(row, detect_fields(row.keys()), SALT)
    assert rec.client_key and "31234567890123" not in rec.client_key
    assert rec.principal == 1000000.0


def test_payment_hour_is_none_when_absent():
    row = {"contract_no": "L1", "pay_date": "01.02.2025", "pay_amount": "100"}
    p = to_payment(row, detect_fields(row.keys()))
    assert p.hour is None


def test_payment_hour_parsed_when_present():
    row = {"contract_no": "L1", "pay_datetime": "2025-02-01 14:30:00",
           "pay_amount": "100"}
    p = to_payment(row, detect_fields(row.keys()))
    assert p.hour == 14


# --- склейка (Б1, Б2) -----------------------------------------------------
def _loans(n=10):
    return [{"contract_no": "L%d" % i, "client_id": "PIN%d" % i,
             "issue_date": "01.01.2025", "amount": "1000000", "term": "12",
             "rate": "0.30", "product": "экспресс", "dpd": "0"}
            for i in range(n)]


def _payments(n_loans=10, per_loan=8):
    out = []
    for i in range(n_loans):
        for k in range(per_loan):
            out.append({"contract_no": "L%d" % i,
                        "pay_date": "%02d.02.2025" % (k + 1),
                        "pay_amount": "100000", "plan_amount": "100000",
                        "pay_channel": "касса"})
    return out


def test_join_keeps_both_journals():
    """Б1: журнал выдач больше не вытесняется журналом платежей."""
    res = join_journals(_loans(), _payments(), salt=SALT)
    assert res.ok
    assert res.n_loans == 10 and res.n_payments == 80
    assert res.loans["L0"].principal == 1000000.0
    assert len(res.payments["L0"]) == 8


def test_join_refuses_on_low_match():
    payments = [{"contract_no": "OTHER%d" % i, "pay_date": "01.02.2025",
                 "pay_amount": "1"} for i in range(50)]
    res = join_journals(_loans(), payments, salt=SALT)
    assert res.ok is False and "разных периодов" in res.reason


def test_join_reports_orphans():
    pays = _payments() + [{"contract_no": "GHOST", "pay_date": "01.02.2025",
                           "pay_amount": "1"}]
    res = join_journals(_loans(), pays, salt=SALT)
    assert res.ok and res.orphan_payments == 1
    assert any("без договора" in w for w in res.warnings)


def test_join_refuses_without_required_fields():
    res = join_journals([{"amount": "1"}], _payments(), salt=SALT)
    assert res.ok is False and "не распознаны поля" in res.reason


def test_truncation_is_reported():
    """Б2: обрезка видна, а не проглатывается."""
    res = join_journals(_loans(), _payments(), salt=SALT, truncated=True)
    assert res.truncated and any("потолок" in w for w in res.warnings)


def test_missing_payment_time_is_warned():
    res = join_journals(_loans(), _payments(), salt=SALT)
    assert any("время платежа не записано" in w for w in res.warnings)


# --- винтажи --------------------------------------------------------------
def _loan_records(n=60, bad_every=4, month=1):
    from iki.mfi.schema import LoanRecord
    return [LoanRecord(loan_id="L%d" % i, issued_at=date(2025, month, 1),
                       principal=1000000.0,
                       dpd=(45 if i % bad_every == 0 else 0))
            for i in range(n)]


def test_vintage_curve_built_per_cohort():
    v = build_vintages(_loan_records(), as_of=date(2025, 7, 1))
    assert "2025-01" in v.cohorts()
    assert v.average_at_age(3) == pytest.approx(0.25, abs=0.01)


def test_immature_cohort_not_extrapolated():
    """Ошибка выжившего: молодая когорта не участвует в старших возрастах."""
    v = build_vintages(_loan_records(month=6), as_of=date(2025, 7, 1))
    assert v.average_at_age(12) is None


def test_small_cohort_is_not_published():
    v = build_vintages(_loan_records(n=5), as_of=date(2025, 7, 1))
    assert v.points == []
    assert any("не публикуется" in w for w in v.warnings)


def test_unknown_outcome_is_warned():
    from iki.mfi.schema import LoanRecord
    loans = [LoanRecord(loan_id="L%d" % i, issued_at=date(2025, 1, 1),
                        principal=1.0, dpd=(None if i < 20 else 0))
             for i in range(40)]
    v = build_vintages(loans, as_of=date(2025, 6, 1))
    assert any("исход неизвестен" in w for w in v.warnings)


def test_bucket_boundaries():
    assert bucket_of(0) == "0" and bucket_of(30) == "1-30"
    assert bucket_of(31) == "31-60" and bucket_of(200) == "90+"
    assert bucket_of(0, "списан") == "written_off"
    assert bucket_of(None) == ""


# --- roll-rate ------------------------------------------------------------
def _snaps():
    a = {"L%d" % i: "0" for i in range(100)}
    b = dict(a)
    for i in range(10):
        b["L%d" % i] = "1-30"
    c = dict(b)
    for i in range(5):
        c["L%d" % i] = "31-60"
    return [a, b, c]


def test_rollrate_estimates_transitions():
    # из корзины «0» наблюдалось 190 переходов (100 + 90), из них 10 в «1-30»
    rr = build_rollrate(_snaps())
    assert rr.counts["0"] == 190
    assert rr.matrix["0"]["1-30"] == pytest.approx(10 / 190, abs=1e-6)
    assert rr.matrix["0"]["0"] > rr.matrix["0"]["1-30"]
    assert rr.matrix["1-30"]["31-60"] == pytest.approx(0.5, abs=1e-6)
    assert rr.matrix["written_off"] == {"written_off": 1.0}


def test_thin_row_left_empty():
    rr = build_rollrate([{"L1": "0"}, {"L1": "1-30"}], min_count=10)
    assert "0" not in rr.matrix and rr.counts["0"] == 1


def test_projection_conserves_mass():
    rr = build_rollrate(_snaps())
    end = rr.project({"0": 1.0}, 6)[-1]
    assert sum(end.values()) == pytest.approx(1.0, abs=1e-9)


def test_expected_loss_is_non_negative():
    rr = build_rollrate(_snaps())
    assert rr.expected_loss({"0": 1.0}, 12) >= 0.0


def test_snapshot_from_loans():
    snap = snapshots_from_loans(_loan_records(n=10))
    assert len(snap) == 10 and set(snap.values()) <= {"0", "31-60"}


# --- поведение ------------------------------------------------------------
def _pays(n=10, **kw):
    from iki.mfi.schema import PaymentRecord
    out = []
    for i in range(n):
        out.append(PaymentRecord(loan_id="L1", paid_at=date(2025, 1 + i % 12, 5),
                                 amount=kw.get("amount", 100.0),
                                 planned_amount=100.0,
                                 channel=kw.get("channel", "касса"),
                                 due_date=date(2025, 1 + i % 12, 5),
                                 hour=kw.get("hour")))
    return out


def test_short_history_leaves_features_none():
    b = compute("L1", _pays(3))
    assert b.readable is False
    assert b.split_ratio is None and b.amount_cv is None


def test_features_computed_on_enough_history():
    b = compute("L1", _pays(12))
    assert b.readable and b.split_ratio is not None
    assert b.late_ratio == 0.0


def test_hour_entropy_none_without_hours():
    assert compute("L1", _pays(12)).pay_hour_entropy is None


def test_hour_entropy_computed_when_present():
    b = compute("L1", _pays(12, hour=14))
    assert b.pay_hour_entropy == pytest.approx(0.0, abs=1e-9)


def test_split_detected():
    from iki.mfi.schema import PaymentRecord
    ps = []
    for m in range(1, 9):
        ps.append(PaymentRecord("L1", date(2025, m, 5), 50.0, 100.0, "касса",
                                date(2025, m, 5)))
        ps.append(PaymentRecord("L1", date(2025, m, 7), 50.0, 100.0, "касса",
                                date(2025, m, 5)))
    assert compute("L1", ps).split_ratio == pytest.approx(1.0)


def test_min_pay_switch_detected():
    from iki.mfi.schema import PaymentRecord
    ps = [PaymentRecord("L1", date(2025, m, 5), 150.0, 100.0, "касса")
          for m in range(1, 7)]
    ps += [PaymentRecord("L1", date(2025, m, 5), 100.0, 100.0, "касса")
           for m in range(7, 13)]
    assert compute("L1", ps).min_pay_switch is True


def test_channel_drift_detected():
    from iki.mfi.schema import PaymentRecord
    ps = [PaymentRecord("L1", date(2025, m, 5), 100.0, 100.0, "касса")
          for m in range(1, 7)]
    ps += [PaymentRecord("L1", date(2025, m, 5), 100.0, 100.0, "перевод")
           for m in range(7, 13)]
    assert compute("L1", ps).channel_drift > 0.5


def test_coverage_flags_unreadable_features():
    profiles = {"L%d" % i: compute("L%d" % i, _pays(3)) for i in range(20)}
    rep = coverage(profiles)
    assert rep.readable_share == 0.0 and "почти не читаются" in rep.note


def test_behavior_converts_to_scoring_features():
    f = compute("L1", _pays(12)).as_scoring_features()
    assert f.months_observed > 0


# --- Б3: иерархическая география ------------------------------------------
def test_geo_split():
    assert split_geo("Ферганская обл. / Кувинский р-н / Янгиобод")[2] == "Янгиобод"
    assert split_geo("Ташкент")[0] == "Ташкент"
    assert split_geo("") == ("", "", "")


def test_high_cardinality_geo_is_not_dropped():
    """Б3: сотни махаллей больше не выбрасываются как идентификатор."""
    rows = [{"district": "Обл%d / Район%d / Махалля%d" % (i % 3, i % 12, i)}
            for i in range(400)]
    ch = choose_level(rows, "district")
    assert ch is not None
    assert ch.level in ("district", "region")
    assert ch.cardinality <= 40


def test_rare_values_go_to_other():
    rows = ([{"district": "Обл / Район1 / М1"}] * 50
            + [{"district": "Обл / Район2 / М%d" % i} for i in range(30)])
    ch = choose_level(rows, "district")
    assert ch is not None and "прочие" in ch.values


def test_mahalla_level_used_when_dense():
    rows = [{"district": "Обл / Район / М%d" % (i % 5)} for i in range(200)]
    ch = choose_level(rows, "district")
    assert ch is not None and ch.level == "mahalla"


def test_no_level_returns_none():
    assert choose_level([{"district": ""}] * 10, "district") is None


# --- Б4: разрезы по людям -------------------------------------------------
def _officer_rows():
    rows = []
    for i in range(120):
        rows.append({"officer": "A", "product": "экспресс",
                     "bad": i % 10 == 0})               # 10%
    for i in range(120):
        rows.append({"officer": "B", "product": "экспресс",
                     "bad": i % 2 == 0})                # 50%
    return rows


def test_review_flag_raised_for_outlier():
    flags = review_flags(_officer_rows(), "officer", "bad")
    assert flags and flags[0].subject == "B"
    assert flags[0].severity in ("watch", "review")


def test_flag_is_not_an_action():
    f = review_flags(_officer_rows(), "officer", "bad")[0]
    assert "повод посмотреть" in f.note


def test_small_officer_not_judged():
    rows = [{"officer": "C", "product": "p", "bad": True} for _ in range(5)]
    assert review_flags(rows, "officer", "bad") == []


def test_mix_adjustment_absolves_officer_with_hard_portfolio():
    """Офицер с трудным продуктом не помечается, если объясняется составом."""
    rows = []
    for i in range(150):
        rows.append({"officer": "A", "product": "лёгкий", "bad": i % 20 == 0})
    for i in range(150):
        rows.append({"officer": "B", "product": "трудный", "bad": i % 4 == 0})
    for i in range(150):
        rows.append({"officer": "C", "product": "трудный", "bad": i % 4 == 0})
    flags = review_flags(rows, "officer", "bad", mix_fields=("product",))
    assert not any(f.subject == "B" for f in flags)
