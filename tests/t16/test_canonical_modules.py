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


def test_parser_extracts_standards_files_and_constraints() -> None:
    text = (
        "Audit and verify compaction report compaction_t16.json per ASCE 7-22. "
        "Ensure DCR <= 1.00 and lift <= 0.20 m."
    )
    parsed = parse_instruction(text)
    assert "audit" in parsed.verbs
    assert "verify" in parsed.verbs
    assert "compaction_t16.json" in parsed.files
    assert "ASCE 7-22" in parsed.standards
    assert any("0.20 m" in c for c in parsed.constraints)


def test_dag_topological_order_cycle_error_and_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG([
            WorkNode("a", "A", "PLAN", ["b"]),
            WorkNode("b", "B", "WORK", ["a"]),
        ])

    dag = WorkDAG([
        WorkNode("discover", "Discover", "PLAN"),
        WorkNode("execute", "Execute", "WORK", ["discover"], max_retries=0),
        WorkNode("verify", "Verify", "VERIFY", ["execute"]),
        WorkNode("finalize", "Finalize", "FINALIZE", ["verify"]),
    ])
    assert dag.validate_acyclic() == ["discover", "execute", "verify", "finalize"]
    assert [n.node_id for n in dag.ready_queue()] == ["discover"]

    dag.mark_done("discover")
    blocked = dag.mark_failed("execute", "failure")
    assert blocked == ["verify", "finalize"]
    assert dag.get("finalize").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("repair_exec", "Repair", "REPAIR", ["discover"]), "verify")
    assert dag.get("verify").status == NodeStatus.PENDING
    assert dag.get("finalize").status == NodeStatus.PENDING


def test_budget_manager_21600s_canonical_split_and_cancel() -> None:
    now = [0.0]
    split = BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08)
    bm = BudgetManager(total_timeout_s=21600.0, split=split, clock=lambda: now[0])

    assert bm.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert bm.must_enter_finalize() is False

    now[0] = 21350.0
    assert bm.must_enter_finalize() is True
    bm.mark_cancelled()
    assert bm.can_start_verify() is False


def test_requirement_mapper_unmapped_error_and_verify() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-BAD",
                description="Missing predicate",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-OK",
            description="Decision present",
            target_artifact="report.md",
            locator="Section 1",
            mandatory=True,
            predicate=lambda b: (bool(b.get("ok")), "checked"),
        )
    )
    results = mapper.verify_all({"ok": True})
    assert len(results) == 1
    assert results[0].passed is True
    assert RequirementMapper.mandatory_failures(results) == []
