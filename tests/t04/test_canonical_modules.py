"""Canonical Four-Module Unit Tests (parser, dag, budget, requirement_mapper) for T04."""

from __future__ import annotations

import unittest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


class TestCanonicalModules(unittest.TestCase):
    def test_parser_extracts_t04_files_formats_verbs_and_constraints(self) -> None:
        text = (
            "Calculate and verify the Data Hall 1 2N electrical takeoff and priced BOM "
            "per IEEE 1584 using sld_e101.pdf and pricing_sheet.xlsx. "
            "Enforce PDU load <= 2200 kW and DCR <= 1.00. Output data_hall_priced_bom.xlsx."
        )
        parsed = parse_instruction(text)
        self.assertIn("sld_e101.pdf", parsed.files)
        self.assertIn("pricing_sheet.xlsx", parsed.files)
        self.assertIn("data_hall_priced_bom.xlsx", parsed.files)
        self.assertIn("xlsx", parsed.formats)
        self.assertIn("calculate", parsed.verbs)
        self.assertIn("verify", parsed.verbs)
        self.assertTrue(any("1.00" in c for c in parsed.constraints))

    def test_dag_t04_seven_node_topology_and_repair_injection(self) -> None:
        dag = WorkDAG(
            [
                WorkNode("W1", "Extract SLD / Plan / Schedule", phase="PLAN"),
                WorkNode("W2", "Three-Way Reconciliation", phase="WORK", depends_on=["W1"]),
                WorkNode("W3", "2N Topology & Power Chain Audit", phase="WORK", depends_on=["W2"]),
                WorkNode("W4", "Unit & OFCI/CFCI Cost Model", phase="WORK", depends_on=["W3"]),
                WorkNode("W5", "Build Live Excel BOM", phase="WORK", depends_on=["W4"]),
                WorkNode(
                    "W6",
                    "V1-V5 Verification & Recalc",
                    phase="VERIFY",
                    depends_on=["W5"],
                    max_retries=0,
                ),
                WorkNode("W7", "Finalize BOE & Package", phase="FINALIZE", depends_on=["W6"]),
            ]
        )
        self.assertEqual(dag.validate_acyclic(), ["W1", "W2", "W3", "W4", "W5", "W6", "W7"])
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["W1"])
        for nid in ("W1", "W2", "W3", "W4", "W5"):
            dag.mark_running(nid)
            dag.mark_done(nid)
        blocked = dag.mark_failed("W6", "V1/V2/V3 veto failed on first pass")
        self.assertEqual(blocked, ["W7"])
        self.assertEqual(dag.get("W7").status, NodeStatus.BLOCKED)

        dag.inject_repair(
            WorkNode("R1_FIX_TAKEOFF_AND_UNITS", "Fix discrepancy, hangers, LF units", phase="REPAIR"),
            target_verify_node_id="W6",
        )
        self.assertIn("R1_FIX_TAKEOFF_AND_UNITS", dag.get("W6").depends_on)
        self.assertEqual(dag.get("W7").status, NodeStatus.PENDING)

    def test_dag_cycle_raises_cycle_error(self) -> None:
        with self.assertRaises(CycleError):
            WorkDAG(
                [
                    WorkNode("A", "Node A", phase="WORK", depends_on=["B"]),
                    WorkNode("B", "Node B", phase="WORK", depends_on=["A"]),
                ]
            )

    def test_budget_t04_six_hour_split_and_finalize_cap_300s(self) -> None:
        split = BudgetSplit()
        self.assertAlmostEqual(split.plan, 0.10)
        self.assertAlmostEqual(split.work, 0.65)
        self.assertAlmostEqual(split.verify, 0.17)
        self.assertAlmostEqual(split.finalize, 0.08)

        now = [0.0]
        mgr = BudgetManager(total_timeout_s=21600.0, split=split, clock=lambda: now[0])
        self.assertAlmostEqual(mgr.phase_budget_s("PLAN"), 2160.0)
        self.assertAlmostEqual(mgr.phase_budget_s("WORK"), 14040.0)
        self.assertAlmostEqual(mgr.phase_budget_s("VERIFY"), 3672.0)
        self.assertAlmostEqual(mgr.phase_budget_s("FINALIZE"), 300.0)
        self.assertFalse(mgr.must_enter_finalize())

        now[0] = 21310.0
        self.assertTrue(mgr.must_enter_finalize())
        self.assertFalse(mgr.can_start_work_item(60.0))
        mgr.mark_cancelled()
        self.assertLessEqual(mgr.safe_call_timeout_s(60.0, "FINALIZE"), 60.0)

    def test_requirement_mapper_enforces_mandatory_predicate_and_verifies(self) -> None:
        mapper = RequirementMapper()
        with self.assertRaises(UnmappedMandatoryRequirementError):
            mapper.register(
                ExecutableRequirement(
                    req_id="REQ_UNMAPPED",
                    description="Mandatory check missing predicate",
                    target_artifact="data_hall_priced_bom.xlsx",
                    locator="Tab: Executive Cost Summary",
                    mandatory=True,
                    predicate=None,
                )
            )

        mapper.register(
            ExecutableRequirement(
                req_id="REQ_ZERO_DIFF",
                description="Decimal independent recalc diff == 0.00",
                target_artifact="data_hall_priced_bom.xlsx",
                locator="Tab: Executive Cost Summary",
                mandatory=True,
                predicate=lambda b: (b.get("recalc_diff") == "0.00", f"diff={b.get('recalc_diff')}"),
            )
        )
        ok_res = mapper.verify_all({"recalc_diff": "0.00"})
        self.assertEqual(len(RequirementMapper.mandatory_failures(ok_res)), 0)
        bad_res = mapper.verify_all({"recalc_diff": "12.50"})
        self.assertEqual(len(RequirementMapper.mandatory_failures(bad_res)), 1)


if __name__ == "__main__":
    unittest.main()
