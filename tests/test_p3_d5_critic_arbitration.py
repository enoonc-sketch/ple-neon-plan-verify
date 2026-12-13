"""Tests for P3-D5: Critic five-dimension checklist, multi-path rules,
and redesigned calculation arbitration semantics.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.quality.arbitration import (  # noqa: E402
    arbitrate_calculations,
    finalize_gate,
)
from ple.quality.critic import (  # noqa: E402
    CLEAN_SAMPLE_DIMENSIONS,
    CRITIC_DIMENSIONS,
    FLAG_DIMENSIONS,
    build_default_critic,
    dimension_for_flag,
    dimension_for_sample,
    inspect_by_dimension,
    sample_dimension_coverage,
)
from ple.quality.critic_samples import ALL_CRITIC_SAMPLES  # noqa: E402
from ple.quality.multipath import (  # noqa: E402
    decide_multipath,
    decide_path_c,
    validate_path_b,
)


def _make_calc(
    calc_id,
    output,
    *,
    method="analytic",
    inputs=None,
    equations=None,
    tolerances=None,
    **extra,
):
    record = {
        "calc_id": calc_id,
        "method": method,
        "inputs": list(inputs) if inputs is not None else [],
        "equations_or_reference": (
            list(equations) if equations is not None else ["ASCE 7-16 Eq. 26.10-1"]
        ),
        "code_path": None,
        "runtime": None,
        "output": {
            name: {"value": value, "unit": unit}
            for name, (value, unit) in output.items()
        },
        "unit_check": "pass",
        "independent_check": None,
        "tolerances": dict(tolerances or {}),
        "status": "verified",
    }
    record.update(extra)
    return record


class CriticFiveDimensionTest(unittest.TestCase):
    def test_five_dimensions_structure_and_order(self):
        expected_keys = (
            "task_completeness",
            "parameter_and_drawing",
            "code_and_boundary",
            "calculation_logic",
            "deliverable_quality",
        )
        self.assertEqual(len(CRITIC_DIMENSIONS), 5)
        self.assertEqual(tuple(d.key for d in CRITIC_DIMENSIONS), expected_keys)
        for dim in CRITIC_DIMENSIONS:
            self.assertTrue(dim.title)
            self.assertGreater(len(dim.checks), 0)
            self.assertGreater(len(dim.pass_evidence), 0)

    def test_all_43_flags_mapped_and_unknown_raises(self):
        self.assertEqual(len(FLAG_DIMENSIONS), 43)
        self.assertEqual(len(CLEAN_SAMPLE_DIMENSIONS), 8)
        valid_keys = {d.key for d in CRITIC_DIMENSIONS}
        for flag, dim_key in FLAG_DIMENSIONS.items():
            self.assertIn(dim_key, valid_keys)
            self.assertEqual(dimension_for_flag(flag), dim_key)
        with self.assertRaises(ValueError):
            dimension_for_flag("NON_EXISTENT_FLAG")

    def test_sample_dimension_coverage_all_52_samples(self):
        for sample in ALL_CRITIC_SAMPLES:
            dim_key = dimension_for_sample(sample)
            self.assertIn(dim_key, {d.key for d in CRITIC_DIMENSIONS})

        coverage = sample_dimension_coverage()
        self.assertEqual(len(coverage), 5)
        defect_total = sum(entry["defect"] for entry in coverage.values())
        clean_total = sum(entry["clean"] for entry in coverage.values())
        distinct_flags = sum(len(entry["flags"]) for entry in coverage.values())
        self.assertEqual(defect_total, 44)
        self.assertEqual(clean_total, 8)
        self.assertEqual(distinct_flags, 43)
        for dim_key, entry in coverage.items():
            self.assertGreaterEqual(entry["defect"], 3, msg=dim_key)
            self.assertEqual(entry["total"], entry["defect"] + entry["clean"])
            self.assertEqual(entry["flags"], sorted(entry["flags"]))

    def test_inspect_by_dimension_groups_flags_across_all_five_keys(self):
        critic = build_default_critic(load_samples=False)
        grouped = inspect_by_dimension(
            critic,
            {
                "t24_missing_sections": 2,
                "t24_unit_mismatch": True,
                "t25_phi_used": 0.90,
                "t25_phi_code": 0.75,
                "t24_load_balance_err": 0.05,
                "t24_has_placeholder": True,
            },
        )
        self.assertEqual(
            list(grouped.keys()),
            [d.key for d in CRITIC_DIMENSIONS],
        )
        self.assertIn("T24_MISSING_SECTION", grouped["task_completeness"])
        self.assertIn("T24_UNIT_MISMATCH", grouped["parameter_and_drawing"])
        self.assertIn("T25_PHI_FACTOR_ERR", grouped["code_and_boundary"])
        self.assertIn("T24_LOAD_BALANCE_ERR", grouped["calculation_logic"])
        self.assertIn("T24_PLACEHOLDER_TEXT", grouped["deliverable_quality"])


class MultiPathRulesTest(unittest.TestCase):
    def test_multipath_mandatory_triggers(self):
        case_numeric = decide_multipath(
            risk_level="low",
            calculation_impact="low",
            is_key_numeric=True,
        )
        self.assertTrue(case_numeric["required"])
        self.assertTrue(case_numeric["reasons"])

        case_high_risk = decide_multipath(
            risk_level="high",
            calculation_impact="none",
        )
        self.assertTrue(case_high_risk["required"])
        self.assertTrue(case_high_risk["reasons"])

        case_ambiguity = decide_multipath(
            risk_level="low",
            calculation_impact="none",
            has_drawing_ambiguity=True,
        )
        self.assertTrue(case_ambiguity["required"])
        self.assertTrue(case_ambiguity["reasons"])

    def test_multipath_skipped_for_low_risk_documentation(self):
        decision = decide_multipath(
            risk_level="low",
            calculation_impact="low",
            is_low_risk_documentation=True,
        )
        self.assertFalse(decision["required"])
        self.assertTrue(decision["reasons"])

    def test_multipath_invalid_inputs_raise_value_error(self):
        with self.assertRaises(ValueError):
            decide_multipath(risk_level="extreme", calculation_impact="low")
        with self.assertRaises(ValueError):
            decide_multipath(risk_level="low", calculation_impact="massive")

    def test_validate_path_b_rejects_pseudo_independence(self):
        path_a = {
            "method_family": "equilibrium_analytic",
            "representation": "closed_form",
            "differences": [],
        }
        for diffs in (
            ["prompt_wording"],
            ["variable_names"],
            ["unit_display"],
            [],
        ):
            path_b = {
                "method_family": "numerical_fem",
                "representation": "matrix",
                "differences": diffs,
            }
            res = validate_path_b(path_a, path_b)
            self.assertFalse(res["accepted"], msg=f"diffs={diffs}")
            self.assertTrue(res["reasons"])

    def test_validate_path_b_accepts_heterogeneous_and_rejects_identical_structure(self):
        path_a = {
            "method_family": "equilibrium_analytic",
            "representation": "closed_form",
            "differences": [],
        }
        heterogeneous_b = {
            "method_family": "variational_energy",
            "representation": "virtual_work",
            "differences": ["energy_method"],
        }
        ok = validate_path_b(path_a, heterogeneous_b)
        self.assertTrue(ok["accepted"])
        self.assertTrue(ok["reasons"])

        contradictory_b = {
            "method_family": "equilibrium_analytic",
            "representation": "closed_form",
            "differences": ["energy_method"],
        }
        bad = validate_path_b(path_a, contradictory_b)
        self.assertFalse(bad["accepted"])
        self.assertTrue(bad["reasons"])

    def test_decide_path_c_gate_conditions(self):
        enabled = decide_path_c(
            verdict_ab="disagree",
            material_disagreement=True,
            budget_remaining=2.0,
            budget_required=1.0,
            resolution_method="physical_evidence",
        )
        self.assertTrue(enabled["enabled"])

        agreed = decide_path_c(
            verdict_ab="agree",
            material_disagreement=True,
            budget_remaining=2.0,
        )
        self.assertFalse(agreed["enabled"])

        low_budget = decide_path_c(
            verdict_ab="disagree",
            material_disagreement=True,
            budget_remaining=0.5,
            budget_required=1.0,
        )
        self.assertFalse(low_budget["enabled"])

        majority_vote = decide_path_c(
            verdict_ab="disagree",
            material_disagreement=True,
            budget_remaining=5.0,
            resolution_method="majority_vote",
        )
        self.assertFalse(majority_vote["enabled"])
        self.assertTrue(majority_vote["reasons"])


class ArbitrationSemanticsTest(unittest.TestCase):
    def test_unrelated_calculations_are_not_comparable_and_do_not_block_gate(self):
        calc_a = _make_calc("c1", {"base_shear": (618.88, "kip")})
        calc_b = _make_calc("c2", {"roof_drift": (0.42, "in")})
        res = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res["verdict"], "not_comparable")
        self.assertEqual(res["compared"], [])
        self.assertEqual(res["max_rel_diff"], 0.0)
        self.assertEqual(res["not_comparable_names"], ["base_shear", "roof_drift"])
        self.assertEqual(res["forbidden_parameters"], [])

        gate = finalize_gate({"risks": [], "unresolved_questions": []}, [], [res])
        self.assertTrue(gate["allow"])
        self.assertTrue(
            any("not comparable" in item.lower() for item in gate["limitations"])
        )
        self.assertFalse(
            any("no arbitration evidence" in item.lower() for item in gate["limitations"])
        )

    def test_partial_overlap_agrees_on_shared_and_tracks_unshared(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (618.88, "kip"), "moment_a": (1200.0, "kip*ft")},
            tolerances={"abs_tol": 0.5, "rel_tol": 0.01},
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (619.0, "kip"), "drift_b": (0.35, "in")},
        )
        res = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res["verdict"], "agree")
        self.assertEqual(res["not_comparable_names"], ["drift_b", "moment_a"])
        self.assertEqual(len(res["compared"]), 1)
        self.assertEqual(res["compared"][0]["unit_a"], "kip")
        self.assertEqual(res["compared"][0]["unit_b"], "kip")

        gate = finalize_gate({"risks": [], "unresolved_questions": []}, [], [res])
        self.assertTrue(gate["allow"])

    def test_different_context_is_not_comparable(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (618.88, "kip")},
            context="load_case_1",
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (618.88, "kip")},
            context="load_case_2",
        )
        res = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res["verdict"], "not_comparable")
        self.assertEqual(res["not_comparable_names"], ["shear"])

        calc_c = _make_calc(
            "c3",
            {"shear": (618.88, "kip")},
            task_id="T27",
            scenario="wind_north",
        )
        calc_d = _make_calc(
            "c4",
            {"shear": (618.88, "kip")},
            task_id="T27",
            scenario="wind_east",
        )
        res_scenario = arbitrate_calculations(calc_c, calc_d, {})
        self.assertEqual(res_scenario["verdict"], "not_comparable")

    def test_dimensional_conflict_remains_disagree_at_unit_context_layer(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (618.88, "kip")},
            inputs=["qz", "area"],
            tolerances={"abs_tol": 0.5, "rel_tol": 0.01},
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (618.88, "psf")},
            inputs=["qz", "area"],
        )
        res = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res["verdict"], "disagree")
        self.assertEqual(res["compared"][0]["layer"], "unit_context")
        self.assertEqual(res["forbidden_parameters"], ["shear"])
        self.assertEqual(res["unresolved"][0]["layer"], "unit_context")

        gate = finalize_gate({"risks": [], "unresolved_questions": []}, [], [res])
        self.assertFalse(gate["allow"])
        self.assertTrue(any("arbitration disagree" in b for b in gate["blockers"]))

    def test_disagreement_localized_to_input_evidence_layer(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (500.0, "kip")},
            inputs=["wind_speed_115", "exposure_C"],
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (620.0, "kip")},
            inputs=["wind_speed_130", "exposure_C"],
        )
        res = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res["verdict"], "disagree")
        self.assertEqual(res["compared"][0]["layer"], "input_evidence")
        self.assertEqual(res["unresolved"][0]["layer"], "input_evidence")
        self.assertTrue(res["unresolved"][0]["next_step"])

    def test_disagreement_localized_to_formula_method_and_unresolved_layers(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (500.0, "kip")},
            method="envelope_procedure",
            inputs=["qz", "area"],
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (620.0, "kip")},
            method="directional_procedure",
            inputs=["qz", "area"],
        )
        res_formula = arbitrate_calculations(calc_a, calc_b, {})
        self.assertEqual(res_formula["verdict"], "disagree")
        self.assertEqual(res_formula["compared"][0]["layer"], "formula_method")
        self.assertEqual(res_formula["unresolved"][0]["layer"], "formula_method")
        self.assertTrue(res_formula["unresolved"][0]["next_step"])

        calc_c = _make_calc(
            "c3",
            {"shear": (500.0, "kip")},
            method="analytic",
            inputs=["qz", "area"],
            equations=["Eq. 1"],
        )
        calc_d = _make_calc(
            "c4",
            {"shear": (620.0, "kip")},
            method="analytic",
            inputs=["qz", "area"],
            equations=["Eq. 1"],
        )
        res_unresolved = arbitrate_calculations(calc_c, calc_d, {})
        self.assertEqual(res_unresolved["verdict"], "disagree")
        self.assertEqual(res_unresolved["unresolved"][0]["layer"], "unresolved")
        self.assertIn("majority vote", res_unresolved["unresolved"][0]["next_step"].lower())

    def test_affected_deliverables_lists_only_impacted_paths(self):
        calc_a = _make_calc(
            "c1",
            {"shear": (500.0, "kip"), "drift": (0.30, "in")},
            inputs=["qz"],
        )
        calc_b = _make_calc(
            "c2",
            {"shear": (620.0, "kip"), "drift": (0.30, "in")},
            inputs=["qz"],
        )
        ledger = {
            "deliverables": {
                "reports/wind_summary.pdf": ["shear", "pressure"],
                "drawings/diaphragm.dxf": ["drift"],
                "tables/schedule.xlsx": ["shear", "drift"],
            }
        }
        res = arbitrate_calculations(calc_a, calc_b, ledger)
        self.assertEqual(res["verdict"], "disagree")
        self.assertEqual(res["forbidden_parameters"], ["shear"])
        self.assertEqual(
            res["affected_deliverables"],
            ["reports/wind_summary.pdf", "tables/schedule.xlsx"],
        )


if __name__ == "__main__":
    unittest.main()
