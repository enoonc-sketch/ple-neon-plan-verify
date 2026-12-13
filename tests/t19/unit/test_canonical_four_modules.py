from __future__ import annotations

import unittest
from typing import Any

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


class TestCanonicalFourModules(unittest.TestCase):
    """Canonical 四模块单元测试（T17 原字节 ple.planner.* 与 ple.quality.*）。"""

    def test_parser_extracts_mep_constraints_and_deliverables(self) -> None:
        instr = (
            "Verify and generate clash-free MEP routing solution.py from hall_spec.json. "
            "Maintain clear height >= 3400 mm and separation >= 300 mm; produce report.md."
        )
        parsed = parse_instruction(instr)
        self.assertIn("verify", parsed.verbs)
        self.assertIn("generate", parsed.verbs)
        self.assertIn("solution.py", parsed.files)
        self.assertIn("hall_spec.json", parsed.files)
        self.assertIn("md", parsed.formats)
        self.assertTrue(any("3400" in c for c in parsed.constraints))
        self.assertTrue(any("300" in c for c in parsed.constraints))

    def test_dag_topological_sort_cycle_detection_and_replan(self) -> None:
        n1 = WorkNode(node_id="A", title="step a", phase="PLAN", depends_on=[], max_retries=0)
        n2 = WorkNode(node_id="B", title="step b", phase="WORK", depends_on=["A"])
        n3 = WorkNode(node_id="C", title="step c", phase="VERIFY", depends_on=["B"])
        dag = WorkDAG([n1, n2, n3])
        self.assertEqual(dag.validate_acyclic(), ["A", "B", "C"])

        blocked = dag.mark_failed("A", "bad input")
        self.assertEqual(blocked, ["B", "C"])
        self.assertEqual(dag.get("C").status, NodeStatus.BLOCKED)

        repair = WorkNode(node_id="A_FIX", title="fix a", phase="REPAIR", depends_on=[])
        dag.inject_repair(repair, "C")
        self.assertEqual(dag.get("B").status, NodeStatus.PENDING)
        self.assertEqual(dag.get("C").status, NodeStatus.PENDING)
        self.assertIn(repair, dag.ready_queue())

        c1 = WorkNode(node_id="X", title="x", phase="WORK", depends_on=["Y"])
        c2 = WorkNode(node_id="Y", title="y", phase="WORK", depends_on=["X"])
        with self.assertRaises(CycleError):
            WorkDAG([c1, c2])

    def test_budget_manager_split_low_time_and_cancel(self) -> None:
        clock = [1000.0]
        bm = BudgetManager(total_timeout_s=3600.0, clock=lambda: clock[0])
        sp = bm.split
        self.assertIsInstance(sp, BudgetSplit)
        self.assertAlmostEqual(bm.phase_budget_s("PLAN"), 360.0)
        self.assertAlmostEqual(bm.phase_budget_s("WORK"), 2340.0)
        self.assertAlmostEqual(bm.phase_budget_s("VERIFY"), 612.0)
        self.assertAlmostEqual(bm.phase_budget_s("FINALIZE"), 288.0)
        self.assertTrue(bm.can_start_work_item(100.0))

        bm.mark_cancelled()
        self.assertTrue(bm.must_enter_finalize())
        self.assertFalse(bm.can_start_work_item(10.0))
        self.assertFalse(bm.can_start_verify())
        self.assertLessEqual(bm.safe_call_timeout_s(120.0, "FINALIZE"), 120.0)

    def test_requirement_mapper_unmapped_error_and_execution(self) -> None:
        mapper = RequirementMapper()

        def _ok(_ctx: dict[str, Any]) -> tuple[bool, str]:
            return True, "verified"

        mapper.register(
            ExecutableRequirement(
                req_id="REQ-1",
                description="zero clash",
                target_artifact="solution.py",
                locator="solution.py::segments",
                mandatory=True,
                predicate=_ok,
            )
        )
        with self.assertRaises(UnmappedMandatoryRequirementError):
            mapper.register(
                ExecutableRequirement(
                    req_id="REQ-MISSING",
                    description="unmapped mandatory check",
                    target_artifact="solution.py",
                    locator="solution.py::missing",
                    mandatory=True,
                    predicate=None,
                )
            )

        results = mapper.verify_all({})
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].passed)
        self.assertEqual(RequirementMapper.mandatory_failures(results), [])


if __name__ == "__main__":
    unittest.main()
