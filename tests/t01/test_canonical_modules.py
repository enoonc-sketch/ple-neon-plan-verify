"""Real unit tests for T17 v3 canonical modules and T27 v3 shared Critic (zero mocks)."""
from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.critic import measure_precision_recall
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_canonical_parser_extracts_t01_standards_and_files() -> None:
    text = (
        "Verify solar supplemental review memo per IEEE 1547-2018, ANSI C84.1, "
        "and UL 1741 SB using inputs_t01.json."
    )
    parsed = parse_instruction(text)
    assert isinstance(parsed, ParsedInstruction)
    assert "inputs_t01.json" in parsed.files
    assert len(parsed.verbs) >= 1


def test_canonical_dag_cycle_blocked_and_inject_repair() -> None:
    dag = WorkDAG(
        [
            WorkNode("A", "Parse", "PLAN"),
            WorkNode("B", "Solve", "WORK", depends_on=["A"], max_retries=0),
            WorkNode("V", "Verify", "VERIFY", depends_on=["B"]),
            WorkNode("F", "Finalize", "FINALIZE", depends_on=["V"]),
        ]
    )
    assert dag.validate_acyclic() == ["A", "B", "V", "F"]
    dag.mark_running("A")
    dag.mark_done("A", outputs=["inputs_t01.json"])
    assert [n.node_id for n in dag.ready_queue()] == ["B"]

    blocked = dag.mark_failed("B", "Thermal check missed")
    assert set(blocked) == {"V", "F"}
    assert dag.get("V").status == NodeStatus.BLOCKED
    assert dag.get("F").status == NodeStatus.BLOCKED

    repair = WorkNode("B_REPAIR", "Re-check thermal after Volt-VAR", "REPAIR", depends_on=["A"])
    dag.inject_repair(repair, target_verify_node_id="V")
    assert "B_REPAIR" in dag.get("V").depends_on
    assert dag.get("V").status == NodeStatus.PENDING
    assert dag.get("F").status == NodeStatus.PENDING

    cyclic = WorkDAG([WorkNode("X", "X", "WORK"), WorkNode("Y", "Y", "WORK", depends_on=["X"])])
    cyclic.get("X").depends_on.append("Y")
    with pytest.raises(CycleError):
        cyclic.validate_acyclic()


def test_canonical_budget_split_300s_cap_and_cancel() -> None:
    split = BudgetSplit()
    assert (split.plan, split.work, split.verify, split.finalize) == (0.10, 0.65, 0.17, 0.08)

    now = [1000.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=split, clock=lambda: now[0])
    assert mgr.phase_budget_s("FINALIZE") == 300.0
    now[0] = 1100.0
    assert mgr.elapsed_s() == pytest.approx(100.0)
    assert mgr.can_start_work_item(estimated_s=300.0) is True
    assert mgr.can_start_verify(estimated_s=60.0) is True
    assert mgr.must_enter_finalize() is False

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(estimated_s=30.0) is False
    assert mgr.safe_call_timeout_s(120.0, phase="FINALIZE") <= 120.0


def test_canonical_requirement_mapper_unmapped_mandatory_raises() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Unmapped mandatory check",
                target_artifact="memo_md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )


def test_shared_critic_52_samples_perfect_precision_recall() -> None:
    report = measure_precision_recall()
    assert report.total == 52
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
