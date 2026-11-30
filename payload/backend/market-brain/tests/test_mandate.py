# -*- coding: utf-8 -*-
"""Мандат: политики, обход с цепочкой, директивы, шлюз только на чтение."""
import time

import pytest

from iki.mandate import (Directive, InvalidDirective, MandatePolicy,
                         OverrideLedger, OverrideRecord, PROFILES, Verdict,
                         Watermark, WatermarkStore, WriteAttemptBlocked,
                         assert_read_only, check, divergence_report, escalate,
                         from_action, incremental_query, pull, request_override)

SECRET = "board-secret"
FUTURE = time.time() + 90 * 86400


def _policy(action=Verdict.REQUIRE_OVERRIDE, quorum=1, signed=True, **kw):
    p = MandatePolicy(policy_id="P1", scope="credit_limit",
                      threshold={"dsti": 0.5}, action=action,
                      override_roles=("cro", "board"), quorum=quorum,
                      signed_by=("board",), expires_at=FUTURE, **kw)
    return p.sign(SECRET) if signed else p


# --- политики -------------------------------------------------------------
def test_policy_must_be_dated():
    with pytest.raises(ValueError):
        MandatePolicy("P", "credit_limit", {"dsti": 0.5},
                      Verdict.ADVISORY, expires_at=0.0)


def test_unknown_scope_rejected():
    with pytest.raises(ValueError):
        MandatePolicy("P", "world_domination", {"x": 1.0}, Verdict.ADVISORY,
                      expires_at=FUTURE)


def test_unsigned_policy_never_activates():
    """Политика без подписи органа управления не действует и это видно."""
    res = check({"dsti": 0.9}, [_policy(signed=False)], secret=SECRET)
    assert res.verdict == Verdict.CLEAR
    assert res.inactive == ["P1"]


def test_expired_policy_does_not_fire():
    p = MandatePolicy("P1", "credit_limit", {"dsti": 0.5},
                      Verdict.HARD_BLOCK, signed_by=("board",),
                      expires_at=time.time() - 10).sign(SECRET)
    assert check({"dsti": 0.9}, [p], secret=SECRET).verdict == Verdict.CLEAR


def test_tampered_policy_fails_verification():
    p = _policy()
    tampered = MandatePolicy(**{**p.to_dict(), "action": Verdict.ADVISORY,
                                "threshold": {"dsti": 0.99},
                                "override_roles": tuple(p.override_roles),
                                "signed_by": tuple(p.signed_by)})
    assert tampered.verify(SECRET) is False


def test_policy_fires_on_breach():
    res = check({"dsti": 0.7}, [_policy()], secret=SECRET)
    assert res.verdict == Verdict.REQUIRE_OVERRIDE and res.blocks
    assert res.fired == ["P1"]


def test_min_prefixed_metric_breaches_downward():
    p = MandatePolicy("P2", "liquidity", {"min_coverage": 1.2},
                      Verdict.HARD_BLOCK, signed_by=("board",),
                      expires_at=FUTURE).sign(SECRET)
    assert check({"min_coverage": 0.9}, [p], secret=SECRET).verdict == Verdict.HARD_BLOCK
    assert check({"min_coverage": 1.5}, [p], secret=SECRET).verdict == Verdict.CLEAR


def test_strictest_verdict_wins():
    soft = MandatePolicy("S", "credit_limit", {"dsti": 0.4}, Verdict.ADVISORY,
                         signed_by=("board",), expires_at=FUTURE).sign(SECRET)
    res = check({"dsti": 0.9}, [soft, _policy(action=Verdict.HARD_BLOCK)],
                secret=SECRET)
    assert res.verdict == Verdict.HARD_BLOCK


# --- обход ----------------------------------------------------------------
_REASON = "Клиент рефинансирует заём в другой МФО, справка приложена, риск снижен"


def _ok_totp(_user, code):
    return code == "123456"


def test_override_requires_configured_second_factor(tmp_path):
    r = request_override(decision_id="D1", policy=_policy(), requester="u1",
                         role="cro", reason=_REASON,
                         ledger=OverrideLedger(tmp_path))
    assert r.granted is False and "второй фактор не настроен" in r.reason


def test_override_requires_role():
    r = request_override(decision_id="D1", policy=_policy(), requester="u1",
                         role="analyst", reason=_REASON, totp_code="123456",
                         verify_totp=_ok_totp)
    assert r.granted is False and "роль" in r.reason


def test_override_requires_meaningful_reason(tmp_path):
    r = request_override(decision_id="D1", policy=_policy(), requester="u1",
                         role="cro", reason="ок", totp_code="123456",
                         verify_totp=_ok_totp, ledger=OverrideLedger(tmp_path))
    assert r.granted is False and "содержательной" in r.reason


def test_override_is_always_possible_and_always_recorded(tmp_path):
    led = OverrideLedger(tmp_path)
    r = request_override(decision_id="D1", policy=_policy(), requester="cro1",
                         role="cro", reason=_REASON, totp_code="123456",
                         verify_totp=_ok_totp, ledger=led)
    assert r.granted is True
    assert len(led.all()) == 1
    ok, why = led.verify_chain()
    assert ok, why


def test_quorum_holds_until_enough_signatures(tmp_path):
    led = OverrideLedger(tmp_path)
    r = request_override(decision_id="D1", policy=_policy(quorum=2),
                         requester="cro1", role="cro", reason=_REASON,
                         totp_code="123456", verify_totp=_ok_totp, ledger=led)
    assert r.pending is True and r.need_more == 1
    assert led.all() == []
    r2 = request_override(decision_id="D1", policy=_policy(quorum=2),
                          requester="board1", role="board", reason=_REASON,
                          totp_code="123456", verify_totp=_ok_totp, ledger=led,
                          existing_signatures=("cro1",))
    assert r2.granted is True and len(led.all()) == 1


def test_tampered_ledger_line_is_detected(tmp_path):
    led = OverrideLedger(tmp_path)
    for i in range(3):
        request_override(decision_id="D%d" % i, policy=_policy(),
                         requester="cro1", role="cro", reason=_REASON,
                         totp_code="123456", verify_totp=_ok_totp, ledger=led)
    p = tmp_path / "overrides.ndjson"
    text = p.read_text(encoding="utf-8").replace("D1", "D9", 1)
    p.write_text(text, encoding="utf-8")
    ok, why = led.verify_chain()
    assert ok is False and "изменено" in why


def test_chain_without_anchor_proves_integrity_not_age(tmp_path):
    led = OverrideLedger(tmp_path)
    request_override(decision_id="D1", policy=_policy(), requester="cro1",
                     role="cro", reason=_REASON, totp_code="123456",
                     verify_totp=_ok_totp, ledger=led)
    assert led.verify_chain()[0] is True
    assert led.anchored() is False


def test_divergence_report_separates_unknown(tmp_path):
    led = OverrideLedger(tmp_path)
    for i in range(3):
        request_override(decision_id="D%d" % i, policy=_policy(),
                         requester="cro1", role="cro", reason=_REASON,
                         totp_code="123456", verify_totp=_ok_totp, ledger=led)
    rep = divergence_report(led, {"D0": True, "D1": False})
    assert rep["human_right"] == 1 and rep["model_right"] == 1
    assert rep["unknown"] == 1


# --- директивы ------------------------------------------------------------
def _directive(**kw):
    base = dict(directive_id="DIR1", verdict=Verdict.REQUIRE_OVERRIDE,
                headline="Сузить лимит по сегменту переводов на 20%",
                because=("поток переводов упал на 18%", "DPD30 растёт третий месяц"),
                window_days=14, owner_role="head_of_risk", metric="cost_of_risk",
                expected_lo=-0.04, expected_hi=-0.01,
                cost_of_inaction_lo=120.0, cost_of_inaction_hi=340.0,
                forecast_id="F-777", created_at=1000.0)
    base.update(kw)
    return Directive(**base)


def test_directive_without_forecast_is_refused():
    with pytest.raises(InvalidDirective):
        _directive(forecast_id="")


def test_directive_expectation_must_be_interval():
    with pytest.raises(InvalidDirective):
        _directive(expected_lo=-0.02, expected_hi=-0.02)


def test_directive_requires_cost_of_inaction():
    with pytest.raises(InvalidDirective):
        _directive(cost_of_inaction_lo=0.0, cost_of_inaction_hi=0.0)


def test_directive_serializes_with_intervals():
    d = _directive().to_dict()
    assert d["expected"] == [-0.04, -0.01]
    assert d["cost_of_inaction"] == [120.0, 340.0]


def test_escalation_after_window():
    d = _directive()
    assert escalate(d, now=1000.0) is None
    esc = escalate(d, now=1000.0 + 15 * 86400)
    assert esc is not None and esc.to_role == "cro"


def test_from_action_builds_checkable_directive():
    class _A:
        title = "Поднять требования к подтверждению дохода в сегменте переводов"
    res = check({"dsti": 0.7}, [_policy()], secret=SECRET)
    d = from_action(_A(), directive_id="DIR2", forecast_id="F-1", check=res,
                    metric="dsti", expected=(0.45, 0.5),
                    cost_of_inaction=(50.0, 90.0), owner_role="head_of_credit",
                    now=1000.0)
    assert d.forecast_id == "F-1" and len(d.because) >= 2
    assert d.verdict == Verdict.REQUIRE_OVERRIDE


# --- шлюз -----------------------------------------------------------------
def test_write_statements_blocked():
    for sql in ("UPDATE loans SET x=1", "DELETE FROM loans",
                "SELECT 1; DROP TABLE loans", "INSERT INTO loans VALUES (1)"):
        with pytest.raises(WriteAttemptBlocked):
            assert_read_only(sql)


def test_select_allowed():
    assert assert_read_only("SELECT * FROM loans WHERE id > 1")


def test_incremental_query_is_read_only_and_bounded():
    sql = incremental_query(PROFILES["abs_generic"],
                            Watermark("b1", "updated_at"))
    assert sql.startswith("SELECT") and "LIMIT" in sql


def test_bad_watermark_column_rejected():
    with pytest.raises(ValueError):
        Watermark("b1", "; DROP TABLE loans")


def test_pull_maps_fields_and_drops_unknown():
    rows = [{"contract_no": "L1", "amount": 100, "secret_passport": "AA123",
             "updated_at": 5}]
    res = pull(PROFILES["abs_generic"], Watermark("b1", "updated_at"),
               lambda _sql: rows, now=1.0)
    assert res.rows[0]["loan_id"] == "L1"
    assert "secret_passport" not in res.rows[0]
    assert res.watermark.last_value == 5


def test_truncation_is_loud():
    """Обрезка порции обязана быть видна, иначе разбор идёт по огрызку."""
    rows = [{"contract_no": "L%d" % i, "updated_at": i} for i in range(5)]
    res = pull(PROFILES["abs_generic"], Watermark("b1", "updated_at"),
               lambda _sql: rows, limit=5, now=1.0)
    assert res.truncated is True and "предел" in res.note


def test_watermark_persists(tmp_path):
    s = WatermarkStore(root=tmp_path)
    s.save(Watermark("b1", "updated_at", 42, 1.0, 10))
    back = s.load("b1")
    assert back.last_value == 42 and back.rows_total == 10
