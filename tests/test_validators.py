"""Tests for ple.engineering.validators (Rev 3.0 section 11.4,
section 15.4 Phase 3).

Uses the shared fake_session scaffold: dummy model credentials are set
before any ple module is imported, and no real key is ever read here.

All fixtures are synthetic (hand-computed values) except one
clearly-labeled wind-trial regression fixture
(:meth:`TestCrossTableAndPartsSum.test_wind_trial_regression`), which
is the only place in this file where the wind trial's numbers appear.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.engineering import ledger, validators  # noqa: E402


def _base_ledger():
    led = ledger.empty_ledger("T-TEST", unit_system="us",
                              governing_standard="ASCE 7-16")
    led["evidence"] = [ledger.new_evidence("E1", "task/drawing.pdf")]
    return led


def _source_param(name, value, unit, **kwargs):
    return ledger.new_parameter(name, value, unit, "source",
                                evidence_ids=["E1"], **kwargs)


class TestScenariosComplete(unittest.TestCase):

    def _ledger_with_scenarios(self, per_scenario, notes=None):
        led = _base_ledger()
        led["scenarios"] = [{"scenario_id": "S1"},
                            {"scenario_id": "S2"},
                            {"scenario_id": "S3"}]
        led["parameters"]["load"] = _source_param(
            "load", 50.0, "psf", per_scenario=per_scenario,
            notes=notes)
        return led

    def test_complete_per_scenario_values(self):
        led = self._ledger_with_scenarios(
            {"S1": 40.0, "S2": 50.0, "S3": 60.0})
        self.assertEqual(validators.check_scenarios_complete(led), [])

    def test_missing_scenario_value_flagged(self):
        led = self._ledger_with_scenarios({"S1": 40.0, "S3": 60.0})
        issues = validators.check_scenarios_complete(led)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_SCENARIO_MISSING")
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("S2", issues[0]["message"])

    def test_constant_across_scenarios_flagged(self):
        # One constant pasted across all scenarios, no justification.
        led = self._ledger_with_scenarios(
            {"S1": 50.0, "S2": 50.0, "S3": 50.0})
        issues = validators.check_scenarios_complete(led)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_SCENARIO_CONSTANT")
        self.assertEqual(issues[0]["severity"], "warning")

    def test_constant_with_justification_is_ok(self):
        led = self._ledger_with_scenarios(
            {"S1": 50.0, "S2": 50.0, "S3": 50.0},
            notes="Governing wind speed is the same for every "
                  "scenario by code.")
        self.assertEqual(validators.check_scenarios_complete(led), [])

    def test_non_scenario_parameter_ignored(self):
        led = _base_ledger()
        led["scenarios"] = [{"scenario_id": "S1"},
                            {"scenario_id": "S2"}]
        led["parameters"]["load"] = _source_param("load", 50.0, "psf")
        self.assertEqual(validators.check_scenarios_complete(led), [])


class TestCrossTableAndPartsSum(unittest.TestCase):

    def test_cross_table_agrees(self):
        entries = [("narrative", 12.0, "ft"),
                   ("table", 12.0, "ft"),
                   ("register", 12.0, "ft")]
        self.assertEqual(validators.check_cross_table(entries), [])

    def test_cross_table_unit_conversion_agrees(self):
        # 10 ft reported as 120 in elsewhere: same quantity.
        entries = [("narrative", 10.0, "ft"),
                   ("table", 120.0, "in")]
        self.assertEqual(validators.check_cross_table(entries), [])

    def test_cross_table_mismatch_flagged(self):
        entries = [("narrative", 100.0, "psf"),
                   ("table", 120.0, "psf")]
        issues = validators.check_cross_table(entries)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_CROSS_TABLE_MISMATCH")
        self.assertEqual(issues[0]["severity"], "error")

    def test_cross_table_tolerance_honored(self):
        entries = [("narrative", 100.0, "psf"),
                   ("table", 100.001, "psf")]
        self.assertEqual(
            validators.check_cross_table(entries, rel_tol=1e-2), [])
        self.assertEqual(
            len(validators.check_cross_table(entries, rel_tol=1e-9)), 1)

    def test_wind_trial_regression(self):
        """REGRESSION (wind trial): the same shear reported as 185.2
        in one place and 225 in another, and zone areas summing to
        40400 against a stated net area of 39600. Both must be
        flagged."""
        shear = [("calc table", 185.2, "kip"),
                 ("narrative", 225.0, "kip")]
        issues = validators.check_cross_table(shear)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_CROSS_TABLE_MISMATCH")
        area_parts = [("zone A", 20200.0), ("zone B", 20200.0)]
        issues = validators.check_parts_sum(area_parts, 39600.0)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_PARTS_SUM_MISMATCH")

    def test_parts_sum_agrees(self):
        parts = [("beam 1", 10.0), ("beam 2", 20.0), ("beam 3", 30.0)]
        self.assertEqual(validators.check_parts_sum(parts, 60.0), [])

    def test_parts_sum_mismatch_flagged(self):
        parts = [("line 1", 100.0), ("line 2", 200.0)]
        issues = validators.check_parts_sum(parts, 350.0)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_PARTS_SUM_MISMATCH")
        self.assertEqual(issues[0]["severity"], "error")

    def test_parts_sum_tolerance_honored(self):
        parts = [("line 1", 100.0), ("line 2", 200.0)]
        self.assertEqual(
            validators.check_parts_sum(parts, 300.001,
                                       rel_tol=1e-2), [])
        self.assertEqual(
            len(validators.check_parts_sum(parts, 300.001,
                                           rel_tol=1e-9)), 1)


class TestCatalogue(unittest.TestCase):

    def _ledger_with_ref(self, value):
        led = _base_ledger()
        param = _source_param("stiffness", value, "kip/in")
        param["catalogue_ref"] = {"code": "CAT-1",
                                  "field": "stiffness"}
        led["parameters"]["stiffness"] = param
        return led

    def test_catalogue_match(self):
        led = self._ledger_with_ref(12.5)
        catalogue = {"CAT-1": {"stiffness": 12.5}}
        self.assertEqual(validators.check_catalogue(led, catalogue), [])

    def test_catalogue_mismatch_flagged(self):
        led = self._ledger_with_ref(14.0)
        catalogue = {"CAT-1": {"stiffness": 12.5}}
        issues = validators.check_catalogue(led, catalogue)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_CATALOGUE_MISMATCH")
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("stiffness", issues[0]["location"])

    def test_catalogue_entry_missing(self):
        led = self._ledger_with_ref(12.5)
        issues = validators.check_catalogue(led, {"OTHER": {}})
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "V_CATALOGUE_MISMATCH")

    def test_parameter_without_ref_ignored(self):
        led = _base_ledger()
        led["parameters"]["load"] = _source_param("load", 50.0, "psf")
        self.assertEqual(
            validators.check_catalogue(led, {"CAT-1": {}}), [])


class TestValidateAll(unittest.TestCase):

    def test_register_coverage_missing_family(self):
        led = _base_ledger()
        led["register"] = [ledger.new_register_row(
            "ASCE 7-16", "26.1", "wind speed", 115.0, "mph",
            items=["fam-a"])]
        families = [{"key": "fam-a"}, {"key": "fam-b"}]
        issues = validators.validate_all(led, families=families)
        coverage = [i for i in issues
                    if i["code"] == "V_REGISTER_COVERAGE"]
        self.assertEqual(len(coverage), 1)
        self.assertIn("fam-b", coverage[0]["message"])

    def test_register_coverage_full(self):
        led = _base_ledger()
        led["register"] = [ledger.new_register_row(
            "ASCE 7-16", "26.1", "wind speed", 115.0, "mph",
            items=["fam-a", "fam-b"])]
        families = [{"key": "fam-a"}, {"key": "fam-b"}]
        issues = validators.validate_all(led, families=families)
        self.assertEqual(
            [i for i in issues if i["code"] == "V_REGISTER_COVERAGE"],
            [])

    def test_validate_all_combines_checks(self):
        led = _base_ledger()
        led["scenarios"] = [{"scenario_id": "S1"},
                            {"scenario_id": "S2"}]
        led["parameters"]["load"] = _source_param(
            "load", 50.0, "psf", per_scenario={"S1": 50.0})
        led["parameters"]["guess_param"] = ledger.new_parameter(
            "guess_param", 3.0, "", "guess")
        led["calculations"] = [ledger.new_calculation(
            "C1", "analytic", ["guess_param"], ["x = guess"],
            tolerances={"abs_tol": 1e-6, "rel_tol": 1e-9})]
        families = [{"key": "fam-a"}]
        issues = validators.validate_all(
            led, families=families,
            cross_tables=[[("a", 10.0, "ft"), ("b", 11.0, "ft")]],
            sums=[([("p1", 5.0)], 9.0)],
            catalogue={"CAT-1": {}})
        codes = {i["code"] for i in issues}
        self.assertIn("E_GUESS_IN_CALC", codes)
        self.assertIn("V_SCENARIO_MISSING", codes)
        self.assertIn("V_REGISTER_COVERAGE", codes)
        self.assertIn("V_CROSS_TABLE_MISMATCH", codes)
        self.assertIn("V_PARTS_SUM_MISMATCH", codes)

    def test_validate_all_clean_ledger(self):
        led = _base_ledger()
        led["parameters"]["load"] = _source_param("load", 50.0, "psf")
        led["register"] = [ledger.new_register_row(
            "ASCE 7-16", "26.1", "wind speed", 115.0, "mph",
            items=["fam-a"])]
        issues = validators.validate_all(
            led, families=[{"key": "fam-a"}],
            cross_tables=[[("a", 10.0, "ft"), ("b", 10.0, "ft")]],
            sums=[([("p1", 5.0), ("p2", 5.0)], 10.0)],
            catalogue={})
        self.assertEqual(issues, [])

    def test_validate_all_accepts_dict_specs(self):
        led = _base_ledger()
        issues = validators.validate_all(
            led,
            cross_tables=[{"entries": [("a", 10.0, "ft"),
                                       ("b", 11.0, "ft")],
                           "abs_tol": 0.0, "rel_tol": 1e-9}],
            sums=[{"parts": [("p1", 5.0)], "total": 9.0}])
        codes = {i["code"] for i in issues}
        self.assertIn("V_CROSS_TABLE_MISMATCH", codes)
        self.assertIn("V_PARTS_SUM_MISMATCH", codes)


if __name__ == "__main__":
    unittest.main()
