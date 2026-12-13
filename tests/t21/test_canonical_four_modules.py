"""Unit tests for canonical T17 four modules and T27 shared Critic (52 samples, P=R=1.0)."""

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


def test_parser_extracts_standards_constraints_vetos_and_sections() -> None:
    sample = (
        "Verify staggered grid MEP routing per ASCE 7-22 and AISC 360-22. "
        "Input: staggered_mep_t21.json. Deliverable: t21_design_report.md. "
        "Constraints: >= 1.20 m, <= 45.0 kPa, DCR <= 1.0."
    )
    parsed = parse_instruction(sample)
    assert "verify" in parsed.verbs
    assert "staggered_mep_t21.json" in parsed.files
    assert "t21_design_report.md" in parsed.files
    assert any("ASCE 7" in s for s in parsed.standards)
    assert "json" in parsed.formats
    assert "md" in parsed.formats
    assert any("1.20 m" in c for c in parsed.constraints)


def test_dag_topological_sort_cycle_error_blocked_and_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "PLAN", depends_on=["B"]),
                WorkNode("B", "Step B", "WORK", depends_on=["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("N1", "Plan", "PLAN"),
            WorkNode("N2", "Solve", "WORK", depends_on=["N1"]),
            WorkNode("N3", "Verify", "VERIFY", depends_on=["N2"], max_retries=0),
            WorkNode("N4", "Finalize", "FINALIZE", depends_on=["N3"]),
        ]
    )
    assert dag.validate_acyclic() == ["N1", "N2", "N3", "N4"]
    dag.mark_done("N1")
    dag.mark_done("N2")
    blocked = dag.mark_failed("N3", "Gate 4 failed")
    assert blocked == ["N4"]
    assert dag.get("N4").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("N3_REPAIR", "Fix 2N sep", "REPAIR", depends_on=["N2"]), "N3")
    assert dag.get("N4").status == NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["N3_REPAIR"]


def test_budget_manager_split_low_timeout_and_cancel() -> None:
    now = [0.0]
    bm = BudgetManager(total_timeout_s=21600.0, clock=lambda: now[0])
    assert isinstance(bm.split, BudgetSplit)
    assert bm.finalize_reserve_s == 300.0
    assert bm.can_start_work_item(1000.0) is True

    bm_low = BudgetManager(total_timeout_s=60.0, clock=lambda: now[0])
    assert bm_low.finalize_reserve_s == 21.0
    assert bm_low.safe_call_timeout_s(100.0, "WORK") == 39.0

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(5.0) is False


def test_requirement_mapper_unmapped_mandatory_error_and_shared_critic() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement("REQ_BAD", "Missing predicate", "a.json", "x", mandatory=True, predicate=None)
        )

    mapper.register(
        ExecutableRequirement(
            "REQ_1",
            "G1 pass",
            "verify.json",
            "gates.G1.passed",
            mandatory=True,
            predicate=lambda b: (bool(b.get("g1")), "g1 check"),
        )
    )
    mapper.register(ExecutableRequirement("REQ_OPT", "Optional", "opt.txt", "opt", mandatory=False, predicate=None))
    results = mapper.verify_all({"g1": True})
    assert RequirementMapper.mandatory_failures(results) == []

    # Shared T27 Critic 52-sample precision/recall check
    rep = measure_precision_recall()
    assert rep.total == 52
    assert (rep.tp, rep.fp, rep.fn, rep.tn) == (44, 0, 0, 8)
    assert rep.precision == 1.0
    assert rep.recall == 1.0
