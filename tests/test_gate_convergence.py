"""Regression tests for delivery_gate convergence fixes.

Covers:
1. repair_prompt verbatim missing-section extraction + anti-spec-tampering rules.
2. Memo/docx content-volume hard gate (total char floor & per-section non-empty floor).
3. No false positives on valid concise memos or non-memo formats (xlsx/csv/json).
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from ple.quality import delivery_gate as dg


def _make_plan(path: str, required_sections: list[str]) -> dict:
    return {
        "deliverables": [
            {
                "path": path,
                "required_sections": required_sections,
            }
        ],
        "constraints": [],
    }


def _make_state(path: str, sections_missing: list[str] | None = None) -> list[dict]:
    return [
        {
            "path": path,
            "exists": True,
            "non_empty": True,
            "sections_missing": sections_missing or [],
        }
    ]


class TestRepairPromptConvergence(unittest.TestCase):
    def test_missing_sections_listed_verbatim_and_spec_edit_forbidden(self) -> None:
        issues = [
            {
                "severity": "error",
                "code": "DG_RUBRIC_SECTION_MISSING",
                "location": "deliverables/engineering_memo.md",
                "message": (
                    "deliverable 'deliverables/engineering_memo.md' is missing "
                    "required rubric sections: Executive Summary, Load Path Verification, "
                    "Sensitivity Analysis"
                ),
            }
        ]
        prompt = dg.repair_prompt(issues)
        self.assertIn("Executive Summary", prompt)
        self.assertIn("Load Path Verification", prompt)
        self.assertIn("Sensitivity Analysis", prompt)
        self.assertIn("deliverables/engineering_memo.md", prompt)
        self.assertIn("_harness/spec.json", prompt)
        self.assertIn("DO NOT modify", prompt)
        self.assertIn("read the deliverable file back", prompt.lower())

    def test_multiple_deliverables_and_deduplication(self) -> None:
        issues = [
            {
                "severity": "error",
                "code": "DG_RUBRIC_SECTION_MISSING",
                "location": "memo_a.docx",
                "message": "deliverable 'memo_a.docx' is missing required rubric sections: Alpha, Beta",
            },
            {
                "severity": "error",
                "code": "DG_RUBRIC_SECTION_MISSING",
                "location": "memo_a.docx",
                "message": "deliverable 'memo_a.docx' is missing required rubric sections: Beta, Gamma",
            },
        ]
        prompt = dg.repair_prompt(issues)
        self.assertIn("Alpha", prompt)
        self.assertIn("Beta", prompt)
        self.assertIn("Gamma", prompt)
        # Beta should appear once in the verbatim heading list
        self.assertEqual(prompt.count("verbatim heading: 'Beta'"), 1)

    def test_content_volume_guidance_in_repair_prompt(self) -> None:
        issues = [
            {
                "severity": "error",
                "code": "DG_DELIVERABLE_CONTENT_TOO_SHORT",
                "location": "memo.md",
                "message": "deliverable 'memo.md' content is too short (65 non-whitespace chars; minimum 200)",
            },
            {
                "severity": "error",
                "code": "DG_RUBRIC_SECTION_EMPTY",
                "location": "memo.md",
                "message": "deliverable 'memo.md' has empty or stub rubric sections: Method",
            },
        ]
        prompt = dg.repair_prompt(issues)
        self.assertIn("content volume", prompt.lower())
        self.assertIn("_harness/spec.json", prompt)

    def test_empty_issues_returns_empty_string(self) -> None:
        self.assertEqual(dg.repair_prompt([]), "")


class TestMemoContentVolumeGate(unittest.TestCase):
    def test_hollow_shell_title_plus_one_sentence_blocked(self) -> None:
        sections = ["Overview", "Design Basis", "Calculations", "Recommendations"]
        with tempfile.TemporaryDirectory() as tmp:
            memo_path = os.path.join(tmp, "memo.md")
            with open(memo_path, "w", encoding="utf-8") as f:
                f.write("# Technical Memo\n\nAll required sections have been completed.\n")

            plan = _make_plan(memo_path, sections)
            states = _make_state(memo_path)
            issues = dg.check_deliverable_landing(plan, states)
            codes = {i["code"] for i in issues if i["severity"] == "error"}
            self.assertIn("DG_RUBRIC_SECTION_MISSING", codes)
            self.assertIn("DG_DELIVERABLE_CONTENT_TOO_SHORT", codes)

    def test_heading_only_gaming_shell_blocked_by_section_empty(self) -> None:
        sections = ["Scope", "Methodology", "Results"]
        with tempfile.TemporaryDirectory() as tmp:
            memo_path = os.path.join(tmp, "memo.md")
            with open(memo_path, "w", encoding="utf-8") as f:
                f.write(
                    "# Scope\nTBD\n\n"
                    "# Methodology\n\n"
                    "# Results\n"
                    "Final computed margin is 1.42 with all checks passing under worst-case load "
                    "combination LC-3, verified against project governing code limits and tolerances.\n"
                )

            plan = _make_plan(memo_path, sections)
            states = _make_state(memo_path)
            issues = dg.check_deliverable_landing(plan, states)
            empty_issues = [i for i in issues if i["code"] == "DG_RUBRIC_SECTION_EMPTY"]
            self.assertEqual(len(empty_issues), 1)
            self.assertEqual(empty_issues[0]["severity"], "error")
            self.assertIn("Scope", empty_issues[0]["message"])
            self.assertIn("Methodology", empty_issues[0]["message"])
            self.assertNotIn("Results", empty_issues[0]["message"])

    def test_valid_concise_memo_passes_without_false_positive(self) -> None:
        sections = ["Overview", "Analysis", "Conclusion"]
        with tempfile.TemporaryDirectory() as tmp:
            memo_path = os.path.join(tmp, "memo.md")
            with open(memo_path, "w", encoding="utf-8") as f:
                f.write(
                    "# Overview\n"
                    "This memo summarizes the lateral diaphragm shear check for the roof assembly.\n\n"
                    "# Analysis\n"
                    "Factored wind load produces 14.2 kips peak shear, compared against 18.0 kips capacity.\n\n"
                    "# Conclusion\n"
                    "All governing load cases satisfy code limits with a utilization ratio of 0.79.\n"
                )

            plan = _make_plan(memo_path, sections)
            states = _make_state(memo_path)
            issues = dg.check_deliverable_landing(plan, states)
            errors = [i for i in issues if i["severity"] == "error"]
            self.assertEqual(errors, [])

    def test_docx_hollow_shell_blocked_via_text_extractor(self) -> None:
        sections = ["Executive Summary", "Findings", "Next Steps"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        docx_path = os.path.join(tmp.name, "report.docx")
        with open(docx_path, "wb") as fh:
            fh.write(b"PK fake docx placeholder")
        plan = _make_plan(docx_path, sections)
        states = _make_state(docx_path)
        with patch.object(
            dg,
            "_extract_deliverable_text",
            return_value=("Technical Report\n\nSee attached summary.", None),
        ):
            issues = dg.check_deliverable_landing(plan, states)
        codes = {i["code"] for i in issues if i["severity"] == "error"}
        self.assertIn("DG_RUBRIC_SECTION_MISSING", codes)
        self.assertIn("DG_DELIVERABLE_CONTENT_TOO_SHORT", codes)


if __name__ == "__main__":
    unittest.main()
