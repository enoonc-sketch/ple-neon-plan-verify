from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_canonical_parser_extracts_standards_files_and_constraints() -> None:
    text = (
        "Verify excavation settlement using Boussinesq per FHWA-NHI-06-088. "
        "Input: settlement_t14.json, output report.md. Limit <= 25.4 mm."
    )
    parsed = parse_instruction(text)
    assert isinstance(parsed, ParsedInstruction)
    assert "verify" in parsed.verbs
    assert "FHWA-NHI-06-088" in parsed.standards
    assert "settlement_t14.json" in parsed.files
    assert "boussinesq" in parsed.objects
    assert any("25.4" in c for c in parsed.constraints)


def test_canonical_dag_cycle_detection_and_repair_replanning() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Node A", "WORK", ["B"]),
                WorkNode("B", "Node B", "WORK", ["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("W1", "Discover", "PLAN"),
            WorkNode("W2", "Verify", "VERIFY", ["W1"], max_retries=0),
            WorkNode("W3", "Report", "FINALIZE", ["W2"]),
        ]
    )
    assert [n.node_id for n in dag.ready_queue()] == ["W1"]
    dag.mark_running("W1")
    dag.mark_done("W1")
    assert [n.node_id for n in dag.ready_queue()] == ["W2"]

    blocked = dag.mark_failed("W2", "V1 log10 violation")
    assert blocked == ["W3"]
    assert dag.get("W3").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("W2R", "Fix log10", "REPAIR", ["W1"]), "W2")
    assert [n.node_id for n in dag.ready_queue()] == ["W2R"]
    assert dag.get("W3").status == NodeStatus.PENDING
    dag.mark_done("W2R")
    assert [n.node_id for n in dag.ready_queue()] == ["W2"]


def test_canonical_budget_split_cap_and_cancel_guard() -> None:
    now = [0.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert mgr.can_start_work_item(60.0) is True
    assert mgr.can_start_verify(30.0) is True
    assert mgr.must_enter_finalize() is False

    now[0] = 21350.0  # 250s remaining <= 300s FINALIZE reserve
    assert mgr.elapsed_s() == pytest.approx(21350.0)
    assert mgr.remaining_s() == pytest.approx(250.0)
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(10.0) is False
    assert mgr.safe_call_timeout_s(300.0, "FINALIZE") <= 245.0

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_verify(10.0) is False


def test_canonical_requirement_mapper_enforces_executable_checks() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R-DEAD",
                description="Descriptive only",
                target_artifact="report_md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="R-OK",
            description="Check verdict present",
            target_artifact="report_md",
            locator="Section 1",
            mandatory=True,
            predicate=lambda ctx: ("FAIL" in ctx["text"], "Verdict checked"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="R-MISS",
            description="Check Section 5 present",
            target_artifact="report_md",
            locator="Section 5",
            mandatory=True,
            predicate=lambda ctx: ("Section 5" in ctx["text"], "Section 5 checked"),
        )
    )
    results = mapper.verify_all({"text": "Section 1: Verdict FAIL"})
    failures = mapper.mandatory_failures(results)
    assert len(results) == 2
    assert [f.req_id for f in failures] == ["R-MISS"]
