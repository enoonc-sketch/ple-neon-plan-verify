"""Unit tests for T17 v3 canonical four modules + T27 v3 shared Critic (52 samples)."""

from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.critic import measure_precision_recall
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_canonical_parser_extraction() -> None:
    text = (
        "Verify schedule_t08.json and calculate ASCE 7-22 checks with FS_slide >= 1.5 "
        "and generate a markdown report."
    )
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert "calculate" in parsed.verbs
    assert "schedule_t08.json" in parsed.files
    assert "ASCE 7-22" in parsed.standards
    assert "md" in parsed.formats
    assert any("FS_slide" in c for c in parsed.constraints)


def test_canonical_dag_cycle_blocked_and_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Task A", phase="WORK", depends_on=["B"]),
                WorkNode("B", "Task B", phase="WORK", depends_on=["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("W1", "Ingest", phase="PLAN", depends_on=[], max_retries=0),
            WorkNode("W2", "Solve", phase="WORK", depends_on=["W1"]),
            WorkNode("W3", "Verify", phase="VERIFY", depends_on=["W2"]),
        ]
    )
    assert dag.validate_acyclic() == ["W1", "W2", "W3"]
    blocked = dag.mark_failed("W1", "timeout")
    assert blocked == ["W2", "W3"]
    assert dag.get("W3").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("R1", "Repair W2", phase="REPAIR", depends_on=[]), "W3")
    assert dag.get("W3").status == NodeStatus.PENDING


def test_canonical_budget_manager_and_split_cap() -> None:
    now = [0.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert round(mgr.phase_budget_s("PLAN"), 6) == 2160.0
    assert round(mgr.phase_budget_s("WORK"), 6) == 14040.0
    assert round(mgr.phase_budget_s("VERIFY"), 6) == 3672.0
    assert round(mgr.phase_budget_s("FINALIZE"), 6) == 300.0
    assert mgr.finalize_reserve_s == 300.0

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(20.0) is False


def test_canonical_requirement_mapper_unmapped_error() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R-UNBOUND",
                description="Mandatory requirement missing predicate",
                target_artifact="memo.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )


def test_shared_critic_52_samples_precision_recall() -> None:
    report = measure_precision_recall()
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.mismatches == ()
