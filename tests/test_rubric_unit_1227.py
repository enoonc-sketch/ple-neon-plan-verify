"""Regression tests: rubric sections in xlsx/dxf + unit-cap shortfall.

Root causes (ple-batch-1226b, 2026-12-26):
- T15: plan constraint "Laydown area limit 16 units" was extracted as
  terminal type 'unit' requiring 16 connected; the honest measured
  count 8 could never clear DG_TERMINAL_COVERAGE_SHORTFALL (repair
  1->1). A cap is not a connection-coverage obligation.
- T28/T29: required sections are worksheet names (WEIGHTS, Zones,
  DesignBasis, ...). The final-check OOXML extractor stripped whole
  XML tags, and a sheet name lives only in a tag attribute
  (<sheet name="WEIGHTS"/>), so existing sheets were invisible and
  the errors could not be cleared by adding/renaming sheets. The
  repair guidance also only said "verbatim heading", never naming
  the per-format landing shape (sheet tab + A1 title, DXF TEXT).
"""
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ple.quality.artifact_check import _ooxml_extract_command  # noqa: E402
from ple.quality.delivery_gate import (  # noqa: E402
    check_branch_terminal_coverage,
    check_deliverable_landing,
    extract_terminal_requirements,
    repair_prompt,
)

CAP_PLAN = {"constraints": [
    "Maximum 8 active gangs simultaneously",
    "Laydown area limit 16 units",
    "Strict 1 zone-lift at a time per zone",
]}


def _xlsx(path, sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, a1 in sheets:
        ws = wb.create_sheet(name)
        ws["A1"] = a1
        ws["A2"] = "substantive rows"
        ws["A3"] = 42
    wb.save(path)


class UnitCapIsNotCoverage(unittest.TestCase):
    def test_laydown_limit_not_a_unit_requirement(self):
        reqs = extract_terminal_requirements(CAP_PLAN)
        self.assertNotIn("unit", reqs)

    def test_honest_below_cap_count_clears(self):
        ledger = {"register": [{
            "key": "unit_connected", "check": "unit connected coverage",
            "value": "8/16", "conclusion": "pass",
        }, {
            "key": "zone_connected", "check": "zone connected coverage",
            "value": "1/1", "conclusion": "pass",
        }]}
        codes = [i["code"] for i in
                 check_branch_terminal_coverage(CAP_PLAN, ledger)]
        self.assertNotIn("DG_TERMINAL_COVERAGE_SHORTFALL", codes)

    def test_real_requirement_still_shortfalls(self):
        plan = {"constraints": ["Connect all 16 units before handover."]}
        self.assertEqual(
            extract_terminal_requirements(plan)["unit"]["expected_count"], 16)
        ledger = {"register": [{
            "key": "unit_connected", "check": "unit connected coverage",
            "value": "8/16", "conclusion": "pass",
        }]}
        codes = [i["code"] for i in
                 check_branch_terminal_coverage(plan, ledger)]
        self.assertIn("DG_TERMINAL_COVERAGE_SHORTFALL", codes)

    def test_cap_phrasings_skipped_but_plain_count_kept(self):
        for text in ("maximum of 12 branch lines",
                     "12 branch lines maximum",
                     "at most 12 branch lines",
                     "branch line cap of 12 lines"):
            reqs = extract_terminal_requirements({"constraints": [text]})
            self.assertNotIn("branch", reqs, text)
            self.assertNotIn("line", reqs, text)
        reqs = extract_terminal_requirements(
            {"constraints": ["12 branch lines shall be connected"]})
        self.assertTrue(reqs)

    def test_unrelated_limit_elsewhere_does_not_suppress(self):
        plan = {"constraints": [
            "Ground bearing limit 2000 psf; connect all 16 units."]}
        self.assertEqual(
            extract_terminal_requirements(plan)["unit"]["expected_count"], 16)


class RubricSectionLanding(unittest.TestCase):
    def _plan(self, path, sections):
        return {"deliverables": [{
            "path": path, "required_sections": sections}]}

    def test_xlsx_sheet_name_visible_to_final_extractor(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "seismic_calculations.xlsx")
            _xlsx(p, [("WEIGHTS", "seismic weight"), ("WALL_FORCES", "x")])
            out = subprocess.run(
                _ooxml_extract_command(shlex.quote(p)),
                shell=True, capture_output=True, text=True).stdout
            self.assertIn("WEIGHTS", out)
            self.assertIn("WALL_FORCES", out)

    def test_xlsx_missing_then_fixed_clears_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "deck_design.xlsx")
            secs = ["Zones", "DesignBasis", "BOM"]
            _xlsx(p, [("Sheet1", "deck")])
            state = [{"path": p, "exists": True, "non_empty": True,
                      "sections_missing": secs}]
            issues = check_deliverable_landing(self._plan(p, secs), state)
            self.assertIn("DG_RUBRIC_SECTION_MISSING",
                          [i["code"] for i in issues])
            _xlsx(p, [(s, s) for s in secs])
            state = [{"path": p, "exists": True, "non_empty": True,
                      "sections_missing": []}]
            issues = check_deliverable_landing(self._plan(p, secs), state)
            self.assertNotIn("DG_RUBRIC_SECTION_MISSING",
                             [i["code"] for i in issues])

    def test_dxf_text_section_clears_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "diaphragm_plan.dxf")
            secs = ["EW Loading Plan", "NS Loading Plan"]
            Path(p).write_text("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
            state = [{"path": p, "exists": True, "non_empty": True,
                      "sections_missing": []}]
            issues = check_deliverable_landing(self._plan(p, secs), state)
            self.assertIn("DG_RUBRIC_SECTION_MISSING",
                          [i["code"] for i in issues])
            Path(p).write_text(
                "0\nSECTION\n2\nENTITIES\n0\nTEXT\n1\nEW Loading Plan\n"
                "0\nTEXT\n1\nNS Loading Plan\n0\nENDSEC\n0\nEOF\n")
            issues = check_deliverable_landing(self._plan(p, secs), state)
            self.assertNotIn("DG_RUBRIC_SECTION_MISSING",
                             [i["code"] for i in issues])

    def test_repair_guidance_names_exact_sheet_and_text_shapes(self):
        issues = [
            {"severity": "error", "code": "DG_RUBRIC_SECTION_MISSING",
             "location": "deck_design.xlsx",
             "message": "deliverable 'deck_design.xlsx' is missing "
                        "required rubric sections: Zones, DesignBasis"},
            {"severity": "error", "code": "DG_RUBRIC_SECTION_MISSING",
             "location": "diaphragm_plan.dxf",
             "message": "deliverable 'diaphragm_plan.dxf' is missing "
                        "required rubric sections: EW Loading Plan"},
            {"severity": "error", "code": "DG_RUBRIC_SECTION_MISSING",
             "location": "design_basis.md",
             "message": "deliverable 'design_basis.md' is missing "
                        "required rubric sections: Governing Wall Line Checks"},
        ]
        prompt = repair_prompt(issues)
        self.assertIn("worksheet tab to exactly 'Zones'", prompt)
        self.assertIn("cell A1", prompt)
        self.assertIn("TEXT or MTEXT entity", prompt)
        self.assertIn("'EW Loading Plan'", prompt)
        self.assertIn("Governing Wall Line Checks", prompt)
        self.assertIn("EXACT file path", prompt)


if __name__ == "__main__":
    unittest.main()
