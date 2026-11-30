# -*- coding: utf-8 -*-
"""Доменный слой микрофинансовой организации. Флаг ``IKI_MFI``.

Припаян: ядро о пакете не знает. Закрывает блокеры Б1–Б4, найденные при
разборе платформы под задачу МФО.
"""
from .schema import (LoanRecord, PaymentRecord, MissingSalt, detect_fields,
                     pseudonymize, parse_date, parse_number, to_loan,
                     to_payment, check_completeness, FIELD_SYNONYMS)
from .join import JoinResult, join_journals, join_files, read_paged, granted_pair
from .vintage import (BUCKETS, bucket_of, VintagePoint, VintageCurves,
                      build_vintages, RollRate, build_rollrate,
                      snapshots_from_loans)
from .behavior import Behavior, compute, compute_all, CoverageReport, coverage
from .dimensions import (GEO_LEVELS, split_geo, LevelChoice, choose_level,
                         add_geo_columns, ReviewFlag, review_flags,
                         expected_rate_by_mix)
from .chain import LedgerChain, ChainStatus, protect, canonical
from .calibrate import (Calibration, calibrate_product, calibrate_all,
                        time_split, observed_default_rate)
from .backtest import (BacktestPoint, BacktestReport, run_backtest,
                       as_of_slice, realized_rate, naive_baseline_mae)
from .scorecard import (Scorecard, FeatureBinning, bin_feature, train,
                        calibrate_platt, gini, ece, with_reject_inference,
                        conformal_interval)
from .cluster import (FrailtyModel, fit_frailty, ConcentrationLimit,
                      concentration_limits, build_community_map)
from .liquidity import (CashPoint, CashForecast, forecast_cash, branch_flows,
                        StressResult, run_stress, SCENARIOS)
from .pipeline import PortfolioReport, analyse_portfolio
from .export import (ExportManifest, collect as export_collect, export_zip,
                     verify_zip, restore, VerifyResult)
from .report import write_docx, write_xlsx, write_both
from .challenger import (Challenger, train_challenger, Verdict as ChallengerVerdict,
                         evaluate_challenger, compare as compare_challenger)
from .decisions import (Finding, find as find_findings, DecisionSet,
                        issue as issue_directives)

__all__ = ["LoanRecord", "PaymentRecord", "MissingSalt", "detect_fields",
           "pseudonymize", "parse_date", "parse_number", "to_loan", "to_payment",
           "check_completeness", "FIELD_SYNONYMS", "JoinResult",
           "join_journals", "join_files", "read_paged", "granted_pair",
           "BUCKETS", "bucket_of", "VintagePoint", "VintageCurves",
           "build_vintages", "RollRate", "build_rollrate",
           "snapshots_from_loans", "Behavior", "compute", "compute_all",
           "CoverageReport", "coverage", "GEO_LEVELS", "split_geo",
           "LevelChoice", "choose_level", "add_geo_columns", "ReviewFlag",
           "review_flags", "expected_rate_by_mix", "LedgerChain",
           "ChainStatus", "protect", "canonical", "Calibration",
           "calibrate_product", "calibrate_all", "time_split",
           "observed_default_rate", "BacktestPoint", "BacktestReport",
           "run_backtest", "as_of_slice", "realized_rate",
           "naive_baseline_mae", "Scorecard", "FeatureBinning", "bin_feature",
           "train", "calibrate_platt", "gini", "ece", "with_reject_inference",
           "conformal_interval", "FrailtyModel", "fit_frailty",
           "ConcentrationLimit", "concentration_limits", "build_community_map",
           "CashPoint", "CashForecast", "forecast_cash", "branch_flows",
           "StressResult", "run_stress", "SCENARIOS", "PortfolioReport",
           "analyse_portfolio", "ExportManifest", "export_collect",
           "export_zip", "verify_zip", "restore", "VerifyResult",
           "write_docx", "write_xlsx", "write_both", "Challenger",
           "train_challenger", "ChallengerVerdict", "evaluate_challenger",
           "compare_challenger", "Finding", "find_findings", "DecisionSet",
           "issue_directives"]
