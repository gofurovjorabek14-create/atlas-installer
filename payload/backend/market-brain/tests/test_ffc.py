# -*- coding: utf-8 -*-
"""FFC: двухскоростные веса, ассимиляция, разбор горизонта, регуляторный контур."""
import pytest

from iki.ffc import (Ensemble, FFCResult, HazardModel, RegFeatures, RegRule,
                     RegStore, TwoSpeedUpdater, close_the_loop, decompose_error,
                     make_rng, stress_portfolio, to_structural)


# --- быстрый контур -------------------------------------------------------
def test_rls_learns_linear_relation():
    u = TwoSpeedUpdater(["a", "b"])
    for i in range(60):
        x = [1.0, float(i % 5)]
        u.fast_update(x, 2.0 + 3.0 * x[1])
    assert u.predict([1.0, 2.0]) == pytest.approx(8.0, abs=0.2)


def test_single_observation_moves_but_does_not_flip_weights():
    """Мгновенная реакция — да; мгновенное забвение накопленного — нет."""
    u = TwoSpeedUpdater(["a"])
    for _ in range(60):
        u.fast_update([1.0], 10.0)
    before = u.predict([1.0])
    u.fast_update([1.0], -50.0)
    after = u.predict([1.0])
    assert after < before
    assert after > 0.0


def test_regime_break_inflates_covariance_not_zeroes_weights():
    u = TwoSpeedUpdater(["a"])
    for _ in range(40):
        u.fast_update([1.0], 5.0)
    w_before = list(u.w)
    for _ in range(25):
        u.fast_update([1.0], 60.0)
    assert u.regime_breaks >= 1
    assert u.w != w_before
    assert u.w[0] != 0.0


def test_structure_untouched_without_enough_pairs():
    u = TwoSpeedUpdater(["a"])
    res = u.slow_update("UZ", "microloan", n_pairs=3)
    assert res["applied"] is False


def test_weights_persist(tmp_path):
    u = TwoSpeedUpdater(["a", "b"])
    u.fast_update([1.0, 2.0], 5.0)
    u.save("UZ", "microloan", tmp_path)
    back = TwoSpeedUpdater.load("UZ", "microloan", ["a", "b"], tmp_path)
    assert back.n_updates == 1
    assert back.w == pytest.approx(u.w)


# --- ассимиляция ----------------------------------------------------------
def test_assimilation_pulls_mean_toward_fact():
    e = Ensemble.start(10.0, 2.0, n=200)
    rnd = make_rng(1)
    e.assimilate(20.0, 1.0, rnd)
    assert e.mean > 15.0


def test_no_ensemble_collapse_after_24_steps():
    """Главный тихий отказ ансамблевых методов: разброс уходит в ноль."""
    e = Ensemble.start(10.0, 2.0, n=200)
    rnd = make_rng(7)
    for _ in range(24):
        e.advance(rnd)
        e.assimilate(10.0, 0.05, rnd)
    assert e.sd > 0.0
    assert not e.collapsed()


def test_guard_fires_on_overconfident_observations():
    e = Ensemble.start(10.0, 2.0, n=100)
    rnd = make_rng(3)
    for _ in range(15):
        e.assimilate(10.0, 0.001, rnd)
    assert e.collapsed_guard_hits > 0


# --- разбор ошибки по горизонту ------------------------------------------
def test_bias_dominant_recommends_structure():
    pairs = [(1.0, 3.0), (1.1, 3.1), (0.9, 2.9), (1.0, 3.0), (1.05, 3.05)]
    d = decompose_error(pairs, 90)
    assert d.dominant == "bias"
    assert "структур" in d.advice


def test_low_r2_blocks_point_forecast():
    pairs = [(1.0, 5.0), (1.0, -5.0), (1.0, 4.0), (1.0, -4.0), (1.0, 3.0)]
    d = decompose_error(pairs, 365)
    assert d.point_forecast_ok is False
    assert "структурн" in d.advice


def test_thin_history_refuses_decomposition():
    assert decompose_error([(1.0, 1.0)], 90).advice.startswith("наблюдений")


def test_structural_forecast_is_falsifiable():
    sf = to_structural(365, [{"mechanism": "поток_переводов"},
                             {"mechanism": "рост_dpd30"},
                             {"mechanism": "давление_на_кассу"}])
    ok = sf.verify(["поток_переводов", "рост_dpd30", "давление_на_кассу"])
    assert ok["order_kept"] and ok["coverage"] == 1.0
    bad = sf.verify(["давление_на_кассу", "поток_переводов"])
    assert bad["order_kept"] is False


# --- регуляторный контур --------------------------------------------------
def test_hazard_refuses_to_predict_untrained():
    m = HazardModel()
    assert m.predict(RegFeatures(0.4, 0.1, 0.1, 0.5)) is None


def test_hazard_needs_min_episodes():
    m = HazardModel()
    X = [RegFeatures(0.4, 0.1, 0.1, 0.5)] * 5
    assert m.fit(X, [1] * 5) is False
    assert m.trained is False


def test_hazard_learns_direction():
    hot = [RegFeatures(0.6, 0.15, 0.12, 0.9)] * 10
    calm = [RegFeatures(0.05, 0.03, 0.08, 0.1)] * 10
    m = HazardModel()
    assert m.fit(hot + calm, [1] * 10 + [0] * 10) is True
    p_hot = m.predict(RegFeatures(0.6, 0.15, 0.12, 0.9))
    p_calm = m.predict(RegFeatures(0.05, 0.03, 0.08, 0.1))
    assert p_hot > p_calm


def test_hazard_interval_is_wide_not_narrow():
    m = HazardModel()
    m.fit([RegFeatures(0.6, 0.15, 0.12, 0.9)] * 10
          + [RegFeatures(0.05, 0.03, 0.08, 0.1)] * 10, [1] * 10 + [0] * 10)
    p, lo, hi = m.predict_with_interval(RegFeatures(0.4, 0.1, 0.1, 0.5))
    assert lo < p < hi and (hi - lo) > 0.03


def test_dsti_cap_stress_uses_engine_channel():
    loans = [{"dsti": 0.7, "amount": 1000, "rate": 0.3},
             {"dsti": 0.4, "amount": 2000, "rate": 0.3},
             {"dsti": 0.55, "amount": 1500, "rate": 0.3}]
    r = stress_portfolio(RegRule("dsti_cap", 0.5), loans)
    assert r.n_cut == 2
    assert r.theta_override == pytest.approx(0.5)
    assert r.volume_cut == pytest.approx(2500)


def test_reserve_rule_binds_capital_not_cuts_loans():
    r = stress_portfolio(RegRule("reserve_rate", 0.1),
                         [{"amount": 1000}, {"amount": 2000}])
    assert r.n_cut == 0 and r.volume_cut == pytest.approx(300.0)


def test_unknown_rule_kind_rejected():
    with pytest.raises(ValueError):
        RegRule("mind_control", 1.0)


def test_regstore_is_idempotent_and_lists_pending(tmp_path):
    s = RegStore(root=tmp_path)
    r = RegRule("dsti_cap", 0.5, stage="discussed", source_url="https://x",
                first_seen=1000.0, effective_from=1000.0 + 60 * 86400)
    assert s.append(r) is True
    assert s.append(r) is False
    pend = s.pending()
    assert len(pend) == 1 and pend[0].lead_days == pytest.approx(60.0)


# --- замыкание петли ------------------------------------------------------
class _P:
    def __init__(self, x):
        self.x = x


class _O:
    def __init__(self, verdict, actual):
        self.verdict = verdict
        self.actual = actual


def _run(pairs, chains, tmp_path, allow_structure=True):
    return close_the_loop(pairs, geo="UZ", product_ref="microloan",
                          features_fn=lambda p: p.x,
                          actual_fn=lambda o: o.actual,
                          keys=["a", "b"], chains=chains, root=tmp_path,
                          allow_structure=allow_structure)


def test_no_data_verdict_never_updates_weights(tmp_path):
    """Вердикт «проверить было нечем» не имеет права учить модель."""
    pairs = [(_P([1.0, 1.0]), _O("no_data", 0.0)) for _ in range(5)]
    res = _run(pairs, [], tmp_path)
    assert res.n_learned == 0 and res.n_skipped_no_data == 5
    assert res.fast_rmse is None


def test_loop_learns_on_real_facts(tmp_path):
    pairs = [(_P([1.0, float(i)]), _O("hit", 2.0 + float(i))) for i in range(10)]
    res = _run(pairs, [], tmp_path)
    assert res.n_learned == 10 and res.fast_rmse is not None


def test_structure_requires_min_model_error_outcomes(tmp_path):
    pairs = [(_P([1.0, float(i)]), _O("miss", float(i))) for i in range(15)]
    few = _run(pairs, [{"mechanism": "ошибка_модели"}] * 2, tmp_path)
    assert few.structure["applied"] is False
    many = _run(pairs, [{"mechanism": "ошибка_модели"}] * 3, tmp_path)
    assert "applied" in many.structure


def test_result_serializes(tmp_path):
    res = _run([(_P([1.0, 2.0]), _O("hit", 3.0))], [], tmp_path)
    d = res.to_dict()
    assert d["n_pairs"] == 1 and "mechanisms" in d
