"""Tests for ple.quality.critic (Rev 3.0 section 12.2, table 14).

Synthetic fixtures only: a clean ledger + complete deliverables must
produce no findings, and each of the five check classes must fire on
an injected defect.
"""

import copy
import unittest

import fake_session

fake_session.ensure_env()

from ple.quality.critic_legacy import run_critic  # noqa: E402


def clean_ledger():
    """A small, fully consistent ledger: two scenarios, one calc."""
    return {
        "version": 1,
        "task_id": "test-task",
        "unit_system": "us",
        "governing_standard": "ASCE/SEI 7-16",
        "evidence": [{
            "evidence_id": "EV-1",
            "source_path": "wind.pdf",
            "page_or_sheet": "p. 3",
        }],
        "parameters": {
            "wind_speed": {
                "name": "wind_speed",
                "value": 115,
                "unit": "mph",
                "provenance": "source",
                "evidence_ids": ["EV-1"],
                "calc_id": None,
                "assumption": False,
                "uncertainty": None,
                "validation_status": "validated",
                "notes": None,
                "per_scenario": {"S1": 115, "S2": 120},
            },
            "pressure": {
                "name": "pressure",
                "value": 28.75,
                "unit": "psf",
                "provenance": "computed",
                "evidence_ids": [],
                "calc_id": "calc-1",
                "assumption": False,
                "uncertainty": None,
                "validation_status": "validated",
                "notes": "governing value is S2",
                "per_scenario": {"S1": 28.75, "S2": 30.10},
            },
        },
        "calculations": [{
            "calc_id": "calc-1",
            "method": "analytic",
            "inputs": ["wind_speed"],
            "equations_or_reference": ["ASCE 7-16 Eq. 26.10-1"],
            "code_path": "calc.py",
            "runtime": "python3",
            "output": {"shear": {"value": 618.88, "unit": "kip"}},
            "unit_check": "pass",
            "independent_check": None,
            "tolerances": {"abs_tol": 0.5, "rel_tol": 0.01},
            "status": "verified",
        }],
        "scenarios": [
            {"scenario_id": "S1"},
            {"scenario_id": "S2"},
        ],
        "register": [
            {
                "document": "ASCE/SEI 7-16",
                "clause": "26.10",
                "requirement": "velocity pressure",
                "value": 28.75,
                "units": "psf",
                "items": ["wind-pressure"],
            },
            {
                "document": "ASCE/SEI 7-16",
                "clause": "27.4",
                "requirement": "shear capacity",
                "value": 618.88,
                "units": "kip",
                "items": ["shear-check"],
            },
        ],
        "deliverables": {"calc-report.pdf": ["pressure"]},
        "unresolved_questions": [],
        "risks": [],
    }


def clean_plan():
    return {
        "deliverables": [{
            "path": "calc-report.pdf",
            "format": "pdf",
            "required_sections": ["Method", "Results"],
        }],
        "verification_plan": [
            {"key": "wind-pressure", "scope": "scenario"},
            {"key": "shear-check", "scope": "model"},
        ],
    }


def clean_deliverables():
    return {
        "calc-report.pdf": {
            "format": "pdf",
            "sections": ["Method", "Results"],
            "tables": {
                "pressures": {
                    "columns": ["pressure"],
                    "units": ["psf"],
                },
            },
        },
    }


class CriticTest(unittest.TestCase):
    def setUp(self):
        self.ledger = clean_ledger()
        self.plan = clean_plan()
        self.deliverables = clean_deliverables()

    def findings(self, check_class=None, severity=None):
        found = run_critic(self.ledger, self.deliverables, self.plan)
        if check_class is not None:
            found = [f for f in found if f["check_class"] == check_class]
        if severity is not None:
            found = [f for f in found if f["severity"] == severity]
        return found

    def test_clean_ledger_and_deliverables_no_findings(self):
        self.assertEqual(run_critic(
            self.ledger, self.deliverables, self.plan), [])

    def test_boundary_missing_scenario_value(self):
        del self.ledger["parameters"]["pressure"]["per_scenario"]["S2"]
        found = self.findings("boundary", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("S2", found[0]["message"])
        self.assertIn("pressure", found[0]["message"])
        self.assertEqual(found[0]["location"], "parameters.pressure")

    def test_boundary_missing_deliverable(self):
        self.plan["deliverables"].append({
            "path": "appendix.pdf",
            "format": "pdf",
            "required_sections": ["Appendix"],
        })
        found = self.findings("boundary", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("appendix.pdf", found[0]["message"])

    def test_visual_symbol_sign_flip_without_justification(self):
        self.ledger["parameters"]["pressure"]["notes"] = None
        self.ledger["parameters"]["pressure"]["per_scenario"]["S2"] = -30.10
        found = self.findings("visual_symbol", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("flips sign", found[0]["message"])
        self.assertEqual(found[0]["evidence_id"], None)  # computed param
        self.assertEqual(found[0]["location"], "parameters.pressure")

    def test_visual_symbol_sign_flip_with_notes_is_ok(self):
        self.ledger["parameters"]["pressure"]["per_scenario"]["S2"] = -30.10
        self.ledger["parameters"]["pressure"]["notes"] = (
            "suction reverses sign in S2 per ASCE 7-16 Fig. 27.4-1")
        self.assertEqual(self.findings("visual_symbol", "error"), [])

    def test_visual_symbol_false_precision_is_warning(self):
        self.ledger["parameters"]["pressure"]["per_scenario"]["S2"] = \
            30.1234567
        found = self.findings("visual_symbol", "warning")
        self.assertEqual(len(found), 1)
        self.assertIn("decimal places", found[0]["message"])

    def test_visual_symbol_six_decimal_places_is_ok(self):
        self.ledger["parameters"]["pressure"]["per_scenario"]["S2"] = \
            30.123456
        self.assertEqual(self.findings("visual_symbol"), [])

    def test_units_unknown_parameter_unit(self):
        self.ledger["parameters"]["wind_speed"]["unit"] = "furlongs"
        found = self.findings("units_coordinates", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("furlongs", found[0]["message"])

    def test_units_calculation_unit_check_fail(self):
        self.ledger["calculations"][0]["unit_check"] = "fail"
        found = self.findings("units_coordinates", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("calc-1", found[0]["message"])

    def test_units_calculation_unit_check_not_run(self):
        self.ledger["calculations"][0]["unit_check"] = "not_run"
        found = self.findings("units_coordinates", "error")
        self.assertEqual(len(found), 1)

    def test_units_table_unit_wrong_dimensions(self):
        table = self.deliverables["calc-report.pdf"]["tables"]["pressures"]
        table["units"] = ["kip"]
        found = self.findings("units_coordinates", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("pressure", found[0]["message"])

    def test_units_table_unit_convertible_but_different_is_warning(self):
        table = self.deliverables["calc-report.pdf"]["tables"]["pressures"]
        table["units"] = ["kPa"]
        found = self.findings("units_coordinates", "warning")
        self.assertEqual(len(found), 1)
        self.assertEqual(self.findings("units_coordinates", "error"), [])

    def test_standards_register_row_missing_clause(self):
        self.ledger["register"][0]["clause"] = ""
        found = self.findings("standards_tables", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("clause", found[0]["message"])
        self.assertEqual(found[0]["location"], "register[0]")

    def test_standards_register_row_missing_document(self):
        self.ledger["register"][1]["document"] = None
        found = self.findings("standards_tables", "error")
        self.assertTrue(any("document" in f["message"] for f in found))

    def test_standards_calculation_without_reference(self):
        self.ledger["calculations"][0]["equations_or_reference"] = []
        found = self.findings("standards_tables", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("calc-1", found[0]["message"])

    def test_standards_family_without_register_row(self):
        self.ledger["register"][1]["items"] = []
        found = self.findings("standards_tables", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("shear-check", found[0]["message"])

    def test_format_mismatch(self):
        self.deliverables["calc-report.pdf"]["format"] = "xlsx"
        found = self.findings("format", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("xlsx", found[0]["message"])
        self.assertIn("pdf", found[0]["message"])

    def test_format_missing_required_section(self):
        self.deliverables["calc-report.pdf"]["sections"] = ["Method"]
        found = self.findings("format", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("Results", found[0]["message"])
        self.assertEqual(found[0]["location"], "calc-report.pdf")

    def test_finding_shape(self):
        self.ledger["calculations"][0]["unit_check"] = "fail"
        found = run_critic(self.ledger, self.deliverables, self.plan)
        self.assertEqual(len(found), 1)
        self.assertEqual(
            set(found[0]),
            {"check_class", "severity", "location", "evidence_id",
             "message"},
        )
        self.assertIn(found[0]["severity"], ("error", "warning"))

    def test_deep_copied_fixture_is_independent(self):
        other = copy.deepcopy(self.ledger)
        other["parameters"]["wind_speed"]["unit"] = "furlongs"
        self.assertEqual(run_critic(
            self.ledger, self.deliverables, self.plan), [])


if __name__ == "__main__":
    unittest.main()
