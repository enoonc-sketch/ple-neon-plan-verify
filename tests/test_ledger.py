"""Unit tests for the engineering ledger (Rev 3.0 section 6.3).

The ledger is the structured state file that replaces free-text memory
between stages. Tests use synthetic fixtures; the one wind-trial
regression fixture is labeled as such.
"""

import math
import unittest

import fake_session

fake_session.ensure_env()

from ple.engineering import ledger, units  # noqa: E402


def _clean_ledger():
    """A small valid ledger: one source parameter, one calculation."""
    led = ledger.empty_ledger("synthetic-task", "us", "ASCE/SEI 7-16")
    led["evidence"].append(
        ledger.new_evidence("E1", "study.pdf", page_or_sheet="p4"))
    led["parameters"]["Kzt"] = ledger.new_parameter(
        "Kzt", 1.19, "", "source", evidence_ids=["E1"])
    led["parameters"]["q"] = ledger.new_parameter(
        "q", 33.856, "psf", "computed", calc_id="C1")
    led["calculations"].append(ledger.new_calculation(
        "C1", "analytic", ["Kzt"], ["ASCE 7-16 26.10"],
        code_path="calc/q.py", runtime="python3",
        output={"q": {"value": 33.856, "unit": "psf"}},
        unit_check="pass",
        independent_check={"method": "tabular", "status": "agree"},
        tolerances={"abs_tol": 0.5, "rel_tol": 0.01},
        status="verified"))
    led["scenarios"] = [{"scenario_id": "S1"}, {"scenario_id": "S2"}]
    led["register"].append(ledger.new_register_row(
        "study", "4", "Kzt from site study", 1.19, "",
        items=["D_KZT"]))
    return led


class TestLedgerShape(unittest.TestCase):
    def test_empty_ledger(self):
        led = ledger.empty_ledger("t1", "si", "Eurocode 1")
        self.assertEqual(led["version"], ledger.LEDGER_VERSION)
        self.assertEqual(led["unit_system"], "si")
        self.assertEqual(led["parameters"], {})
        self.assertEqual(led["register"], [])

    def test_round_trip(self):
        led = _clean_ledger()
        restored = ledger.loads(ledger.dumps(led))
        self.assertEqual(restored["parameters"]["Kzt"]["value"], 1.19)
        self.assertEqual(
            restored["calculations"][0]["output"]["q"]["value"], 33.856)

    def test_clean_ledger_has_no_issues(self):
        self.assertEqual(ledger.validate_ledger(_clean_ledger()), [])

    def test_missing_top_level_key(self):
        led = _clean_ledger()
        del led["register"]
        issues = ledger.validate_ledger(led)
        self.assertTrue(any(i["code"] == "E_SCHEMA" for i in issues))

    def test_bad_unit_system(self):
        led = _clean_ledger()
        led["unit_system"] = "furlongs"
        issues = ledger.validate_ledger(led)
        self.assertTrue(any(i["code"] == "E_SCHEMA" for i in issues))


class TestProvenanceRules(unittest.TestCase):
    def test_guess_in_calculation_is_error(self):
        led = _clean_ledger()
        led["parameters"]["guess_p"] = ledger.new_parameter(
            "guess_p", 7.0, "ft", "guess")
        led["calculations"][0]["inputs"].append("guess_p")
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_GUESS_IN_CALC", codes)

    def test_guess_in_deliverable_is_error(self):
        led = _clean_ledger()
        led["parameters"]["guess_p"] = ledger.new_parameter(
            "guess_p", 7.0, "ft", "guess")
        led["deliverables"]["report.md"] = ["guess_p"]
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_GUESS_IN_DELIVERABLE", codes)

    def test_computed_without_calc_id_is_error(self):
        led = _clean_ledger()
        led["parameters"]["q"]["calc_id"] = None
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_COMPUTED_NO_CALC", codes)

    def test_source_without_evidence_is_error(self):
        led = _clean_ledger()
        led["parameters"]["Kzt"]["evidence_ids"] = []
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_SOURCE_NO_EVIDENCE", codes)

    def test_evidence_id_must_exist(self):
        led = _clean_ledger()
        led["parameters"]["Kzt"]["evidence_ids"] = ["E-MISSING"]
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_EVIDENCE_MISSING", codes)

    def test_assumption_without_note_warns(self):
        led = _clean_ledger()
        led["parameters"]["assumed"] = ledger.new_parameter(
            "assumed", 0.5, "", "assumption")
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("W_ASSUMPTION_NO_NOTE", codes)

    def test_assumption_with_note_is_quiet(self):
        led = _clean_ledger()
        led["parameters"]["assumed"] = ledger.new_parameter(
            "assumed", 0.5, "", "assumption",
            uncertainty="+/-50% sensitivity checked in C2")
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertNotIn("W_ASSUMPTION_NO_NOTE", codes)

    def test_nan_value_is_error(self):
        led = _clean_ledger()
        led["parameters"]["Kzt"]["value"] = math.nan
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_NAN", codes)

    def test_unknown_unit_is_error_when_registry_given(self):
        led = _clean_ledger()
        led["parameters"]["Kzt"]["unit"] = "furlong"
        codes = [i["code"]
                 for i in ledger.validate_ledger(led, units)]
        self.assertIn("E_UNIT_UNKNOWN", codes)

    def test_calc_without_tolerances_warns(self):
        led = _clean_ledger()
        led["calculations"][0]["tolerances"] = {}
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("W_CALC_NO_TOLERANCE", codes)

    def test_calc_unit_check_fail_is_error(self):
        led = _clean_ledger()
        led["calculations"][0]["unit_check"] = "fail"
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_CALC_UNIT_FAIL", codes)


class TestScenarioRules(unittest.TestCase):
    def test_missing_scenario_value_is_error(self):
        led = _clean_ledger()
        led["parameters"]["shear"] = ledger.new_parameter(
            "shear", 100.0, "plf", "computed", calc_id="C1",
            per_scenario={"S1": 100.0})
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_SCENARIO_MISSING", codes)

    def test_constant_across_scenarios_warns_without_note(self):
        # Regression fixture from the wind trial: one constant pasted
        # across every scenario (185.2 plf in all 12) lost the
        # scenario families. The ledger must flag that pattern.
        led = _clean_ledger()
        led["parameters"]["shear"] = ledger.new_parameter(
            "shear", 185.2, "plf", "computed", calc_id="C1",
            per_scenario={"S1": 185.2, "S2": 185.2})
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("W_SCENARIO_CONSTANT", codes)

    def test_constant_across_scenarios_with_note_is_quiet(self):
        led = _clean_ledger()
        led["parameters"]["shear"] = ledger.new_parameter(
            "shear", 185.2, "plf", "computed", calc_id="C1",
            notes="symmetric load case: both scenarios govern equally",
            per_scenario={"S1": 185.2, "S2": 185.2})
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertNotIn("W_SCENARIO_CONSTANT", codes)

    def test_varying_scenarios_are_quiet(self):
        led = _clean_ledger()
        led["parameters"]["shear"] = ledger.new_parameter(
            "shear", 100.0, "plf", "computed", calc_id="C1",
            per_scenario={"S1": 100.0, "S2": 250.0})
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertNotIn("W_SCENARIO_CONSTANT", codes)
        self.assertNotIn("E_SCENARIO_MISSING", codes)


class TestRegister(unittest.TestCase):
    def test_incomplete_row_is_error(self):
        led = _clean_ledger()
        led["register"].append(ledger.new_register_row(
            "doc", "", "requirement", 1.0, ""))
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertIn("E_REGISTER_INCOMPLETE", codes)

    def test_dimensionless_row_units_may_be_empty(self):
        led = _clean_ledger()
        led["register"].append(ledger.new_register_row(
            "doc", "1", "factor", 1.19, "", items=["D_KZT"]))
        codes = [i["code"] for i in ledger.validate_ledger(led)]
        self.assertNotIn("E_REGISTER_INCOMPLETE", codes)

    def test_coverage(self):
        led = _clean_ledger()
        result = ledger.register_coverage(led, [
            {"key": "D_KZT", "scope": "model"},
            {"key": "D_KE", "scope": "model"},
            {"key": "F_CAP", "scope": "scenario"},
        ])
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["covered"], 1)
        self.assertEqual(result["missing"], ["D_KE", "F_CAP"])
        self.assertAlmostEqual(result["coverage"], 1 / 3)

    def test_coverage_empty_families_is_one(self):
        led = _clean_ledger()
        self.assertEqual(
            ledger.register_coverage(led, [])["coverage"], 1.0)

    def test_summary_counts_and_truncates(self):
        led = _clean_ledger()
        summary = ledger.ledger_summary(led)
        self.assertIn("parameters: 2", summary)
        self.assertIn("register rows: 1", summary)
        long_summary = ledger.ledger_summary(led, max_chars=50)
        self.assertTrue(long_summary.endswith("[... ledger brief cut]"))

    def test_summary_of_missing_ledger(self):
        self.assertEqual(ledger.ledger_summary(None), "(no ledger)")


if __name__ == "__main__":
    unittest.main()
