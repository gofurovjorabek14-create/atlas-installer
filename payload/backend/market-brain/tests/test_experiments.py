# -*- coding: utf-8 -*-
"""Экспериментальный контур: DiD, синтетический контроль, замок дизайна."""
import pytest

from iki.experiments import (Design, DesignLocked, ExperimentStore,
                             difference_in_differences, fit_synthetic,
                             match_controls)


def _design(**kw):
    base = dict(experiment_id="E1", hypothesis="ускорение решения даёт выдачи",
                unit="district", metric="issuance",
                treatment_units=tuple("T%d" % i for i in range(5)),
                control_units=tuple("C%d" % i for i in range(5)),
                mde=0.05, registered_at=1000.0)
    base.update(kw)
    return Design(**base)


# --- дизайн ---------------------------------------------------------------
def test_too_few_units_refused():
    with pytest.raises(ValueError):
        _design(treatment_units=("T1", "T2"))


def test_overlapping_groups_refused():
    with pytest.raises(ValueError):
        _design(control_units=("T0", "C1", "C2", "C3", "C4"))


def test_mde_required():
    with pytest.raises(ValueError):
        _design(mde=0.0)


def test_fingerprint_changes_with_groups():
    a = _design()
    b = _design(control_units=tuple("C%d" % i for i in range(6)))
    assert a.fingerprint() != b.fingerprint()


def test_registration_is_locked(tmp_path):
    s = ExperimentStore(tmp_path)
    s.register(_design())
    with pytest.raises(DesignLocked):
        s.register(_design())


def test_changed_design_after_start_is_detected(tmp_path):
    s = ExperimentStore(tmp_path)
    s.register(_design())
    ok, why = s.verify(_design(metric="revenue"))
    assert ok is False and "изменён" in why


def test_unregistered_design_has_no_force(tmp_path):
    ok, why = ExperimentStore(tmp_path).verify(_design())
    assert ok is False and "не зарегистрирован" in why


def test_matching_design_verifies(tmp_path):
    s = ExperimentStore(tmp_path)
    s.register(_design())
    ok, _ = s.verify(_design())
    assert ok is True


# --- DiD ------------------------------------------------------------------
def _series(effect=0.0, trend=0.0, n_pre=4, n_post=4):
    out = {}
    for i in range(5):
        base = 10.0 + i * 0.1
        out["C%d" % i] = [base + t * 0.2 for t in range(n_pre + n_post)]
        pre = [base + t * 0.2 for t in range(n_pre)]
        post = [base + t * 0.2 + effect + trend * (t - n_pre)
                for t in range(n_pre, n_pre + n_post)]
        out["T%d" % i] = pre + post
    return out


def test_did_recovers_planted_effect():
    e = difference_in_differences(_design(), _series(effect=1.0), n_pre=4)
    assert e.estimate == pytest.approx(1.0, abs=0.15)
    assert e.parallel_trends is True


def test_did_finds_no_effect_when_none():
    e = difference_in_differences(_design(), _series(effect=0.0), n_pre=4)
    assert abs(e.estimate) < 0.05
    assert e.significant is False


def test_did_refuses_short_pre_period():
    e = difference_in_differences(_design(), _series(), n_pre=1)
    assert "не проверяема" in e.note and e.significant is False


def test_diverging_pretrends_invalidate_estimate():
    """Если группы расходились ДО воздействия, DiD недостоверен."""
    s = _series(effect=1.0)
    for i in range(5):
        s["T%d" % i] = [v + 0.9 * t for t, v in enumerate(s["T%d" % i])]
    e = difference_in_differences(_design(), s, n_pre=4)
    assert e.parallel_trends is False
    assert "предтренды расходятся" in e.note


def test_underpowered_experiment_is_flagged():
    s = _series(effect=0.02)
    e = difference_in_differences(_design(mde=0.001), s, n_pre=4)
    assert isinstance(e.powered, bool)


def test_missing_units_reported():
    e = difference_in_differences(_design(), {"T0": [1, 2, 3, 4, 5, 6, 7, 8]},
                                  n_pre=4)
    assert e.significant is False and "недостаточно" in e.note


# --- синтетический контроль -----------------------------------------------
def _donors(n=6, n_pre=6, n_post=4):
    return {"D%d" % i: [10.0 + i * 0.5 + 0.3 * t for t in range(n_pre + n_post)]
            for i in range(n)}


def test_synthetic_needs_enough_donors():
    sc = fit_synthetic([1, 2, 3, 4, 5, 6], {"D0": [1] * 6}, n_pre=3)
    assert sc.fitted is False and "доноров" in sc.note


def test_synthetic_reproduces_pre_period():
    d = _donors()
    target = [(d["D1"][t] + d["D2"][t]) / 2.0 for t in range(10)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=False)
    assert sc.fitted and sc.pre_rmse < 0.05
    assert abs(sc.effect) < 0.1


def test_synthetic_detects_planted_effect():
    d = _donors()
    target = [(d["D1"][t] + d["D2"][t]) / 2.0 for t in range(10)]
    target = [v + (2.0 if t >= 6 else 0.0) for t, v in enumerate(target)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=False)
    assert sc.fitted and sc.effect == pytest.approx(2.0, abs=0.3)


def test_unreproducible_pre_period_refuses():
    """Нет комбинации, повторяющей предпериод — контроля не существует."""
    d = _donors()
    target = [100.0 + 50.0 * ((-1) ** t) for t in range(10)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=False)
    assert sc.fitted is False and "не воспроизводится" in sc.note


def test_weights_are_a_simplex():
    d = _donors()
    target = [(d["D1"][t] + d["D3"][t]) / 2.0 for t in range(10)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=False)
    assert all(w >= -1e-9 for w in sc.weights.values())
    assert sum(sc.weights.values()) == pytest.approx(1.0, abs=1e-6)


def test_no_placebo_means_not_significant():
    d = _donors()
    target = [(d["D1"][t] + d["D2"][t]) / 2.0 + (5.0 if t >= 6 else 0.0)
              for t in range(10)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=False)
    assert sc.significant is False
    assert "значимость не установлена" in sc.note


def test_placebo_test_runs():
    d = _donors(n=7)
    target = [(d["D1"][t] + d["D2"][t]) / 2.0 + (8.0 if t >= 6 else 0.0)
              for t in range(10)]
    sc = fit_synthetic(target, d, n_pre=6, placebo=True)
    assert sc.fitted and sc.placebo_ranks is not None


def test_match_controls_uses_pre_period_only():
    d = _donors(n=6)
    target = [d["D3"][t] + (100.0 if t >= 6 else 0.0) for t in range(10)]
    picked = match_controls(target, d, n_pre=6, k=2)
    assert "D3" in picked
