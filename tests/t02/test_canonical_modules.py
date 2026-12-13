"""T1 Unit Tests for T17 v3 Canonical Four Modules (parser, dag, budget, requirement_mapper) - zero mocks."""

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
        "Verify excavation shoring in inputs.pdf and report.json per OSHA 29 CFR 1926 "
        "and AISC 360-22 with FS_sliding >= 1.5 and DCR <= 0.85."
    )
    parsed = parse_instruction(text)
    assert isinstance(parsed, ParsedInstruction)
    assert "verify" in parsed.verbs
    assert "inputs.pdf" in parsed.files
    assert "report.json" in parsed.files
    assert any("AISC 360-22" in s for s in parsed.standards)
    assert any("DCR <= 0.85" in c for c in parsed.constraints)
    assert parsed.discipline_hint == "geotechnical_structural"


def test_canonical_dag_lifecycle_blocked_propagation_and_inject_repair() -> None:
    dag = WorkDAG(
        [
            WorkNode("W1", "Extract inputs", phase="WORK"),
            WorkNode("W2", "Build schedule", phase="WORK", depends_on=["W1"], max_retries=0),
            WorkNode("V1", "Verify gates", phase="VERIFY", depends_on=["W2"]),
        ]
    )
    assert dag.validate_acyclic() == ["W1", "W2", "V1"]
    assert [n.node_id for n in dag.ready_queue()] == ["W1"]

    dag.mark_running("W1")
    dag.mark_done("W1")
    dag.mark_running("W2")
    blocked = dag.mark_failed("W2", "VETO_RECONNECT_DELAY")
    assert blocked == ["V1"]
    assert dag.get("V1").status == NodeStatus.BLOCKED

    dag.inject_repair(
        repair_node=WorkNode("R2", "Fix 300s reconnect delay", phase="REPAIR", depends_on=["W1"]),
        target_verify_node_id="V1",
    )
    assert dag.get("V1").status == NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["R2"]


def test_canonical_dag_cycle_error() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Node A", phase="WORK", depends_on=["B"]),
                WorkNode("B", "Node B", phase="WORK", depends_on=["A"]),
            ]
        )


def test_canonical_budget_split_cap_and_cancel() -> None:
    now_t = [1000.0]

    def _clock() -> float:
        return now_t[0]

    split = BudgetSplit()
    assert (split.plan, split.work, split.verify, split.finalize) == (0.10, 0.65, 0.17, 0.08)
    mgr = BudgetManager(total_timeout_s=21600.0, split=split, clock=_clock)

    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == 300.0  # Capped at 300 s

    now_t[0] = 1600.0
    assert mgr.elapsed_s() == pytest.approx(600.0)
    assert mgr.remaining_s() == pytest.approx(21000.0)
    assert mgr.must_enter_finalize() is False
    assert mgr.can_start_work_item(600.0) is True

    now_t[0] = 21500.0
    assert mgr.can_start_verify(600.0) is True
    now_t[0] = 22400.0
    assert mgr.can_start_verify(600.0) is False

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.safe_call_timeout_s(requested_s=60.0, phase="FINALIZE") == pytest.approx(60.0)


def test_canonical_requirement_mapper_unmapped_error_and_verify() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R-MISSING",
                description="Missing predicate",
                target_artifact="T02_Witness_Package",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="R-1",
            description="Check key exists",
            target_artifact="T02_Witness_Package",
            locator="Section 1",
            mandatory=True,
            predicate=lambda b: ("ok" in b, "ok key check"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="R-2",
            description="Check value positive",
            target_artifact="T02_Witness_Package",
            locator="Section 2",
            mandatory=True,
            predicate=lambda b: (int(b.get("val", 0)) > 0, "positive check"),
        )
    )
    results = mapper.verify_all({"ok": True, "val": 0})
    failures = mapper.mandatory_failures(results)
    assert len(failures) == 1
    assert failures[0].req_id == "R-2"
