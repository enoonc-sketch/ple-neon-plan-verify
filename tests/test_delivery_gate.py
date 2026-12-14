"""Unit tests for pre-delivery execution gates in `ple.quality.delivery_gate`.

All tests are pure standard-library and deterministic (no model calls,
no network, no hardcoded task IDs). They verify:

- Plan-driven terminal requirement extraction (`each` / `every` / `all N` /
  counted generic nouns) independent of `task_id`.
- Branch / terminal coverage gating: missing evidence blocked, partial
  3/12 coverage blocked with numeric details, complete evidence passed.
- Collision / clearance self-check gating: missing check blocked on
  routing plans, non-zero collision count (8) blocked with numeric
  details, inactive on non-routing tasks.
- Constraint-scaled ledger completeness: 16 constraints / 15 entries
  rejected, 16 / 31 passed, small plans warn only, absent ledger on
  non-applicable tasks not falsely rejected.
- `repair_prompt()` surfaces all emitted error codes.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.quality.delivery_gate import (  # noqa: E402
    check_branch_terminal_coverage,
    check_collision_self_check,
    check_ledger_completeness,
    extract_terminal_requirements,
    repair_prompt,
    run_delivery_gate,
)


def _make_plan(
    *,
    task_id=None,
    objective="",
    constraints=None,
    deliverables=None,
    verification_plan=None,
):
    return {
        "task_id": task_id,
        "objective": objective,
        "constraints": list(constraints or []),
        "deliverables": list(deliverables or []),
        "verification_plan": list(verification_plan or []),
    }


def _make_constraints(count):
    return [
        f"Constraint {idx + 1}: maintain positive safety margin."
        for idx in range(count)
    ]


def _make_ledger_with_entries(total):
    """Builds a benign ledger with exactly `total` entries across sections."""
    n_params = total // 3
    n_reg = total // 3
    n_calc = total - n_params - n_reg
    return {
        "parameters": {
            f"param_{i}": {"value": i + 1, "unit": "kPa"}
            for i in range(n_params)
        },
        "register": [
            {"key": f"check_{i}", "status": "ok"}
            for i in range(n_reg)
        ],
        "calculations": [
            {"id": f"calc_{i}", "result": i + 1}
            for i in range(n_calc)
        ],
    }


class TestTerminalExtraction(unittest.TestCase):
    def test_each_every_per_extraction(self):
        """Derives terminal nouns from each / every / per phrases."""
        plan = _make_plan(
            task_id=None,
            objective=(
                "Route distribution to each workstation and supply every bay."
            ),
            constraints=["Verify pressure drop per manifold."],
        )
        reqs = extract_terminal_requirements(plan)
        self.assertIn("workstation", reqs)
        self.assertIn("bay", reqs)
        self.assertIn("manifold", reqs)

    def test_all_n_extraction(self):
        """Derives terminal types and counts from `all N` phrases."""
        plan = _make_plan(
            task_id="arbitrary-custom-id-42",
            constraints=[
                "Connect all 12 pods to the primary loop.",
                "Terminate all 4 supply headers at the riser.",
            ],
        )
        reqs = extract_terminal_requirements(plan)
        self.assertEqual(reqs["pod"]["expected_count"], 12)
        self.assertEqual(reqs["header"]["expected_count"], 4)

    def test_counted_generic_nouns_extraction(self):
        """Derives counts from `<N> [modifier] <generic noun>` phrases."""
        plan = _make_plan(
            task_id=None,
            constraints=[
                "Serve 12 branch lines and 6 terminal nodes.",
                "Balance flow across 8 distribution manifolds.",
            ],
        )
        reqs = extract_terminal_requirements(plan)
        self.assertEqual(reqs["line"]["expected_count"], 12)
        self.assertEqual(reqs["node"]["expected_count"], 6)
        self.assertEqual(reqs["manifold"]["expected_count"], 8)

    def test_extraction_does_not_depend_on_task_id(self):
        """Identical plan text yields identical requirements for any task_id."""
        constraints = ["Connect all 12 rows to the primary distribution bus."]
        reqs_none = extract_terminal_requirements(
            _make_plan(task_id=None, constraints=constraints)
        )
        reqs_a = extract_terminal_requirements(
            _make_plan(task_id="task-alpha", constraints=constraints)
        )
        reqs_b = extract_terminal_requirements(
            _make_plan(task_id="unrelated-999", constraints=constraints)
        )
        self.assertEqual(reqs_none, reqs_a)
        self.assertEqual(reqs_a, reqs_b)
        self.assertEqual(reqs_none["row"]["expected_count"], 12)


class TestBranchTerminalCoverage(unittest.TestCase):
    def setUp(self):
        self.plan = _make_plan(
            constraints=["Connect all 12 rows to the feeder."]
        )

    def test_missing_evidence_blocked(self):
        """Non-connection parameters alone do not satisfy terminal coverage."""
        ledger = {
            "parameters": {"row_spacing": {"value": 1.5, "unit": "m"}},
            "register": [],
            "calculations": [],
        }
        issues = check_branch_terminal_coverage(self.plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "error")
        self.assertEqual(issues[0]["code"], "DG_TERMINAL_COVERAGE_MISSING")
        self.assertIn("12", issues[0]["message"])

    def test_partial_coverage_3_of_12_blocked_with_numbers(self):
        """Partial coverage (3/12) is blocked and reports both numbers."""
        ledger = {
            "parameters": {},
            "register": [
                {"key": "row_coverage", "connected": 3, "total": 12}
            ],
            "calculations": [],
        }
        issues = check_branch_terminal_coverage(self.plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "error")
        self.assertEqual(issues[0]["code"], "DG_TERMINAL_COVERAGE_SHORTFALL")
        self.assertIn("3/12", issues[0]["message"])
        self.assertIn("12", issues[0]["message"])

    def test_partial_coverage_ratio_string_blocked(self):
        """Partial coverage recorded as an a/b ratio string is also blocked."""
        ledger = {
            "parameters": {},
            "register": [
                {"key": "row_connection_status", "result": "3/12"}
            ],
            "calculations": [],
        }
        issues = check_branch_terminal_coverage(self.plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["code"], "DG_TERMINAL_COVERAGE_SHORTFALL")
        self.assertIn("3/12", issues[0]["message"])

    def test_complete_evidence_passes(self):
        """Full 12/12 connection evidence passes with no issues."""
        ledger = {
            "parameters": {},
            "register": [
                {"key": "row_coverage", "connected": 12, "total": 12}
            ],
            "calculations": [],
        }
        issues = check_branch_terminal_coverage(self.plan, ledger)
        self.assertEqual(issues, [])


class TestCollisionSelfCheck(unittest.TestCase):
    def setUp(self):
        self.routing_plan = _make_plan(
            objective=(
                "Complete pipe routing with zero collision and 25 mm "
                "minimum clearance."
            )
        )

    def test_missing_collision_check_blocked(self):
        """Routing plan without numeric collision/clearance evidence fails."""
        ledger = {
            "parameters": {"pipe_diameter": {"value": 100, "unit": "mm"}},
            "register": [],
            "calculations": [],
        }
        issues = check_collision_self_check(self.routing_plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "error")
        self.assertEqual(issues[0]["code"], "DG_COLLISION_CHECK_MISSING")

    def test_nonzero_collision_count_8_blocked_with_value(self):
        """collision_count=8 is blocked and includes the numeric count."""
        ledger = {
            "parameters": {},
            "register": [
                {"key": "geometry_clash_check", "collision_count": 8}
            ],
            "calculations": [],
        }
        issues = check_collision_self_check(self.routing_plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "error")
        self.assertEqual(issues[0]["code"], "DG_COLLISION_NONZERO")
        self.assertIn("8", issues[0]["message"])

    def test_zero_collisions_and_positive_clearance_passes(self):
        """Zero collisions and non-negative clearance pass the gate."""
        ledger = {
            "parameters": {},
            "register": [
                {
                    "key": "geometry_clash_check",
                    "collision_count": 0,
                    "min_clearance": 30,
                }
            ],
            "calculations": [],
        }
        issues = check_collision_self_check(self.routing_plan, ledger)
        self.assertEqual(issues, [])

    def test_non_routing_task_inactive(self):
        """Tasks without routing/clearance language do not activate the gate."""
        plan = _make_plan(
            objective="Compute steady-state heat balance and write summary.",
            constraints=["Ambient temperature is 30 C."],
        )
        self.assertEqual(check_collision_self_check(plan, {}), [])
        populated = {
            "parameters": {"ambient_temp": {"value": 30, "unit": "C"}},
            "register": [{"key": "heat_balance", "status": "ok"}],
            "calculations": [],
        }
        self.assertEqual(check_collision_self_check(plan, populated), [])


class TestLedgerCompleteness(unittest.TestCase):
    def test_16_constraints_15_entries_rejected(self):
        """16 constraints with 15 ledger entries fails with an error."""
        plan = _make_plan(constraints=_make_constraints(16))
        ledger = _make_ledger_with_entries(15)
        issues = check_ledger_completeness(plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "error")
        self.assertEqual(issues[0]["code"], "DG_LEDGER_INCOMPLETE")
        self.assertIn("15", issues[0]["message"])
        self.assertIn("16", issues[0]["message"])

    def test_16_constraints_31_entries_passes(self):
        """16 constraints with 31 ledger entries passes."""
        plan = _make_plan(constraints=_make_constraints(16))
        ledger = _make_ledger_with_entries(31)
        issues = check_ledger_completeness(plan, ledger)
        self.assertEqual(issues, [])

    def test_small_plan_warns_only(self):
        """Plans with 5..9 constraints emit only a warning, never an error."""
        plan = _make_plan(constraints=_make_constraints(6))
        ledger = _make_ledger_with_entries(3)
        issues, report = run_delivery_gate(plan, ledger)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "warning")
        self.assertEqual(issues[0]["code"], "DG_LEDGER_SPARSE")
        self.assertIn("PASS (0 error(s), 1 warning(s))", report[0])

    def test_no_ledger_does_not_false_positive(self):
        """Absent or empty ledger on a small non-routing plan is not blocked."""
        plan = _make_plan(
            objective="Summarize experimental readings into a report.",
            constraints=_make_constraints(3),
        )
        for empty_ledger in (None, {}):
            issues, report = run_delivery_gate(plan, empty_ledger)
            self.assertEqual(issues, [])
            self.assertIn("PASS (0 error(s), 0 warning(s))", report[0])


class TestRepairPrompt(unittest.TestCase):
    def test_empty_issues_returns_empty_string(self):
        self.assertEqual(repair_prompt([]), "")

    def test_repair_prompt_includes_error_codes(self):
        """repair_prompt lists every blocking error code from the gate."""
        constraints = _make_constraints(14) + [
            "Connect all 12 rows to the feeder.",
            "Complete pipe routing with zero collision.",
        ]
        plan = _make_plan(constraints=constraints)
        ledger = {
            "parameters": {},
            "register": [
                {"key": "row_coverage", "connected": 3, "total": 12},
                {"key": "geometry_clash_check", "collision_count": 8},
            ],
            "calculations": [],
        }
        issues, report = run_delivery_gate(plan, ledger)
        self.assertIn("FAIL", report[0])

        codes = {issue["code"] for issue in issues}
        self.assertIn("DG_TERMINAL_COVERAGE_SHORTFALL", codes)
        self.assertIn("DG_COLLISION_NONZERO", codes)
        self.assertIn("DG_LEDGER_INCOMPLETE", codes)

        prompt = repair_prompt(issues)
        self.assertIn("DG_TERMINAL_COVERAGE_SHORTFALL", prompt)
        self.assertIn("DG_COLLISION_NONZERO", prompt)
        self.assertIn("DG_LEDGER_INCOMPLETE", prompt)
        self.assertIn("3/12", prompt)
        self.assertIn("8", prompt)


if __name__ == "__main__":
    unittest.main()
