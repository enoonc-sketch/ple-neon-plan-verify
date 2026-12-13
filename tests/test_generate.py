"""Tests for ple.engineering.generate (Rev 3.0 section 13.1, M-07).

Uses synthetic fixtures only: no task files, no grader files, no
real ledger values from any trial task.
"""

import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import fake_session

fake_session.ensure_env()

from ple.engineering import generate as gen  # noqa: E402
from ple.engineering import ledger  # noqa: E402


def make_ledger():
    """A small synthetic ledger with per-scenario values."""
    lg = ledger.empty_ledger(
        "T-SYNTH", unit_system="us",
        governing_standard="ASCE/SEI 7-16")
    lg["evidence"].append(
        ledger.new_evidence("E1", "task/drawing.pdf",
                            page_or_sheet="S-1"))
    lg["parameters"]["Kzt"] = ledger.new_parameter(
        "Kzt", 1.19, "", "source", evidence_ids=["E1"])
    lg["parameters"]["qh"] = ledger.new_parameter(
        "qh", 28.75, "psf", "source", evidence_ids=["E1"])
    lg["parameters"]["shear"] = ledger.new_parameter(
        "shear", 618.88, "plf", "computed", calc_id="C1",
        per_scenario={"W01": 185.2, "W02": 618.88, "W03": 402.5})
    lg["calculations"].append(ledger.new_calculation(
        "C1", "analytic", ["Kzt", "qh"], ["ASCE 7-16 ch. 26"]))
    lg["scenarios"] = [
        {"scenario_id": "W01"},
        {"scenario_id": "W02"},
        {"scenario_id": "W03"},
    ]
    lg["register"] = [
        ledger.new_register_row(
            "ASCE 7-16", "26.5", "wind speed", 115, "mph",
            items=["design-basis"]),
    ]
    return lg


def make_spec(fmt="xlsx", path=None):
    return {
        "outputs": [{
            "path": path or f"out/results.{fmt}",
            "format": fmt,
            "title": "Synthetic results",
            "tables": [{
                "name": "Shear",
                "columns": ["Scenario", "Shear (plf)"],
                "rows": [
                    ["W01", {"ledger":
                             "parameters.shear.per_scenario.W01"}],
                    ["W02", {"ledger":
                             "parameters.shear.per_scenario.W02"}],
                    ["W03", {"ledger":
                             "parameters.shear.per_scenario.W03"}],
                ],
            }],
            "sections": [{
                "title": "Basis",
                "text": "Topographic factor Kzt is "
                        "{ledger:parameters.Kzt.value} and qh is "
                        "{ledger:parameters.qh.value} psf.",
            }],
        }]
    }


@contextlib.contextmanager
def blocked_import(name):
    """Makes ``import <name>`` raise ImportError for the block.

    Simulates a missing optional library without uninstalling
    anything; the original module is restored afterwards.
    """
    original = sys.modules.get(name)
    sys.modules[name] = None
    try:
        yield
    finally:
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original


class TestResolveLedgerPath(unittest.TestCase):
    def setUp(self):
        self.ledger = make_ledger()

    def test_parameter_value(self):
        self.assertEqual(
            gen.resolve_ledger_path(self.ledger, "parameters.Kzt.value"),
            1.19)

    def test_per_scenario_value(self):
        self.assertEqual(
            gen.resolve_ledger_path(
                self.ledger, "parameters.shear.per_scenario.W02"),
            618.88)

    def test_register_index(self):
        self.assertEqual(
            gen.resolve_ledger_path(self.ledger, "register[0].value"),
            115)

    def test_scenario_index(self):
        self.assertEqual(
            gen.resolve_ledger_path(
                self.ledger, "scenarios[1].scenario_id"),
            "W02")

    def test_missing_key_raises_key_error(self):
        with self.assertRaises(KeyError) as ctx:
            gen.resolve_ledger_path(
                self.ledger, "parameters.nope.value")
        self.assertIn("parameters.nope.value", str(ctx.exception))

    def test_missing_index_raises_key_error(self):
        with self.assertRaises(KeyError):
            gen.resolve_ledger_path(self.ledger, "register[9].value")

    def test_empty_path_raises_key_error(self):
        with self.assertRaises(KeyError):
            gen.resolve_ledger_path(self.ledger, "")


class GenerateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.outdir = Path(self.tmp.name)
        self.ledger = make_ledger()

    def tearDown(self):
        self.tmp.cleanup()

    def run_generate(self, spec):
        return gen.generate(spec, self.ledger, self.outdir)

    def read(self, rel_path):
        return (self.outdir / rel_path).read_bytes()


class TestXlsxRoundTrip(GenerateCase):
    def test_values_equal_ledger_values(self):
        import openpyxl

        result = self.run_generate(make_spec("xlsx"))
        self.assertEqual(result["fallbacks"], [])
        self.assertEqual(len(result["files"]), 1)
        record = result["files"][0]
        self.assertEqual(record["format"], "xlsx")
        path = self.outdir / record["path"]
        self.assertEqual(record["bytes"], path.stat().st_size)
        workbook = openpyxl.load_workbook(path)
        sheet = workbook["Shear"]
        self.assertEqual(sheet["A1"].value, "Scenario")
        self.assertEqual(sheet["B1"].value, "Shear (plf)")
        self.assertEqual(sheet["B2"].value, 185.2)
        self.assertEqual(sheet["B3"].value, 618.88)
        self.assertEqual(sheet["B4"].value, 402.5)

    def test_nested_parent_dirs_created(self):
        spec = make_spec("xlsx", path="deep/nested/results.xlsx")
        result = self.run_generate(spec)
        self.assertTrue((self.outdir / "deep/nested/results.xlsx").is_file())
        self.assertEqual(result["files"][0]["path"],
                         "deep/nested/results.xlsx")


class TestNoHandTypedNumbers(GenerateCase):
    def test_bare_int_rejected(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["tables"][0]["rows"][0][1] = 185
        with self.assertRaises(ValueError) as ctx:
            self.run_generate(spec)
        self.assertEqual(
            str(ctx.exception),
            "numbers must come from the ledger, not the spec")

    def test_bare_float_rejected(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["tables"][0]["rows"][0][1] = 185.2
        with self.assertRaises(ValueError) as ctx:
            self.run_generate(spec)
        self.assertEqual(
            str(ctx.exception),
            "numbers must come from the ledger, not the spec")

    def test_unresolvable_cell_path_raises_key_error(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["tables"][0]["rows"][0][1] = {
            "ledger": "parameters.shear.per_scenario.W99"}
        with self.assertRaises(KeyError):
            self.run_generate(spec)

    def test_unresolvable_section_placeholder_raises_key_error(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["sections"][0]["text"] = (
            "Missing value {ledger:parameters.nope.value}.")
        with self.assertRaises(KeyError):
            self.run_generate(spec)


class TestOtherFormats(GenerateCase):
    def test_docx_round_trip(self):
        import docx

        result = self.run_generate(make_spec("docx"))
        self.assertEqual(result["fallbacks"], [])
        path = self.outdir / result["files"][0]["path"]
        document = docx.Document(str(path))
        table = document.tables[0]
        self.assertEqual(table.rows[0].cells[0].text, "Scenario")
        self.assertEqual(table.rows[1].cells[1].text, "185.2")
        self.assertEqual(table.rows[2].cells[1].text, "618.88")
        paragraphs = "\n".join(p.text for p in document.paragraphs)
        self.assertIn("28.75", paragraphs)

    def test_dxf_contains_line_text_and_ledger_values(self):
        result = self.run_generate(make_spec("dxf"))
        text = self.read(result["files"][0]["path"]).decode("utf-8")
        self.assertIn("LINE", text)
        self.assertIn("TEXT", text)
        self.assertIn("SECTION", text)
        self.assertIn("ENTITIES", text)
        self.assertIn("TABLES", text)
        self.assertIn("618.88", text)
        self.assertIn("185.2", text)
        self.assertIn("28.75", text)

    def test_json_output(self):
        result = self.run_generate(make_spec("json"))
        payload = json.loads(
            self.read(result["files"][0]["path"]).decode("utf-8"))
        self.assertEqual(payload["title"], "Synthetic results")
        rows = payload["tables"][0]["rows"]
        self.assertEqual(rows[1][1], 618.88)
        self.assertEqual(rows[0][1], 185.2)
        self.assertIn("28.75", payload["sections"][0]["text"])

    def test_markdown_output(self):
        result = self.run_generate(make_spec("md"))
        text = self.read(result["files"][0]["path"]).decode("utf-8")
        self.assertIn("# Synthetic results", text)
        self.assertIn("| W02 | 618.88 |", text)
        self.assertIn("28.75", text)

    def test_csv_output(self):
        result = self.run_generate(make_spec("csv"))
        text = self.read(result["files"][0]["path"]).decode("utf-8")
        rows = list(csv.reader(io.StringIO(text)))
        flat = [cell for row in rows for cell in row]
        self.assertIn("618.88", flat)
        self.assertIn("185.2", flat)
        self.assertIn("Scenario", flat)

    def test_txt_output(self):
        result = self.run_generate(make_spec("txt"))
        text = self.read(result["files"][0]["path"]).decode("utf-8")
        self.assertIn("618.88", text)
        self.assertIn("28.75", text)


class TestPathSafety(GenerateCase):
    def test_absolute_and_dotdot_paths_rejected(self):
        for bad in ("/tmp/escape.xlsx", "../escape.xlsx",
                    "a/b/../../escape.xlsx", "C:\\escape.xlsx",
                    "out/../escape.xlsx"):
            spec = make_spec("xlsx", path=bad)
            with self.assertRaises(ValueError, msg=bad):
                self.run_generate(spec)

    def test_unknown_format_rejected(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["format"] = "exe"
        with self.assertRaises(ValueError):
            self.run_generate(spec)

    def test_empty_outputs_rejected(self):
        with self.assertRaises(ValueError):
            self.run_generate({"outputs": []})


class TestFallbacks(GenerateCase):
    def test_xlsx_falls_back_to_csv_when_openpyxl_missing(self):
        spec = make_spec("xlsx")
        spec["outputs"][0]["tables"].append({
            "name": "Register",
            "columns": ["Clause", "Value"],
            "rows": [["26.5", {"ledger": "register[0].value"}]],
        })
        with blocked_import("openpyxl"):
            result = self.run_generate(spec)
        self.assertEqual(len(result["files"]), 2)
        self.assertTrue(
            all(f["format"] == "csv" for f in result["files"]))
        self.assertEqual(len(result["fallbacks"]), 1)
        self.assertIn("openpyxl", result["fallbacks"][0])
        names = {f["path"] for f in result["files"]}
        self.assertIn("out/results_Shear.csv", names)
        self.assertIn("out/results_Register.csv", names)
        rows = list(csv.reader(io.StringIO(
            self.read("out/results_Shear.csv").decode("utf-8"))))
        flat = [cell for row in rows for cell in row]
        self.assertIn("618.88", flat)

    def test_docx_falls_back_to_markdown_when_docx_missing(self):
        with blocked_import("docx"):
            result = self.run_generate(make_spec("docx"))
        self.assertEqual(len(result["files"]), 1)
        self.assertEqual(result["files"][0]["format"], "md")
        self.assertEqual(len(result["fallbacks"]), 1)
        self.assertIn("python-docx", result["fallbacks"][0])
        text = self.read(result["files"][0]["path"]).decode("utf-8")
        self.assertIn("618.88", text)
        self.assertIn("28.75", text)

    def test_pdf_raises_when_reportlab_missing(self):
        with blocked_import("reportlab"):
            with self.assertRaises(RuntimeError) as ctx:
                self.run_generate(make_spec("pdf"))
        self.assertIn("reportlab", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
