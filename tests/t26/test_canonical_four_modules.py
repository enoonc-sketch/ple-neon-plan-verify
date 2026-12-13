"""Unit tests for canonical T17 v3 modules: parser, dag, budget, requirement_mapper."""

from __future__ import annotations

import pytest

from ple.engineering.change_control_verifier import ImpactPropagationGraph
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_parser_extracts_standards_files_and_constraints() -> None:
    text = (
        "Review and reconcile PE comments per ACI 318-19, AISC 360-22, and ASCE 7-22. "
        "Inspect PE_Comments.pdf. Ensure DCR <= 1.0 and 0 conflicts."
    )
    parsed = parse_instruction(text)
    assert "review" in parsed.verbs
    assert "inspect" in parsed.verbs
    assert any("ACI 318" in s for s in parsed.standards)
    assert "PE_Comments.pdf" in parsed.files
    assert len(parsed.constraints) >= 1


def test_dag_topological_ready_queue_and_cycle_error() -> None:
    dag = WorkDAG(
        [
            WorkNode("A", "Plan", "PLAN"),
            WorkNode("B", "Work", "WORK", depends_on=["A"]),
            WorkNode("C", "Verify", "VERIFY", depends_on=["B"]),
        ]
    )
    assert dag.validate_acyclic() == ["A", "B", "C"]
    assert [n.node_id for n in dag.ready_queue()] == ["A"]
    dag.mark_done("A")
    assert [n.node_id for n in dag.ready_queue()] == ["B"]

    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("X", "X", "PLAN", depends_on=["Y"]),
                WorkNode("Y", "Y", "PLAN", depends_on=["X"]),
            ]
        )


def test_dag_failure_propagation_and_inject_repair() -> None:
    dag = WorkDAG(
        [
            WorkNode("W1", "Work", "WORK"),
            WorkNode("W2", "Verify", "VERIFY", depends_on=["W1"], max_retries=0),
            WorkNode("W3", "Finalize", "FINALIZE", depends_on=["W2"]),
        ]
    )
    dag.mark_done("W1")
    blocked = dag.mark_failed("W2", "ICD conflict")
    assert blocked == ["W3"]
    assert dag.get("W3").status == NodeStatus.BLOCKED

    dag.inject_repair(
        repair_node=WorkNode("R1", "Repair", "REPAIR", depends_on=["W1"]),
        target_verify_node_id="W2",
    )
    assert dag.get("W3").status == NodeStatus.PENDING
    assert "R1" in dag.get("W2").depends_on
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]


def test_impact_propagation_graph_closure() -> None:
    graph = ImpactPropagationGraph(
        [
            ("S-201/B-4", "S-208/BP-2"),
            ("S-208/BP-2", "S-105/AR-2"),
            ("S-105/AR-2", "S-101/F-4"),
        ]
    )
    closure = graph.reachable_closure(["S-201/B-4"])
    assert closure == {"S-201/B-4", "S-208/BP-2", "S-105/AR-2", "S-101/F-4"}


def test_budget_manager_split_low_time_and_cancel() -> None:
    now = [0.0]
    bm = BudgetManager(
        total_timeout_s=21600.0,
        split=BudgetSplit(),
        clock=lambda: now[0],
    )
    assert bm.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.finalize_reserve_s == pytest.approx(300.0)
    assert bm.can_start_work_item(1800.0) is True

    now[0] = 21400.0
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(100.0) is False

    bm.mark_cancelled()
    assert bm.can_start_verify(10.0) is False
    assert bm.safe_call_timeout_s(500.0, "FINALIZE") <= 200.0


def test_requirement_mapper_unmapped_mandatory_error_and_verify() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-MISSING-PRED",
                description="Mandatory item without predicate",
                target_artifact="matrix.md",
                locator="table",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-A",
            description="Matrix deliverable",
            target_artifact="matrix.md",
            locator="table:DCR",
            mandatory=True,
            predicate=lambda b: ("DCR" in str(b.get("matrix_text", "")), "checked"),
        )
    )
    results = mapper.verify_all({"matrix_text": "| DCR | Delta |"})
    assert RequirementMapper.mandatory_failures(results) == []
