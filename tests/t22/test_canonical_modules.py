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


def test_canonical_parser_extracts_verbs_files_and_formats() -> None:
    text = "Verify and audit case.json and report.md with DCR <= 1.0 per ASCE 7-22."
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert "audit" in parsed.verbs
    assert "ASCE 7-22" in parsed.standards
    assert "case.json" in parsed.files
    assert "md" in parsed.formats
    assert any("DCR" in c for c in parsed.constraints)


def test_canonical_dag_cycle_block_and_inject_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG([WorkNode("a", "A", "PLAN", ["b"]), WorkNode("b", "B", "WORK", ["a"])])

    dag = WorkDAG(
        [
            WorkNode("plan", "Plan", "PLAN"),
            WorkNode("work", "Work", "WORK", ["plan"], max_retries=0),
            WorkNode("verify", "Verify", "VERIFY", ["work"]),
            WorkNode("finalize", "Finalize", "FINALIZE", ["verify"]),
        ]
    )
    assert dag.validate_acyclic() == ["plan", "work", "verify", "finalize"]
    dag.mark_done("plan")
    blocked = dag.mark_failed("work", "verifier rejected")
    assert blocked == ["verify", "finalize"]
    assert dag.get("verify").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("repair_1", "Repair 1", "REPAIR", ["plan"]), "verify")
    assert dag.get("verify").status == NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["repair_1"]


def test_canonical_budget_split_cap_and_cancel() -> None:
    now = [1000.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)

    assert mgr.can_start_work_item(600.0) is True
    now[0] = 22400.0
    assert mgr.must_enter_finalize() is True
    assert mgr.safe_call_timeout_s(600.0, "FINALIZE") <= 200.0

    now[0] = 1200.0
    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_verify() is False


def test_canonical_requirement_mapper_enforces_mandatory_predicate() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R_BAD",
                description="unmapped",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="R1",
            description="Section 1",
            target_artifact="report.md",
            locator="Section 1",
            mandatory=True,
            predicate=lambda b: ("Section 1" in str(b.get("report.md", "")), "checked"),
        )
    )
    res_fail = mapper.verify_all({"report.md": "# Empty"})
    assert len(mapper.mandatory_failures(res_fail)) == 1

    res_ok = mapper.verify_all({"report.md": "## Section 1 — Summary\nOK"})
    assert mapper.mandatory_failures(res_ok) == []
