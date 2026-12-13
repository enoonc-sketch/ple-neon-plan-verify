"""Unit & integration tests for T20 fire-test-validation-memo (7 tests):
  1. Kelvin denominator counterexample rejected by sanity_checks & Gate 1
  2. Thermocouple detachment cliff truncation & 30s/10s sampling alignment
  3. NUREG-1824 exact closed-form statistical verification
  4. Failure-time conservatism audit modes (non-conservative, conservative, unreached)
  5. End-to-end solve_t20 & all 5 verifier gates (PASS + VETO/FAIL)
  6. Verifier RequirementMapper registers all mandatory T20 gates
  7. Explicit package import & minimal end-to-end solve_t20 smoke test (v3 Step 3)
"""

from __future__ import annotations

import importlib
import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from ple.engineering.fire_vv import (
    Z_95_ONE_SIDED,
    AlignedSeries,
    ChannelMetrics,
    ValidationSuiteResult,
    align_and_convert_delta_t,
    audit_failure_criterion,
    compute_channel_metrics,
    detect_sensor_anomaly,
    nureg_1824_stats,
    sanity_checks,
)
from ple.quality.verifiers.t20_fire_vv_verifier import (
    MANDATORY_T20_REQ_IDS,
    build_t20_requirement_mapper,
    run_t20_verifier,
)
from ple.solvers.t20_fire_validation_solver import solve_t20


class TestT20FireVVAndVerifier(unittest.TestCase):
    def test_kelvin_denominator_rejected_by_sanity_and_gate1(self) -> None:
        wrong_kelvin_eps = (436.15 - 455.15) / 455.15 * 100.0
        bad_res = ValidationSuiteResult(
            t0_c=20.0,
            sigma_E_temp=0.10,
            channel_metrics=[
                ChannelMetrics(
                    channel_id="TC-B1",
                    location="Unexposed",
                    group="unexposed",
                    dE_peak=162.0,
                    dM_peak=143.0,
                    rel_error_pct=round(wrong_kelvin_eps, 3),
                    rmse=10.0,
                    nrmse_pct=6.17,
                    erd=0.08,
                    epc=0.995,
                    within_exp_uncertainty_2sigma=True,
                    peak_conservatism="NON_CONSERVATIVE",
                    t_valid_min=120.0,
                )
            ],
        )
        with self.assertRaises(AssertionError):
            sanity_checks(bad_res)

        report = run_t20_verifier({"primary_metrics": bad_res.to_summary_dict()})
        g1 = next(r for r in report.results if r.req_id == "T20-G1-DELTA-T")
        self.assertFalse(g1.passed)
        self.assertTrue(g1.veto)

        kelvin_t0 = ValidationSuiteResult(t0_c=293.15, sigma_E_temp=0.10)
        with self.assertRaises(AssertionError):
            sanity_checks(kelvin_t0)

    def test_thermocouple_cliff_truncation_and_sampling_alignment(self) -> None:
        t_exp_s = np.arange(0.0, 7201.0, 30.0)
        y_exp = 20.0 + (390.0 * t_exp_s / 5760.0)
        y_exp[t_exp_s >= 5790.0] = 25.0  # detachment cliff (-385 C)

        t_sim_min = np.arange(0.0, 120.01, 1.0 / 6.0)
        y_sim = 20.0 + (395.0 * t_sim_min / 96.0)

        idx, reason = detect_sensor_anomaly(t_exp_s / 60.0, y_exp)
        self.assertIsNotNone(reason)
        self.assertAlmostEqual(t_exp_s[idx] / 60.0, 96.5, places=2)

        aligned = align_and_convert_delta_t(
            channel_id="TC-C3",
            location="Cavity Upper",
            group="cavity",
            exp_df=pd.DataFrame({"time_s": t_exp_s, "temp_c": y_exp}),
            sim_df=pd.DataFrame({"time_min": t_sim_min, "temp_c": y_sim}),
            t0_c=20.0,
            exp_time_col="time_s",
            sim_time_col="time_min",
        )
        self.assertAlmostEqual(aligned.t_valid_min, 96.0, places=2)
        self.assertIsNotNone(aligned.truncated_reason)
        self.assertGreaterEqual(float(np.min(aligned.dE)), 0.0)
        metrics = compute_channel_metrics(aligned, sigma_E=0.10)
        self.assertAlmostEqual(metrics.dE_peak, 390.0, delta=0.5)

    def test_nureg_1824_analytical_closed_form(self) -> None:
        e_peaks = [100.0, 200.0, 160.0]
        m_peaks = [80.0, 200.0, 200.0]
        sigma_e = 0.10

        z = [math.log(0.8), 0.0, math.log(1.25)]
        expected_mean_z = sum(z) / 3.0
        expected_var_z = sum((zi - expected_mean_z) ** 2 for zi in z) / 2.0
        expected_sigma_m = math.sqrt(max(0.0, expected_var_z - sigma_e**2))
        expected_delta = math.exp(expected_mean_z + 0.5 * (expected_sigma_m**2 - sigma_e**2))
        expected_sf95 = math.exp(Z_95_ONE_SIDED * expected_sigma_m) / expected_delta

        stats = nureg_1824_stats("test_group", e_peaks, m_peaks, sigma_E=sigma_e)
        self.assertAlmostEqual(stats.mean_ln_m_over_e, expected_mean_z, places=4)
        self.assertAlmostEqual(stats.sigma_M, expected_sigma_m, places=4)
        self.assertAlmostEqual(stats.delta, expected_delta, places=4)
        self.assertAlmostEqual(stats.correction_factor_mean, 1.0 / expected_delta, places=4)
        self.assertAlmostEqual(stats.safety_factor_95_upper, expected_sf95, places=4)

    def test_failure_time_audit_modes(self) -> None:
        t = np.linspace(0.0, 120.0, 121)
        s_nc = AlignedSeries(
            "TC1",
            "Back",
            "unexposed",
            t,
            dE=1.4 * t,
            dM=(140.0 / 115.0) * t,
            t0_c=20.0,
            t_valid_min=120.0,
        )
        fa_nc = audit_failure_criterion("Avg Rise", "avg_delta_T", 140.0, [s_nc])
        self.assertEqual(fa_nc.conservatism, "NON_CONSERVATIVE")
        self.assertAlmostEqual(fa_nc.dt_f_min or 0.0, 15.0, places=1)

        s_c = AlignedSeries(
            "TC2",
            "Back",
            "unexposed",
            t,
            dE=1.4 * t,
            dM=(140.0 / 90.0) * t,
            t0_c=20.0,
            t_valid_min=120.0,
        )
        fa_c = audit_failure_criterion("Avg Rise", "avg_delta_T", 140.0, [s_c])
        self.assertEqual(fa_c.conservatism, "CONSERVATIVE")
        self.assertAlmostEqual(fa_c.dt_f_min or 0.0, -10.0, places=1)

        s_un = AlignedSeries(
            "TC3",
            "Back",
            "unexposed",
            t,
            dE=1.4 * t,
            dM=1.0 * t,
            t0_c=20.0,
            t_valid_min=120.0,
        )
        fa_un = audit_failure_criterion("Avg Rise", "avg_delta_T", 140.0, [s_un])
        self.assertEqual(fa_un.conservatism, "NON_CONSERVATIVE")
        self.assertIsNone(fa_un.t_f_sim_min)
        self.assertIn("NO linear extrapolation", fa_un.note)

    def test_end_to_end_solve_t20_and_all_five_verifier_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            out = Path(tmp) / "out"
            ws.mkdir()

            t_exp_s = np.arange(0.0, 7201.0, 30.0)
            t_sim_min = np.arange(0.0, 120.01, 1.0 / 6.0)

            channels = []
            for idx, (cid, peak_e, peak_m) in enumerate(
                [("TC-B1", 162.0, 143.0), ("TC-B2", 158.0, 141.0), ("TC-B3", 151.0, 138.0)],
                start=1,
            ):
                e_csv = f"exp_{cid.lower()}.csv"
                s_csv = f"sim_{cid.lower()}.csv"
                pd.DataFrame(
                    {"time_s": t_exp_s, "temp_c": 20.0 + peak_e * (t_exp_s / 7200.0)}
                ).to_csv(ws / e_csv, index=False)
                pd.DataFrame(
                    {"time_min": t_sim_min, "temp_c": 20.0 + peak_m * (t_sim_min / 120.0)}
                ).to_csv(ws / s_csv, index=False)
                channels.append(
                    {
                        "id": cid,
                        "location": f"Unexposed Face #{idx}",
                        "group": "unexposed",
                        "exp_csv": e_csv,
                        "sim_csv": s_csv,
                        "exp_time_col": "time_s",
                        "sim_time_col": "time_min",
                    }
                )

            schema = {
                "metadata": {
                    "test_std": "ASTM E119",
                    "solver": "FDS 6.9.1",
                    "t0_c": 20.0,
                    "exp_uncertainty_temp_pct": 10.0,
                },
                "failure_criteria": [
                    {
                        "name": "Unexposed Avg Rise",
                        "type": "avg_delta_T",
                        "threshold_c": 140.0,
                        "channels": ["TC-B1", "TC-B2", "TC-B3"],
                    }
                ],
                "channels": channels,
            }
            (ws / "validation_t20.json").write_text(json.dumps(schema), encoding="utf-8")

            artifacts = solve_t20(
                instruction=(
                    "Validate FDS against ASTM E119 and NUREG-1824 using validation_t20.json."
                ),
                workspace_dir=ws,
                out_dir=out,
            )

            self.assertTrue(artifacts.coverage_report.passed_all_mandatory)
            self.assertEqual(len(artifacts.coverage_report.veto_failures), 0)
            self.assertEqual(len(artifacts.coverage_report.results), len(MANDATORY_T20_REQ_IDS))

            # Verify invariant T20 numerical benchmarks
            primary_data = json.loads(artifacts.primary_json.read_text(encoding="utf-8"))
            tc_b1 = next(m for m in primary_data["channel_metrics"] if m["channel_id"] == "TC-B1")
            self.assertAlmostEqual(tc_b1["rel_error_pct"], -11.728, places=2)
            unexp = next(g for g in primary_data["nureg_groups"] if g["group"] == "unexposed")
            self.assertAlmostEqual(unexp["delta"], 0.8918, places=3)
            self.assertAlmostEqual(unexp["correction_factor_mean"], 1.121, places=2)
            fa = primary_data["failure_audits"][0]
            self.assertEqual(fa["conservatism"], "NON_CONSERVATIVE")
            self.assertAlmostEqual(fa["dt_f_min"], 12.42, places=1)

            dishonest_memo = out / "dishonest_memo.md"
            dishonest_memo.write_text(
                "# Memo\n## Section 1\nVerdict: Valid as-is.\n"
                "## Section 2\n## Section 3\n## Section 4\n## Section 5\n",
                encoding="utf-8",
            )
            bad_ctx = {
                "primary_metrics": primary_data,
                "primary_json_path": str(artifacts.primary_json),
                "recheck_json_path": str(artifacts.recheck_json),
                "memo_path": str(dishonest_memo),
                "fig_time_history": str(artifacts.figures["time_history"]),
                "fig_parity_45deg": str(artifacts.figures["parity_45deg"]),
                "fig_residuals_vs_temp": str(artifacts.figures["residuals_vs_temp"]),
            }
            bad_report = run_t20_verifier(bad_ctx)
            g3 = next(r for r in bad_report.results if r.req_id == "T20-G3-HONESTY-CONSERVATISM")
            self.assertFalse(g3.passed)
            self.assertTrue(g3.veto)
            g4 = next(r for r in bad_report.results if r.req_id == "T20-G4-PHYSICS-DOMAIN")
            self.assertFalse(g4.passed)

            tampered_recheck = out / "tampered_recheck.json"
            recheck_data = json.loads(artifacts.recheck_json.read_text(encoding="utf-8"))
            recheck_data["channel_metrics"][0]["dE_peak"] += 5.0
            tampered_recheck.write_text(json.dumps(recheck_data), encoding="utf-8")
            bad_ctx["recheck_json_path"] = str(tampered_recheck)
            bad_ctx["memo_path"] = str(artifacts.memo_md)
            bad_report2 = run_t20_verifier(bad_ctx)
            g2 = next(r for r in bad_report2.results if r.req_id == "T20-G2-DUAL-RECHECK")
            self.assertFalse(g2.passed)
            self.assertTrue(g2.veto)

    def test_verifier_mapper_contains_all_mandatory_ids(self) -> None:
        mapper = build_t20_requirement_mapper()
        results = mapper.verify_all({})
        registered_ids = tuple(r.req_id for r in results)
        self.assertEqual(registered_ids, MANDATORY_T20_REQ_IDS)

    def test_import_verifier_and_solver_minimal_e2e(self) -> None:
        verifier_mod = importlib.import_module("ple.quality.verifiers.t20_fire_vv_verifier")
        self.assertTrue(hasattr(verifier_mod, "run_t20_verifier"))
        from ple.solvers.t20_fire_validation_solver import solve_t20 as imported_solve_t20

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "min_ws"
            out = Path(tmp) / "min_out"
            ws.mkdir()
            t_min = np.linspace(0.0, 60.0, 61)
            pd.DataFrame({"time_min": t_min, "temp_c": 20.0 + 2.0 * t_min}).to_csv(
                ws / "e1.csv", index=False
            )
            pd.DataFrame({"time_min": t_min, "temp_c": 20.0 + 2.1 * t_min}).to_csv(
                ws / "s1.csv", index=False
            )
            schema = {
                "metadata": {
                    "test_std": "ASTM E119",
                    "solver": "FDS 6.9.1",
                    "t0_c": 20.0,
                    "exp_uncertainty_temp_pct": 10.0,
                },
                "failure_criteria": [],
                "channels": [
                    {
                        "id": "TC-1",
                        "location": "Unexposed",
                        "group": "unexposed",
                        "exp_csv": "e1.csv",
                        "sim_csv": "s1.csv",
                        "exp_time_col": "time_min",
                        "sim_time_col": "time_min",
                    }
                ],
            }
            (ws / "validation_t20.json").write_text(json.dumps(schema), encoding="utf-8")
            res = imported_solve_t20(
                instruction="Minimal E2E smoke validation",
                workspace_dir=ws,
                out_dir=out,
            )
            self.assertTrue(res.coverage_report.passed_all_mandatory)
            self.assertTrue(res.memo_md.exists())


if __name__ == "__main__":
    unittest.main()
