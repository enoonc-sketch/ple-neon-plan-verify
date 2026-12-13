"""P4 fix 4: register recall, numeric self-check, structure, cost.

T09 scored 0.075 with complete parseable deliverables: register
recall 0.36, hard compliance 0/22, declared cost $181,500 vs
$111,008 recognised, declared headers/sheets/JSON not recognised,
and the harness's own format check false-flagged xlsx/dxf/md.
"""

import asyncio
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

import fake_session

fake_session.ensure_env()

from ple.quality.artifact_check import ArtifactFinalizer  # noqa: E402
from ple.quality.deliverable_check import (  # noqa: E402
    TraceStatus,
    verify_deliverable,
)
from ple.quality.register_gate import (  # noqa: E402
    cost_consistency_gaps,
    extract_check_families,
    register_coverage_gaps,
    self_check_gaps,
    structure_gaps,
)
from ple.solve import _deliverable_gaps  # noqa: E402

CONSTRAINTS = [
    "ampacity_and_thermal",
    "voltage_drop_budget",
    "termination_limit",
    "egc_proportional_scaling",
]


def _item(path, sections=None, fmt="", verification=""):
    return SimpleNamespace(
        path=path, required_sections=sections or [], format=fmt,
        verification=verification)


class TestRegisterGatePure(unittest.TestCase):
    def test_extract_families(self):
        fams = extract_check_families(
            "checks: ampacity_and_thermal, voltage_drop_budget; "
            "file wire_schedule.csv")
        self.assertIn("ampacity_and_thermal", fams)
        self.assertIn("voltage_drop_budget", fams)

    def test_register_recall_gap(self):
        # T09 shape: 1 of 4 families present, rows too few.
        gaps = register_coverage_gaps(
            "ampacity_and_thermal,120,100,pass", 1, CONSTRAINTS)
        self.assertTrue(any("voltage_drop_budget" in g for g in gaps), gaps)
        self.assertTrue(any("row" in g for g in gaps), gaps)

    def test_register_full_coverage_passes(self):
        text = "\n".join(f"{c},1,2,pass" for c in CONSTRAINTS)
        self.assertEqual(
            register_coverage_gaps(text, 4, CONSTRAINTS), [])

    def test_self_check_needs_numbers(self):
        gaps = self_check_gaps(
            ["all checks pass, ampacity_and_thermal ok"], CONSTRAINTS)
        self.assertTrue(gaps)
        good = "\n".join(f"{c}: measured 3.1 vs limit 5.0 pass"
                         for c in CONSTRAINTS)
        self.assertEqual(self_check_gaps([good], CONSTRAINTS), [])

    def test_structure_csv_header_and_xlsx_sheets_and_md_json(self):
        gaps = structure_gaps(
            "wire.csv", "csv", ["circuit_id", "voltage_drop_pct"],
            {"header": ["circuit", "size"], "text": ""})
        self.assertTrue(any("voltage_drop_pct" in g for g in gaps), gaps)
        gaps = structure_gaps(
            "calc.xlsx", "xlsx", ["front_sheet", "cost_ledger"],
            {"sheets": ["Sheet1"], "text": "front_sheet cost_ledger"})
        self.assertTrue(any("cost_ledger" in g for g in gaps), gaps)
        gaps = structure_gaps(
            "basis.md", "md", ["Codes of Record"],
            {"text": "# Basis\nno json here"},
            verification="must contain a JSON block")
        self.assertTrue(any("json" in g.lower() for g in gaps), gaps)
        self.assertEqual(structure_gaps(
            "basis.md", "md", ["Codes of Record"],
            {"text": "# Codes of Record\n```json\n{\"a\": 1}\n```"},
            verification="JSON block"), [])

    def test_cost_mismatch_gap(self):
        extracted = {"calc.csv": {"rows": [
            ["item", "amount"], ["conductor", 60000],
            ["termination", 30000], ["duct", 21008],
            ["package total", 181500]]}}
        gaps = cost_consistency_gaps(extracted)
        self.assertTrue(any("181,500" in g for g in gaps), gaps)
        extracted["calc.csv"]["rows"][-1][1] = 111008
        self.assertEqual(cost_consistency_gaps(extracted), [])


class TestFormatFalsePositives(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.session = fake_session.FakeSession(
            self.root, instruction="t")

    def tearDown(self):
        self._tmp.cleanup()

    def test_md_verifier_passes_normal_markdown(self):
        p = self.root / "design_basis.md"
        p.write_text("# Codes of Record\n\n```json\n{\"a\": 1}\n```\n",
                     encoding="utf-8")
        result = verify_deliverable(p, required_sections=["Codes of Record"])
        self.assertEqual(result.status, TraceStatus.PASS, result)

    def test_artifact_format_xlsx_dxf_md_not_mismatch(self):
        with zipfile.ZipFile(self.root / "calc_book.xlsx", "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("xl/workbook.xml",
                       '<workbook><sheets>'
                       '<sheet name="cost_ledger"/></sheets></workbook>')
        (self.root / "plan.dxf").write_text(
            "  0\nSECTION\n  2\nENTITIES\n  0\nENDSEC\n  0\nEOF\n")
        (self.root / "basis.md").write_text("# 基准\nUnicode text\n",
                                            encoding="utf-8")
        plan = SimpleNamespace(deliverables=[
            _item("calc_book.xlsx", fmt="xlsx"),
            _item("plan.dxf", fmt="dxf"),
            _item("basis.md", fmt="md"),
        ])
        results = asyncio.run(
            ArtifactFinalizer(self.session, plan).check_all())
        for result in results:
            self.assertTrue(result.format_ok, result)


class TestFix4GateIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.session = fake_session.FakeSession(
            self.root, instruction="t")

    def tearDown(self):
        self._tmp.cleanup()

    def test_t09_shape_produces_gaps(self):
        (self.root / "constraint_register.csv").write_text(
            "family,measured,limit,result\n"
            "ampacity_and_thermal,120,100,pass\n")
        (self.root / "wire_schedule.csv").write_text(
            "circuit,size\nB-01,12\n")
        (self.root / "design_basis.md").write_text("# Basis\n")
        plan = SimpleNamespace(deliverables=[
            _item("constraint_register.csv", fmt="csv"),
            _item("wire_schedule.csv",
                  ["circuit_id", "voltage_drop_pct"], fmt="csv"),
            _item("design_basis.md", ["Codes of Record"], fmt="md",
                  verification="contains JSON block"),
        ])
        gaps = asyncio.run(_deliverable_gaps(
            self.session, plan, CONSTRAINTS))
        joined = "\n".join(gaps)
        self.assertIn("voltage_drop_budget", joined)
        self.assertIn("voltage_drop_pct", joined)
        self.assertIn("Codes of Record", joined)

    def test_complete_deliverables_pass(self):
        rows = "\n".join(
            f"{c},3.1,5.0,pass" for c in CONSTRAINTS)
        (self.root / "constraint_register.csv").write_text(
            "family,measured,limit,result\n" + rows + "\n")
        (self.root / "wire_schedule.csv").write_text(
            "circuit_id,voltage_drop_pct\nB-01,3.1\n")
        (self.root / "design_basis.md").write_text(
            "# Codes of Record\n```json\n{\"a\": 1}\n```\n")
        plan = SimpleNamespace(deliverables=[
            _item("constraint_register.csv", fmt="csv"),
            _item("wire_schedule.csv",
                  ["circuit_id", "voltage_drop_pct"], fmt="csv"),
            _item("design_basis.md", ["Codes of Record"], fmt="md",
                  verification="contains JSON block"),
        ])
        gaps = asyncio.run(_deliverable_gaps(
            self.session, plan, CONSTRAINTS))
        self.assertEqual(gaps, [])


if __name__ == "__main__":
    unittest.main()
