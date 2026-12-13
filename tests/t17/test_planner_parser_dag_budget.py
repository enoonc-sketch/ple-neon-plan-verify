# tests/test_planner_parser_dag_budget.py
from __future__ import annotations

import unittest

from ple.planner.budget import BudgetManager
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction


class TestPlannerParserDagBudget(unittest.TestCase):
    def test_parser_extracts_t17_entities(self) -> None:
        instr = (
            "Verify revised shoring design per FHWA-IF-99-015, NAVFAC DM 7.02, and AISC 360. "
            "Parse soe_t17.json and check FS_p >= 1.5, FS_bond >= 2.0, DCR <= 1.0 in report.md."
        )
        parsed = parse_instruction(instr)
        self.assertEqual(parsed.discipline_hint, "geotechnical_structural")
        self.assertIn("FHWA-IF-99-015", parsed.standards)
        self.assertIn("AISC 360", parsed.standards)
        self.assertIn("soe_t17.json", parsed.files)
        self.assertIn("md", parsed.formats)
        self.assertTrue(any("FS_p" in c for c in parsed.constraints))

    def test_dag_topo_blocked_and_repair(self) -> None:
        dag = WorkDAG([
            WorkNode("N1", "Extract", "PLAN"),
            WorkNode("N2", "Solve", "WORK", depends_on=["N1"], max_retries=0),
            WorkNode("N3", "Verify", "VERIFY", depends_on=["N2"]),
            WorkNode("N4", "Finalize", "FINALIZE", depends_on=["N3"]),
        ])
        self.assertEqual(dag.validate_acyclic(), ["N1", "N2", "N3", "N4"])
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["N1"])
        dag.mark_done("N1")
        blocked = dag.mark_failed("N2", "solver error")
        self.assertEqual(blocked, ["N3", "N4"])
        self.assertEqual(dag.get("N4").status, NodeStatus.BLOCKED)

        dag.mark_done("N2")
        dag.inject_repair(WorkNode("N3R", "Repair", "REPAIR", depends_on=["N2"]), "N3")
        self.assertEqual(dag.get("N3").status, NodeStatus.PENDING)
        self.assertEqual(dag.get("N4").status, NodeStatus.PENDING)
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["N3R"])

    def test_dag_cycle_detection(self) -> None:
        with self.assertRaises(CycleError):
            WorkDAG([
                WorkNode("A", "A", "WORK", depends_on=["B"]),
                WorkNode("B", "B", "WORK", depends_on=["A"]),
            ])

    def test_budget_reserves_and_cancel(self) -> None:
        now = [0.0]
        bm = BudgetManager(total_timeout_s=1000.0, clock=lambda: now[0])
        self.assertFalse(bm.must_enter_finalize())
        self.assertTrue(bm.can_start_work_item(200.0))

        now[0] = 940.0
        self.assertTrue(bm.must_enter_finalize())
        self.assertFalse(bm.can_start_work_item(10.0))
        self.assertLessEqual(bm.safe_call_timeout_s(120.0, "FINALIZE"), 55.0)

        bm2 = BudgetManager(total_timeout_s=1000.0, clock=lambda: 10.0)
        bm2.mark_cancelled()
        self.assertTrue(bm2.must_enter_finalize())
        self.assertFalse(bm2.can_start_verify())


if __name__ == "__main__":
    unittest.main()
