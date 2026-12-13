"""Canonical Four-Module Unit Tests (parser, dag, budget, requirement_mapper)."""

from __future__ import annotations

import unittest

from ple.engineering.wind_diaphragm import WindDiaphragmVerifier
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)
from ple.quality.t27_requirement_bindings import build_wind_t27_requirement_mapper


class TestCanonicalModules(unittest.TestCase):
    def test_parser_extracts_asce7_and_constraints(self) -> None:
        text = (
            "Calculate and verify roof diaphragm shear per ASCE 7-16 using wind_t27.json. "
            "Enforce >= 16 psf minimum wind load and DCR <= 1.00. Output report.pdf."
        )
        parsed = parse_instruction(text)
        self.assertIn("ASCE 7-16", parsed.standards)
        self.assertIn("wind_t27.json", parsed.files)
        self.assertIn("pdf", parsed.formats)
        self.assertIn("calculate", parsed.verbs)
        self.assertTrue(any("16 psf" in c.lower() for c in parsed.constraints))

    def test_dag_topological_order_and_ready_queue(self) -> None:
        dag = WorkDAG([
            WorkNode("W1", "Extract", phase="PLAN"),
            WorkNode("W2", "Solve", phase="WORK", depends_on=["W1"]),
            WorkNode("W3", "Verify", phase="VERIFY", depends_on=["W2"]),
        ])
        self.assertEqual(dag.validate_acyclic(), ["W1", "W2", "W3"])
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["W1"])
        dag.mark_done("W1")
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["W2"])

    def test_dag_cycle_raises_cycle_error(self) -> None:
        with self.assertRaises(CycleError):
            WorkDAG([
                WorkNode("A", "A", phase="WORK", depends_on=["B"]),
                WorkNode("B", "B", phase="WORK", depends_on=["A"]),
            ])

    def test_dag_blocked_propagation_and_replan_recover(self) -> None:
        dag = WorkDAG([
            WorkNode("W1", "Extract", phase="PLAN", max_retries=0),
            WorkNode("W2", "Solve", phase="WORK", depends_on=["W1"]),
            WorkNode("W3", "Verify", phase="VERIFY", depends_on=["W2"]),
        ])
        blocked = dag.mark_failed("W1", "parse error")
        self.assertEqual(blocked, ["W2", "W3"])
        self.assertEqual(dag.get("W2").status, NodeStatus.BLOCKED)
        dag.inject_repair(WorkNode("R1", "Repair W1", phase="REPAIR"), target_verify_node_id="W3")
        self.assertEqual(dag.get("W2").status, NodeStatus.PENDING)

    def test_budget_split_validation_and_phase_weights(self) -> None:
        split = BudgetSplit()
        self.assertAlmostEqual(split.plan, 0.10)
        self.assertAlmostEqual(split.work, 0.65)
        self.assertAlmostEqual(split.verify, 0.17)
        self.assertAlmostEqual(split.finalize, 0.08)
        mgr = BudgetManager(total_timeout_s=1000.0, split=split)
        self.assertAlmostEqual(mgr.phase_budget_s("WORK"), 650.0)

    def test_budget_manager_low_timeout_and_cancel_reserve(self) -> None:
        now = [0.0]
        mgr = BudgetManager(total_timeout_s=100.0, clock=lambda: now[0])
        self.assertFalse(mgr.must_enter_finalize())
        now[0] = 80.0
        self.assertTrue(mgr.must_enter_finalize())
        self.assertFalse(mgr.can_start_work_item(10.0))
        mgr.mark_cancelled()
        self.assertLessEqual(mgr.safe_call_timeout_s(60.0, "FINALIZE"), 20.0)

    def test_requirement_mapper_passes_complete_t27_state(self) -> None:
        mapper = build_wind_t27_requirement_mapper()
        state = {
            "report_sections": ["Section 1", "Section 2", "Section 3", "Section 4", "Appendix"],
            "wall_table_columns": ["Wall", "Shear LRFD", "Shear ASD"],
            "pdf_page_count": 9,
            "dxf_entity_count": 148,
            "dxf_has_placeholder_text": False,
            "verifier_families": {f: True for f in WindDiaphragmVerifier.REQUIRED_CHECK_FAMILIES},
        }
        results = mapper.verify_all(state)
        self.assertEqual(len(RequirementMapper.mandatory_failures(results)), 0)

    def test_requirement_mapper_raises_unmapped_mandatory_error(self) -> None:
        mapper = RequirementMapper()
        with self.assertRaises(UnmappedMandatoryRequirementError):
            mapper.register(
                ExecutableRequirement(
                    req_id="R99",
                    description="Unmapped mandatory check",
                    target_artifact="report.pdf",
                    locator="Section 9",
                    mandatory=True,
                    predicate=None,
                )
            )

    def test_requirement_mapper_detects_missing_sections(self) -> None:
        mapper = build_wind_t27_requirement_mapper()
        results = mapper.verify_all({"report_sections": [], "pdf_page_count": 0})
        failures = RequirementMapper.mandatory_failures(results)
        self.assertGreater(len(failures), 0)

    def test_requirement_mapper_catches_placeholder_dxf_and_empty_pdf(self) -> None:
        mapper = build_wind_t27_requirement_mapper()
        results = mapper.verify_all({
            "report_sections": ["Section 1", "Section 2", "Section 3", "Section 4", "Appendix"],
            "wall_table_columns": ["LRFD", "ASD"],
            "pdf_page_count": 0,
            "dxf_entity_count": 4,
            "dxf_has_placeholder_text": True,
            "verifier_families": {f: True for f in WindDiaphragmVerifier.REQUIRED_CHECK_FAMILIES},
        })
        failed_ids = {r.req_id for r in RequirementMapper.mandatory_failures(results)}
        self.assertIn("R07", failed_ids)
        self.assertIn("R08", failed_ids)


if __name__ == "__main__":
    unittest.main()
