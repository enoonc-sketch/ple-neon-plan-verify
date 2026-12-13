"""Unit tests for canonical four modules (T17 v3 exact bytes) under ple/ package prefix."""

from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_parser_extracts_t11_entities_and_benchmarks() -> None:
    instruction = (
        "Verify and review streetscape_t11.json per ASCE 7-22. "
        "Keep >= 1.52 m clearance and generate report.md and plant_schedule.xlsx."
    )
    parsed = parse_instruction(instruction)
    assert "verify" in parsed.verbs
    assert "review" in parsed.verbs
    assert "ASCE 7-22" in parsed.standards
    assert "streetscape_t11.json" in parsed.files
    assert "plant_schedule.xlsx" in parsed.files
    assert "json" in parsed.formats
    assert "xlsx" in parsed.formats
    assert any("1.52 m" in c for c in parsed.constraints)


def test_dag_cycle_detection_blocked_propagation_and_replan() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "PLAN", ["B"]),
                WorkNode("B", "Step B", "WORK", ["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("N1", "Parse", "PLAN"),
            WorkNode("N2", "Solve", "WORK", ["N1"]),
            WorkNode("N3", "Verify", "VERIFY", ["N2"], max_retries=0),
            WorkNode("N4", "Finalize", "FINALIZE", ["N3"]),
        ]
    )
    assert dag.validate_acyclic() == ["N1", "N2", "N3", "N4"]
    assert [n.node_id for n in dag.ready_queue()] == ["N1"]

    dag.mark_running("N1")
    dag.mark_done("N1")
    dag.mark_running("N2")
    dag.mark_done("N2")
    dag.mark_running("N3")
    blocked = dag.mark_failed("N3", "Gate 2 violation")
    assert blocked == ["N4"]
    assert dag.get("N4").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("R1", "Fix geometry", "REPAIR", ["N2"]), target_verify_node_id="N3")
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]
    assert dag.get("N4").status == NodeStatus.PENDING


def test_budget_manager_split_verify_reserve_and_cancel() -> None:
    now = [1000.0]

    def fake_clock() -> float:
        return now[0]

    split = BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08)
    bm = BudgetManager(total_timeout_s=21600.0, split=split, clock=fake_clock)
    assert bm.phase_budget_s("PLAN") == 2160.0
    assert bm.phase_budget_s("WORK") == 14040.0
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == 300.0
    assert bm.can_start_work_item(estimated_s=300.0) is True

    now[0] += 18000.0
    assert bm.can_start_work_item(estimated_s=60.0) is False
    assert bm.can_start_verify(estimated_s=60.0) is True

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.safe_call_timeout_s(requested_s=30.0, phase="FINALIZE") <= 30.0


def test_requirement_mapper_unmapped_error_and_evaluation() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R1",
                description="Mandatory check without predicate",
                target_artifact="a.json",
                locator="root",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="R1",
            description="Mandatory check",
            target_artifact="a.json",
            locator="root",
            mandatory=True,
            predicate=lambda ctx: (ctx.get("ok") is True, "ok"),
        )
    )
    results = mapper.verify_all({"ok": True})
    assert len(results) == 1
    assert results[0].passed is True
    assert mapper.mandatory_failures(results) == []
