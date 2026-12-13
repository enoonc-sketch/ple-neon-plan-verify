"""P4 fix 3: executable-deliverable gate, completeness, honest final.

T19 rerun scored 0: solution.py placed only 3 trunk runs (sections
missing, clashes, low coverage) while final_message claimed
clash-free / model.ifc 148 KB / reconciliation PASS. T27 claimed all
checks passed while feasible=false. The deterministic gate must run
script deliverables, verify declared outputs, flag thin scripts,
and put unresolved gaps into final limitations.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import fake_session

fake_session.ensure_env()

from ple.solve import _deliverable_gaps  # noqa: E402


def _item(path, sections=None):
    return SimpleNamespace(
        path=path, required_sections=sections or [])


class TestFix3Gate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.session = fake_session.FakeSession(
            self.root, instruction="t")

    def tearDown(self):
        self._tmp.cleanup()

    def test_script_that_produces_output_passes(self):
        (self.root / "solution.py").write_text(
            "# Room Setup\n# Routing Generation\n# Export\n"
            + "x = 1\n" * 50
            + "open('model.ifc', 'w').write('ISO-10303-21;\\n')\n")
        plan = SimpleNamespace(deliverables=[
            _item("solution.py",
                  ["Room Setup", "Routing Generation", "Export"]),
            _item("model.ifc"),
        ])
        gaps = asyncio.run(_deliverable_gaps(self.session, plan))
        self.assertEqual(gaps, [])
        self.assertTrue((self.root / "model.ifc").exists())

    def test_script_not_producing_output_is_gap(self):
        (self.root / "solution.py").write_text(
            "# Room Setup\n# Routing Generation\n# Export\n"
            + "x = 1\n" * 50
            + "print('clash-free, all checks pass')\n")
        plan = SimpleNamespace(deliverables=[
            _item("solution.py",
                  ["Room Setup", "Routing Generation", "Export"]),
            _item("model.ifc"),
        ])
        gaps = asyncio.run(_deliverable_gaps(self.session, plan))
        self.assertTrue(any("model.ifc" in g for g in gaps), gaps)

    def test_crashing_script_is_gap(self):
        (self.root / "solution.py").write_text(
            "# Setup\n" + "x = 1\n" * 20
            + "raise RuntimeError('boom')\n")
        (self.root / "model.ifc").write_text("ISO-10303-21;\n")
        plan = SimpleNamespace(deliverables=[
            _item("solution.py", ["Setup"]), _item("model.ifc")])
        gaps = asyncio.run(_deliverable_gaps(self.session, plan))
        self.assertTrue(any("does not run cleanly" in g for g in gaps),
                        gaps)

    def test_thin_script_missing_sections_is_gap(self):
        # T19 shape: a few trunk placements, declared sections absent.
        (self.root / "solution.py").write_text(
            "place('cable', 25000)\nplace('busway', 25000)\n"
            "place('chw', 25000)\n")
        (self.root / "model.ifc").write_text("ISO-10303-21;\n")
        plan = SimpleNamespace(deliverables=[
            _item("solution.py", [
                "Room and Fit-Out Setup", "MEP Routing Generation",
                "IFC4 Export and Pset Assignment"]),
            _item("model.ifc"),
        ])
        gaps = asyncio.run(_deliverable_gaps(self.session, plan))
        self.assertTrue(any("missing declared sections" in g
                            for g in gaps), gaps)
        self.assertTrue(any("too thin" in g for g in gaps), gaps)


if __name__ == "__main__":
    unittest.main()
