"""Unit Tests for Unified Critic (>=40 defect samples) & T27 Wind Diaphragm Solver."""

from __future__ import annotations

import unittest

from ple.engineering.wind_diaphragm import (
    WindDiaphragmVerifier,
    WindTaskInput,
    compute_directional_line_load,
    distribute_load_cases,
)
from ple.quality.critic import build_default_critic, measure_precision_recall


def _sample_t27_input() -> WindTaskInput:
    return WindTaskInput.from_dict({
        "code": {
            "asce7_edition": "7-16",
            "procedure": "Directional_Ch27",
            "output_basis": "both_LRFD_and_ASD",
        },
        "site": {
            "risk_cat": "II",
            "v_mph": 115.0,
            "exposure": "C",
            "kzt": 1.0,
            "kd": 0.85,
            "ke": 1.0,
            "G": 0.85,
            "enclosure": "Enclosed",
        },
        "geometry": {
            "len_x_m": 45.0,
            "wid_y_m": 24.0,
            "eave_h_m": 7.5,
            "ridge_h_m": 7.5,
            "parapet_h_m": 1.2,
            "roof_slope_deg": 0.0,
        },
        "diaphragm": {"type": "Flexible", "check_envelope": True, "include_torsion_cases": True},
        "shear_walls": [
            {"id": "SW-W1", "dir": "Y", "x_m": 0.0, "y_range_m": [0.0, 24.0], "wall_len_m": 18.0, "rel_k": 1.0},
            {"id": "SW-E1", "dir": "Y", "x_m": 45.0, "y_range_m": [0.0, 24.0], "wall_len_m": 18.0, "rel_k": 1.0},
            {"id": "SW-S1", "dir": "X", "y_m": 0.0, "x_range_m": [0.0, 45.0], "wall_len_m": 30.0, "rel_k": 1.5},
            {"id": "SW-N1", "dir": "X", "y_m": 24.0, "x_range_m": [0.0, 45.0], "wall_len_m": 30.0, "rel_k": 1.5},
        ],
    })


class TestCriticAndWind(unittest.TestCase):
    def test_critic_full_bank_has_at_least_40_defects_and_perfect_pr(self) -> None:
        rep = measure_precision_recall()
        self.assertGreaterEqual(rep.defect_total, 40)
        self.assertEqual(rep.total, 52)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (44, 0, 0, 8))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_critic_t27_subset_preserved_10_samples_perfect_pr(self) -> None:
        rep = measure_precision_recall(source_filter="T27")
        self.assertEqual(rep.total, 10)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (9, 0, 0, 1))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_critic_t24_subset_preserved_8_samples_perfect_pr(self) -> None:
        rep = measure_precision_recall(source_filter="T24")
        self.assertEqual(rep.total, 8)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (7, 0, 0, 1))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_critic_t25_detector_registered_and_perfect_pr(self) -> None:
        critic = build_default_critic()
        self.assertIn("t25_detector", critic.detectors)
        rep = measure_precision_recall(critic=critic, source_filter="T25")
        self.assertEqual(rep.total, 10)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (8, 0, 0, 2))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_critic_t29_four_rules_and_controls_perfect_pr(self) -> None:
        critic = build_default_critic()
        self.assertIn("t29_detector", critic.detectors)
        rep = measure_precision_recall(critic=critic, source_filter="T29")
        self.assertEqual(rep.total, 6)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (4, 0, 0, 2))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_wind_solver_directional_dual_integral_and_parapet(self) -> None:
        task = _sample_t27_input()
        load_y = compute_directional_line_load(task, "Y")
        load_x = compute_directional_line_load(task, "X")
        self.assertLess(load_y.w_windward_dual_diff, 1e-6)
        self.assertGreater(load_y.w_parapet_lrfd, 0.0)
        self.assertNotAlmostEqual(load_y.w_final.lrfd, load_x.w_final.lrfd, places=2)
        self.assertAlmostEqual(load_y.w_final.asd / load_y.w_final.lrfd, 0.6, places=6)

    def test_wind_solver_negative_torsion_never_reduces_direct_shear(self) -> None:
        task = _sample_t27_input()
        load_y = compute_directional_line_load(task, "Y")
        load_x = compute_directional_line_load(task, "X")
        wall_cases, _, _ = distribute_load_cases(task, load_x, load_y)
        for rec in wall_cases:
            self.assertGreaterEqual(rec.v_torsion_added_lrfd_kn, 0.0)
            self.assertGreaterEqual(rec.v_total.lrfd, rec.v_direct_lrfd_kn - 1e-9)

    def test_wind_verifier_all_10_check_families_registered_and_pass(self) -> None:
        task = _sample_t27_input()
        load_y = compute_directional_line_load(task, "Y")
        load_x = compute_directional_line_load(task, "X")
        wall_cases, _, collectors = distribute_load_cases(task, load_x, load_y)
        records = WindDiaphragmVerifier.verify_all(task, load_x, load_y, wall_cases, collectors)
        complete, missing = WindDiaphragmVerifier.check_registry_completeness(records)
        self.assertTrue(complete, f"Missing check families: {missing}")
        self.assertTrue(all(r.passed for r in records))


if __name__ == "__main__":
    unittest.main()
