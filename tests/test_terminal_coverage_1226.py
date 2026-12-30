"""Regression tests: DG_TERMINAL_COVERAGE_MISSING for hyphenated terms.

Root cause (ple-batch-1225, T25): the plan term is extracted as 'tie-in'
(hyphen intact) but ledger text is tokenized on non-alphanumerics, so
'tie-in' never appears in the token set and NO ledger record shape could
satisfy the gate -- repair rounds went 1->1 without converging.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ple.quality.delivery_gate import (  # noqa: E402
    check_branch_terminal_coverage,
    extract_terminal_requirements,
    repair_prompt,
)

PLAN = {"constraints": ["Each tie-in shall be connected and verified "
                        "before handover."]}


class HyphenatedTermCoverage(unittest.TestCase):
    def test_term_extracted_with_hyphen(self):
        self.assertIn("tie-in", extract_terminal_requirements(PLAN))

    def test_per_connection_record_clears_gate(self):
        # Exact shape the repair guidance tells the worker to write.
        ledger = {"register": [{
            "key": "tie-in_connected",
            "check": "tie-in connected coverage",
            "value": "4/4",
            "conclusion": "pass",
        }]}
        self.assertEqual(check_branch_terminal_coverage(PLAN, ledger), [])

    def test_underscore_and_connected_total_shape_clears(self):
        ledger = {"register": [{
            "key": "tie_in_connected",
            "check": "tie-in connections connected",
            "connected": 4,
            "total": 4,
        }]}
        self.assertEqual(check_branch_terminal_coverage(PLAN, ledger), [])

    def test_no_record_still_errors(self):
        ledger = {"register": [{
            "key": "flush_velocity", "check": "flush velocity",
            "value": "5.1", "conclusion": "pass",
        }]}
        issues = check_branch_terminal_coverage(PLAN, ledger)
        self.assertEqual([i["code"] for i in issues],
                         ["DG_TERMINAL_COVERAGE_MISSING"])

    def test_shortfall_still_errors(self):
        ledger = {"register": [{
            "key": "tie-in_connected",
            "check": "tie-in connected coverage",
            "value": "2/4",
            "conclusion": "fail",
        }]}
        issues = check_branch_terminal_coverage(PLAN, ledger)
        self.assertEqual([i["code"] for i in issues],
                         ["DG_TERMINAL_COVERAGE_SHORTFALL"])

    def test_scattered_tokens_do_not_match(self):
        # 'tie' and 'in' far apart must not count as the term.
        ledger = {"register": [{
            "key": "tie_breaker",
            "check": "tie breaker rating in amps, connected coverage",
            "value": "4/4",
            "conclusion": "pass",
        }]}
        issues = check_branch_terminal_coverage(PLAN, ledger)
        self.assertEqual([i["code"] for i in issues],
                         ["DG_TERMINAL_COVERAGE_MISSING"])

    def test_repair_guidance_gives_exact_shape(self):
        issues = check_branch_terminal_coverage(PLAN, {"register": []})
        prompt = repair_prompt(issues, plan=PLAN, ledger={"register": []})
        self.assertIn('"key": "tie-in_connected"', prompt)
        self.assertIn('"check": "tie-in connected coverage"', prompt)
        self.assertIn("<connected>/<total>", prompt)

    def test_plain_term_regression(self):
        plan = {"constraints": ["All 6 branches shall be connected."]}
        ledger = {"register": [{
            "key": "branch_connected",
            "check": "branch connected coverage",
            "value": "6/6",
            "conclusion": "pass",
        }]}
        self.assertEqual(check_branch_terminal_coverage(plan, ledger), [])


if __name__ == "__main__":
    unittest.main()
