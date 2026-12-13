"""Tests for ple.quality.arbitration (Rev 3.0 section 12.3, algorithm F1)
and the finalize gate (sections 12.3, 13.3).

Synthetic fixtures only. There is no majority vote anywhere: a single
unresolved disagreement blocks finalizing even when other paths agree.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.quality.arbitration import (  # noqa: E402
    arbitrate,
    arbitrate_calculations,
    compare_values,
    finalize_gate,
)


def calc(calc_id, output, tolerances=None, unit_check="pass"):
    return {
        "calc_id": calc_id,
        "method": "analytic",
        "inputs": [],
        "equations_or_reference": ["ASCE 7-16 Eq. 26.10-1"],
        "code_path": None,
        "runtime": None,
        "output": {
            name: {"value": value, "unit": unit}
            for name, (value, unit) in output.items()
        },
        "unit_check": unit_check,
        "independent_check": None,
        "tolerances": dict(tolerances or {}),
        "status": "verified",
    }


class CompareValuesTest(unittest.TestCase):
    def test_exact_agreement(self):
        self.assertTrue(compare_values(618.88, 618.88, 0.0, 0.0))

    def test_within_relative_tolerance(self):
        # 1% apart, rel_tol 2% -> agree.
        self.assertTrue(compare_values(100.0, 101.0, 0.0, 0.02))

    def test_outside_relative_tolerance(self):
        self.assertFalse(compare_values(100.0, 101.0, 0.0, 0.005))

    def test_near_zero_relies_on_absolute_tolerance(self):
        # Both tiny: the relative term is ~0, so abs_tol decides.
        self.assertTrue(compare_values(0.0, 0.0004, 0.001, 0.01))
        self.assertFalse(compare_values(0.0, 0.0004, 0.0001, 0.01))
        self.assertFalse(compare_values(0.0, 0.0004, 0.0, 0.5))

    def test_near_zero_opposite_signs(self):
        self.assertTrue(compare_values(-0.0002, 0.0002, 0.001, 0.01))
        self.assertFalse(compare_values(-0.0002, 0.0002, 0.0001, 0.01))

    def test_non_finite_never_agrees(self):
        self.assertFalse(compare_values(float("inf"), 1.0, 1.0, 1.0))
        self.assertFalse(compare_values(float("nan"), float("nan"), 1.0, 1.0))

    def test_mixed_tolerance_formula(self):
        # |a-b| = 1.0; abs_tol 0.4 + rel_tol 0.005 * 100 = 0.9 -> disagree.
        self.assertFalse(compare_values(100.0, 101.0, 0.4, 0.005))
        # abs_tol 0.4 + rel_tol 0.006 * 101 = 1.006 -> agree.
        self.assertTrue(compare_values(100.0, 101.0, 0.4, 0.006))


class ArbitrateTest(unittest.TestCase):
    def test_agree(self):
        result = arbitrate({"shear": 618.88}, {"shear": 619.0}, 0.5, 0.01)
        self.assertEqual(result["verdict"], "agree")
        self.assertEqual(len(result["compared"]), 1)
        self.assertTrue(result["compared"][0]["passed"])
        self.assertAlmostEqual(result["max_rel_diff"], 0.12 / 619.0)

    def test_disagree(self):
        # The wind trial's failure mode: one constant pasted across
        # scenarios, shear under-predicted ~3.3x.
        result = arbitrate({"shear": 185.2}, {"shear": 618.88}, 0.5, 0.01)
        self.assertEqual(result["verdict"], "disagree")
        self.assertFalse(result["compared"][0]["passed"])
        self.assertGreater(result["max_rel_diff"], 0.5)

    def test_name_missing_from_one_path_fails(self):
        result = arbitrate({"shear": 618.88, "drift": 0.28},
                           {"shear": 618.88}, 0.5, 0.01)
        self.assertEqual(result["verdict"], "disagree")
        drift = [c for c in result["compared"] if c["name"] == "drift"][0]
        self.assertFalse(drift["passed"])
        self.assertIsNone(drift["b"])

    def test_empty_paths_disagree(self):
        # Nothing compared is not agreement: the critic must not invent
        # a PASS for something it could not check.
        result = arbitrate({}, {}, 0.5, 0.01)
        self.assertEqual(result["verdict"], "disagree")
        self.assertEqual(result["compared"], [])
        self.assertEqual(result["max_rel_diff"], 0.0)

    def test_max_rel_diff_is_largest(self):
        result = arbitrate({"a": 100.0, "b": 50.0},
                           {"a": 101.0, "b": 60.0}, 0.0, 0.5)
        self.assertEqual(result["verdict"], "agree")
        self.assertAlmostEqual(result["max_rel_diff"], 10.0 / 60.0)


class ArbitrateCalculationsTest(unittest.TestCase):
    def test_agree_within_declared_tolerances(self):
        a = calc("calc-a", {"shear": (618.88, "kip")},
                 {"abs_tol": 0.5, "rel_tol": 0.01})
        b = calc("calc-b", {"shear": (619.0, "kip")})
        result = arbitrate_calculations(a, b, {})
        self.assertEqual(result["verdict"], "agree")

    def test_tolerances_fall_back_to_calc_b(self):
        a = calc("calc-a", {"shear": (100.0, "kip")})
        b = calc("calc-b", {"shear": (101.0, "kip")},
                 {"abs_tol": 0.0, "rel_tol": 0.02})
        result = arbitrate_calculations(a, b, {})
        self.assertEqual(result["verdict"], "agree")

    def test_default_tolerances_are_near_exact(self):
        a = calc("calc-a", {"shear": (100.0, "kip")})
        b = calc("calc-b", {"shear": (100.0, "kip")})
        self.assertEqual(arbitrate_calculations(a, b, {})["verdict"],
                         "agree")
        b2 = calc("calc-b", {"shear": (100.001, "kip")})
        self.assertEqual(arbitrate_calculations(a, b2, {})["verdict"],
                         "disagree")

    def test_convertible_units_are_converted_before_comparing(self):
        a = calc("calc-a", {"shear": (1.0, "kip")},
                 {"abs_tol": 0.01, "rel_tol": 0.01})
        b = calc("calc-b", {"shear": (1000.0, "lbf")})
        result = arbitrate_calculations(a, b, {})
        self.assertEqual(result["verdict"], "agree")

    def test_inconvertible_units_disagree(self):
        a = calc("calc-a", {"shear": (618.88, "kip")},
                 {"abs_tol": 0.5, "rel_tol": 0.01})
        b = calc("calc-b", {"shear": (618.88, "psf")})
        result = arbitrate_calculations(a, b, {})
        self.assertEqual(result["verdict"], "disagree")


class FinalizeGateTest(unittest.TestCase):
    def clean_ledger(self):
        return {"risks": [], "unresolved_questions": []}

    def test_clean_allows(self):
        gate = finalize_gate(
            self.clean_ledger(), [],
            [{"verdict": "agree", "compared": [], "max_rel_diff": 0.0}],
        )
        self.assertTrue(gate["allow"])
        self.assertEqual(gate["blockers"], [])

    def test_critic_error_blocks(self):
        gate = finalize_gate(self.clean_ledger(), [
            {"check_class": "boundary", "severity": "error",
             "location": "parameters.pressure", "evidence_id": None,
             "message": "no value for scenario S2"},
        ], [])
        self.assertFalse(gate["allow"])
        self.assertEqual(len(gate["blockers"]), 1)
        self.assertIn("S2", gate["blockers"][0])

    def test_critic_warning_does_not_block_but_is_disclosed(self):
        gate = finalize_gate(self.clean_ledger(), [
            {"check_class": "visual_symbol", "severity": "warning",
             "location": "parameters.pressure", "evidence_id": None,
             "message": "too many decimal places"},
        ], [])
        self.assertTrue(gate["allow"])
        self.assertTrue(any("too many decimal places" in item
                            for item in gate["limitations"]))

    def test_arbitration_disagree_blocks(self):
        gate = finalize_gate(self.clean_ledger(), [], [
            {"verdict": "disagree",
             "compared": [{"name": "shear", "a": 185.2, "b": 618.88,
                           "passed": False}],
             "max_rel_diff": 0.7},
        ])
        self.assertFalse(gate["allow"])
        self.assertTrue(any("shear" in item for item in gate["blockers"]))

    def test_no_majority_vote_one_disagree_blocks_despite_agreements(self):
        # Two agreeing paths do not outvote one disagreeing pair.
        gate = finalize_gate(self.clean_ledger(), [], [
            {"verdict": "agree", "compared": [], "max_rel_diff": 0.001},
            {"verdict": "agree", "compared": [], "max_rel_diff": 0.002},
            {"verdict": "disagree",
             "compared": [{"name": "drift", "a": 0.28, "b": 0.801,
                           "passed": False}],
             "max_rel_diff": 0.65},
        ])
        self.assertFalse(gate["allow"])

    def test_unresolved_high_risk_blocks(self):
        ledger = self.clean_ledger()
        ledger["risks"] = [{
            "level": "high",
            "description": "key parameter unconfirmed",
            "evidence_id": None,
            "mitigation": None,
            "resolved": False,
        }]
        gate = finalize_gate(ledger, [], [])
        self.assertFalse(gate["allow"])
        self.assertTrue(any("key parameter unconfirmed" in item
                            for item in gate["blockers"]))

    def test_resolved_high_risk_does_not_block_but_is_disclosed(self):
        ledger = self.clean_ledger()
        ledger["risks"] = [{
            "level": "high",
            "description": "key parameter unconfirmed",
            "evidence_id": None,
            "mitigation": "confirmed from drawing D-101",
            "resolved": True,
        }]
        gate = finalize_gate(ledger, [], [])
        self.assertTrue(gate["allow"])
        self.assertTrue(any("key parameter unconfirmed" in item
                            for item in gate["limitations"]))

    def test_unresolved_medium_risk_does_not_block(self):
        ledger = self.clean_ledger()
        ledger["risks"] = [{
            "level": "medium", "description": "uncertain standard version",
            "evidence_id": None, "mitigation": None, "resolved": False,
        }]
        gate = finalize_gate(ledger, [], [])
        self.assertTrue(gate["allow"])
        self.assertTrue(any("uncertain standard version" in item
                            for item in gate["limitations"]))

    def test_unresolved_questions_are_disclosed(self):
        ledger = self.clean_ledger()
        ledger["unresolved_questions"] = ["roof opening area unknown"]
        gate = finalize_gate(ledger, [], [])
        self.assertTrue(gate["allow"])
        self.assertTrue(any("roof opening area unknown" in item
                            for item in gate["limitations"]))

    def test_no_arbitration_is_disclosed(self):
        gate = finalize_gate(self.clean_ledger(), [], [])
        self.assertTrue(gate["allow"])
        self.assertTrue(any("no arbitration evidence" in item
                            for item in gate["limitations"]))

    def test_blockers_and_limitations_both_listed(self):
        ledger = self.clean_ledger()
        ledger["risks"] = [{
            "level": "high", "description": "roof opening not deducted",
            "evidence_id": None, "mitigation": None, "resolved": False,
        }]
        gate = finalize_gate(ledger, [
            {"check_class": "boundary", "severity": "warning",
             "location": "", "evidence_id": None,
             "message": "a warning worth disclosing"},
        ], [{"verdict": "disagree", "compared": [], "max_rel_diff": 0.5}])
        self.assertFalse(gate["allow"])
        self.assertEqual(len(gate["blockers"]), 2)
        self.assertGreaterEqual(len(gate["limitations"]), 3)


if __name__ == "__main__":
    unittest.main()
