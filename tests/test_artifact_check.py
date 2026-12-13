"""Tests for ple.artifact_check (WP2-5).

Uses FakeSession backed by a real temporary directory, so exec / ls /
file / grep run for real against files on disk. The plan_schema module
(WP2-1) has not landed yet, so the tests define stand-in Deliverable /
TaskPlan dataclasses with the same interface the task specifies; the
finalizer only duck-types the plan at runtime.
"""

import asyncio
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path

import fake_session

fake_session.ensure_env()

from ple.artifact_check import ArtifactFinalizer, CheckResult  # noqa: E402


@dataclass
class Deliverable:
    """Stand-in for WP2-1's Deliverable (same interface)."""

    path: str
    format: str
    required_sections: list = field(default_factory=list)
    verification: str = ""
    source_files: list = field(default_factory=list)


@dataclass
class TaskPlan:
    """Stand-in for WP2-1's TaskPlan (same interface)."""

    deliverables: list = field(default_factory=list)
    method: str = ""
    assumptions: list = field(default_factory=list)
    unresolved_questions: list = field(default_factory=list)
    task_id: str | None = None


def run(coro):
    return asyncio.run(coro)


class TestArtifactCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.session = fake_session.FakeSession(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _check(self, plan):
        return run(ArtifactFinalizer(self.session, plan).check_all())

    def test_good_text_deliverable_passes(self):
        self._write(
            "report.md",
            "# Report\n\n## Results\nThe diaphragm shear is 12.4 kN/m.\n\n"
            "## Methods\nWind load per ASCE 7.\n",
        )
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="report.md", format="md",
                required_sections=["results", "METHODS"],
            ),
        ])
        (result,) = self._check(plan)
        self.assertTrue(result.exists)
        self.assertTrue(result.non_empty)
        self.assertTrue(result.format_ok)
        self.assertEqual(result.sections_found, ["results", "METHODS"])
        self.assertEqual(result.sections_missing, [])
        self.assertTrue(result.passed)

    def test_empty_file_fails(self):
        self._write("empty.csv", "")
        plan = TaskPlan(deliverables=[
            Deliverable(path="empty.csv", format="csv"),
        ])
        (result,) = self._check(plan)
        self.assertTrue(result.exists)
        self.assertFalse(result.non_empty)
        self.assertFalse(result.passed)

    def test_missing_file_fails(self):
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="ghost.md", format="md",
                required_sections=["Results"],
            ),
        ])
        (result,) = self._check(plan)
        self.assertFalse(result.exists)
        self.assertFalse(result.non_empty)
        self.assertFalse(result.passed)
        self.assertEqual(result.sections_found, [])
        self.assertEqual(result.sections_missing, [])
        self.assertTrue(
            any("file not found" in n for n in result.notes),
            f"notes should record the cause: {result.notes}",
        )

    def test_wrong_format_fails(self):
        # Plain text saved with a .pdf suffix: `file` says ASCII text,
        # not PDF, so the format check must fail even though the text
        # itself (via the strings fallback) contains the sections.
        self._write("fake.pdf", "Results\nMethods\n")
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="fake.pdf", format="pdf",
                required_sections=["Results", "Methods"],
            ),
        ])
        (result,) = self._check(plan)
        self.assertTrue(result.exists)
        self.assertTrue(result.non_empty)
        self.assertFalse(result.format_ok)
        self.assertFalse(result.passed)
        self.assertTrue(
            any("format mismatch" in n for n in result.notes),
            f"notes should record the mismatch: {result.notes}",
        )

    def test_missing_section_fails(self):
        self._write("partial.md", "# Report\n\n## Results\nOnly this.\n")
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="partial.md", format="md",
                required_sections=["Results", "Methods"],
            ),
        ])
        (result,) = self._check(plan)
        self.assertTrue(result.exists)
        self.assertTrue(result.non_empty)
        self.assertTrue(result.format_ok)
        self.assertEqual(result.sections_found, ["Results"])
        self.assertEqual(result.sections_missing, ["Methods"])
        self.assertFalse(result.passed)

    def test_check_all_returns_one_result_per_deliverable_in_order(self):
        self._write("a.md", "Results\n")
        plan = TaskPlan(deliverables=[
            Deliverable(path="a.md", format="md",
                        required_sections=["Results"]),
            Deliverable(path="gone.md", format="md"),
            Deliverable(path="a.md", format="md"),
        ])
        results = self._check(plan)
        self.assertEqual(
            [r.path for r in results], ["a.md", "gone.md", "a.md"]
        )
        self.assertEqual(
            [r.passed for r in results], [True, False, True]
        )

    def test_check_is_read_only(self):
        path = self._write("report.md", "## Results\n## Methods\n")
        before = path.read_bytes()
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="report.md", format="md",
                required_sections=["Results", "Methods"],
            ),
        ])
        self._check(plan)
        self.assertEqual(path.read_bytes(), before)

    def test_passed_property(self):
        good = CheckResult(
            path="a.md", exists=True, non_empty=True, format_ok=True,
            sections_found=["Results"],
        )
        self.assertTrue(good.passed)
        self.assertFalse(CheckResult(
            path="a.md", exists=False, non_empty=False, format_ok=True,
        ).passed)
        self.assertFalse(CheckResult(
            path="a.md", exists=True, non_empty=False, format_ok=True,
        ).passed)
        self.assertFalse(CheckResult(
            path="a.md", exists=True, non_empty=True, format_ok=False,
        ).passed)
        self.assertFalse(CheckResult(
            path="a.md", exists=True, non_empty=True, format_ok=True,
            sections_missing=["Methods"],
        ).passed)
        # A skipped section check (no extractor) does not fail the item.
        skipped = CheckResult(
            path="a.png", exists=True, non_empty=True, format_ok=True,
            notes=["section check skipped: no text extractor"],
        )
        self.assertTrue(skipped.passed)

    def test_build_final_message_lists_failures_honestly(self):
        self._write("report.md", "## Results\n## Methods\n")
        self._write("empty.csv", "")
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="report.md", format="md",
                required_sections=["Results", "Methods"],
            ),
            Deliverable(path="empty.csv", format="csv"),
            Deliverable(path="ghost.md", format="md"),
        ])
        results = self._check(plan)
        finalizer = ArtifactFinalizer(self.session, plan)
        message = finalizer.build_final_message(
            "Worker computed the diaphragm shear and wrote the report.",
            results,
        )
        # The good item passes, the bad ones fail -- by name.
        self.assertIn("- report.md: PASS", message)
        self.assertIn("- empty.csv: FAIL", message)
        self.assertIn("- ghost.md: FAIL", message)
        # The worker summary is carried through.
        self.assertIn("diaphragm shear", message)
        # Failures get their own Not completed list ...
        self.assertIn("Not completed:", message)
        not_completed = message.split("Not completed:", 1)[1]
        self.assertIn("empty.csv", not_completed)
        self.assertIn("ghost.md", not_completed)
        self.assertIn("file not found", not_completed)
        # ... and nothing claims everything passed.
        self.assertNotIn("All deliverables passed", message)
        self.assertNotIn("- ghost.md: PASS", message)
        self.assertNotIn("- empty.csv: PASS", message)

    def test_build_final_message_all_pass(self):
        self._write("report.md", "## Results\n## Methods\n")
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="report.md", format="md",
                required_sections=["Results", "Methods"],
            ),
        ])
        results = self._check(plan)
        message = ArtifactFinalizer(self.session, plan).build_final_message(
            "Done.", results,
        )
        self.assertIn("- report.md: PASS", message)
        self.assertIn("All deliverables passed", message)
        self.assertNotIn("Not completed:", message)
        self.assertNotIn("FAIL", message)

    def test_build_final_message_empty_plan(self):
        plan = TaskPlan(deliverables=[])
        message = ArtifactFinalizer(self.session, plan).build_final_message(
            "Nothing to do.", [],
        )
        self.assertIn("no deliverables listed", message)
        # With no deliverables, do not claim that all passed.
        self.assertNotIn("All deliverables passed", message)


if __name__ == "__main__":
    unittest.main()
