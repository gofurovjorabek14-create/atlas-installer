# -*- coding: utf-8 -*-
"""Документы для кредитного комитета: .docx и книга .xlsx."""
import zipfile
from pathlib import Path

import pytest

from iki.mfi.pipeline import PortfolioReport
from iki.mfi.report import write_both, write_docx, write_xlsx


def _full() -> PortfolioReport:
    r = PortfolioReport(ok=True, stopped_at="done", reason="разобрано")
    r.join = {"n_loans": 900, "n_payments": 7200, "match_rate": 0.98,
              "orphan_payments": 3, "truncated": False}
    r.coverage = {"readable_share": 0.82,
                  "per_feature": {"split_ratio": 0.8, "pay_hour_entropy": 0.05},
                  "note": "признаки почти не читаются: pay_hour_entropy"}
    r.vintages = {"cohorts": ["2024-01", "2024-02"],
                  "warnings": ["когорта 2024-03: 12 договоров — не публикуется"],
                  "points": [{"cohort": "2024-01", "age_months": 3,
                              "n_loans": 400, "n_bad": 40, "bad_rate": 0.1},
                             {"cohort": "2024-02", "age_months": 3,
                              "n_loans": 300, "n_bad": 45, "bad_rate": 0.15}]}
    r.scoring = {"n_train": 630, "features": ["dsti", "district"],
                 "gini_holdout": 0.42, "ece_holdout": 0.021,
                 "iv": {"dsti": 0.35, "district": 0.08}}
    r.cluster = {"sigma2": 0.61, "icc": 0.156, "converged": True,
                 "n_communities": 24,
                 "limits": [{"community": "C7", "size": 42,
                             "current_exposure": 5.0e8, "limit": 2.0e8,
                             "breach": True, "joint_default_pd": 0.4},
                            {"community": "C1", "size": 12,
                             "current_exposure": 1.0e7, "limit": 9.0e7,
                             "breach": False, "joint_default_pd": 0.2}]}
    r.liquidity = {"n_points": 6, "n_gaps": 1,
                   "first_gap": {"branch": "Фергана", "period": 2,
                                 "balance_p05": -1.2e7}}
    r.stress = [{"scenario": "базовый", "first_gap_period": None,
                 "first_gap_branch": None, "n_gaps": 0,
                 "worst_balance": 4.0e7, "survives": True},
                {"scenario": "падение переводов 35%", "first_gap_period": 2,
                 "first_gap_branch": "Фергана", "n_gaps": 3,
                 "worst_balance": -2.0e7, "survives": False}]
    r.calibration = {"accepted": True}
    r.warnings = ["платежей без договора: 3 — журнал выдач неполон"]
    r.forecast_id = "fc-abc123"
    return r


def _stopped() -> PortfolioReport:
    r = PortfolioReport(ok=False, stopped_at="scoring",
                        reason="договоров с известным исходом 120 < 300")
    r.join = {"n_loans": 120, "n_payments": 900, "match_rate": 0.9,
              "orphan_payments": 0, "truncated": True}
    return r


def _docx_text(path: str) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read("word/document.xml").decode("utf-8")


# --- docx -----------------------------------------------------------------
def test_docx_is_valid_zip(tmp_path):
    p = write_docx(_full(), str(tmp_path / "r.docx"))
    assert Path(p).exists()
    with zipfile.ZipFile(p) as z:
        assert "word/document.xml" in z.namelist()


def test_docx_contains_key_numbers(tmp_path):
    text = _docx_text(write_docx(_full(), str(tmp_path / "r.docx")))
    assert "900" in text                      # договоров
    assert "0.420" in text or "0.42" in text  # Gini
    assert "Фергана" in text                  # точка разрыва


def test_docx_reports_breached_limits(tmp_path):
    text = _docx_text(write_docx(_full(), str(tmp_path / "r.docx")))
    assert "C7" in text
    assert "оncentr" in text or "онцентрац" in text


def test_docx_lists_what_was_not_computed(tmp_path):
    r = _full()
    r.cluster = {"note": "граф связей не передан — кластерный риск не считался"}
    r.liquidity = {"note": "остатки по точкам не переданы"}
    r.calibration = {}
    text = _docx_text(write_docx(r, str(tmp_path / "r.docx")))
    assert "не посчитано" in text.lower()
    assert "граф связей" in text
    assert "остатки по точкам" in text


def test_docx_of_stopped_run_states_it(tmp_path):
    """Остановленный разбор даёт документ ОБ ОСТАНОВКЕ, а не пустой отчёт."""
    text = _docx_text(write_docx(_stopped(), str(tmp_path / "r.docx")))
    assert "не выполнен" in text
    assert "scoring" in text
    assert "Выводов по" in text


def test_docx_warns_about_truncation(tmp_path):
    text = _docx_text(write_docx(_stopped(), str(tmp_path / "r.docx")))
    assert "ЧАСТИ данных" in text


def test_docx_mentions_forecast_traceability(tmp_path):
    text = _docx_text(write_docx(_full(), str(tmp_path / "r.docx")))
    assert "fc-abc123" in text
    assert "сверен с фактом" in text


def test_docx_takes_client_and_period(tmp_path):
    text = _docx_text(write_docx(_full(), str(tmp_path / "r.docx"),
                                 client="МФО Ренессанс", period="2025 год"))
    assert "Ренессанс" in text and "2025 год" in text


def test_docx_flags_unconverged_cluster(tmp_path):
    r = _full()
    r.cluster = {**r.cluster, "converged": False}
    text = _docx_text(write_docx(r, str(tmp_path / "r.docx")))
    assert "не сошлась" in text


# --- xlsx -----------------------------------------------------------------
def test_xlsx_is_valid_book(tmp_path):
    p = write_xlsx(_full(), str(tmp_path / "r.xlsx"))
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
    assert any(n.startswith("xl/worksheets/") for n in names)


def test_xlsx_has_expected_sheets(tmp_path):
    p = write_xlsx(_full(), str(tmp_path / "r.xlsx"))
    with zipfile.ZipFile(p) as z:
        wb = z.read("xl/workbook.xml").decode("utf-8")
    for sheet in ("Сводка", "Винтажи", "Признаки", "Концентрация"):
        assert sheet in wb


def test_xlsx_keeps_numbers_as_numbers(tmp_path):
    """Число остаётся числом: комитет пересчитает, а не перепечатает."""
    p = write_xlsx(_full(), str(tmp_path / "r.xlsx"))
    with zipfile.ZipFile(p) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<v>900</v>" in sheet or "<v>900.0</v>" in sheet


def test_xlsx_of_stopped_run_still_written(tmp_path):
    p = write_xlsx(_stopped(), str(tmp_path / "r.xlsx"))
    assert Path(p).exists()


def test_xlsx_includes_caveats_sheet(tmp_path):
    r = _full()
    r.calibration = {}
    p = write_xlsx(r, str(tmp_path / "r.xlsx"))
    with zipfile.ZipFile(p) as z:
        wb = z.read("xl/workbook.xml").decode("utf-8")
    assert "Оговорки" in wb


# --- оба -------------------------------------------------------------------
def test_write_both_creates_two_files(tmp_path):
    out = write_both(_full(), str(tmp_path / "out"), client="Тест")
    assert Path(out["docx"]).exists() and Path(out["xlsx"]).exists()
