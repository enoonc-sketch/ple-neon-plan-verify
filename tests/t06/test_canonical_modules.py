"""Real tests for T17 v3 canonical four modules (parser, dag, budget, requirement_mapper)."""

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
from ple.solvers.t06_preapp_report_builder import build_t06_default_dag


def test_canonical_parser_extracts_t06_verbs_files_and_formats() -> None:
    instruction = (
        "Verify der_queue.csv and feeder_ledger.json per ASCE 7-22. "
        "Calculate hosting capacity and generate pre_application_report.md and audit.csv."
    )
    parsed = parse_instruction(instruction)
    assert "verify" in parsed.verbs
    assert "calculate" in parsed.verbs
    assert "generate" in parsed.verbs
    assert "der_queue.csv" in parsed.files
    assert "feeder_ledger.json" in parsed.files
    assert "pre_application_report.md" in parsed.files
    assert "ASCE 7-22" in parsed.standards
    assert "json" in parsed.formats
    assert "md" in parsed.formats
    assert parsed.discipline_hint == "general"


def test_canonical_dag_topological_order_and_cycle_error() -> None:
    dag = build_t06_default_dag()
    order = dag.validate_acyclic()
    assert order == [
        "discover_workspace",
        "plan_ferc_matrix",
        "clean_der_queue",
        "aggregate_and_screen",
        "draft_preapp_report",
        "verify_independent",
        "finalize_artifacts",
    ]
    assert [n.node_id for n in dag.ready_queue()] == ["discover_workspace"]
    dag.mark_running("discover_workspace")
    assert dag.get("discover_workspace").status == NodeStatus.RUNNING
    dag.mark_done("discover_workspace")
    assert [n.node_id for n in dag.ready_queue()] == ["plan_ferc_matrix"]

    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("a", "Node A", "WORK", ["b"]),
                WorkNode("b", "Node B", "WORK", ["a"]),
            ]
        )


def test_canonical_budget_manager_21600s_splits() -> None:
    now = [1000.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert mgr.must_enter_finalize() is False
    assert mgr.can_start_work_item(600.0) is True

    now[0] = 1000.0 + 21350.0  # 250 s remaining <= 300 s finalize reserve
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(10.0) is False


def test_canonical_requirement_mapper_unmapped_error_and_verify() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Mandatory item without predicate",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-OK",
            description="Check key exists",
            target_artifact="report.md",
            locator="Section 1",
            mandatory=True,
            predicate=lambda bundle: (bool(bundle.get("ok")), "verified"),
        )
    )
    results = mapper.verify_all({"ok": True})
    assert len(results) == 1
    assert results[0].passed is True
    assert mapper.mandatory_failures(results) == []
