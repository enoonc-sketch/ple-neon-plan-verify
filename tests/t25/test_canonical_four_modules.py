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


def test_parser_extracts_verbs_files_formats_and_constraints() -> None:
    text = (
        "Please verify and calculate `pcw_flush_t25.json` per AISC 360-22, "
        "ensure >= 1.5 m and produce report.md."
    )
    parsed = parse_instruction(text)
    assert isinstance(parsed, ParsedInstruction)
    assert "verify" in parsed.verbs
    assert "calculate" in parsed.verbs
    assert "pcw_flush_t25.json" in parsed.files
    assert "md" in parsed.formats
    assert any("1.5 m" in c for c in parsed.constraints)


def test_dag_cycle_detection_blocked_propagation_and_replan() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Node A", "WORK", depends_on=["B"]),
                WorkNode("B", "Node B", "WORK", depends_on=["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("W1_DISCOVER", "Discover", "PLAN"),
            WorkNode("W3_CALC", "Calc", "WORK", depends_on=["W1_DISCOVER"]),
            WorkNode("W5_VERIFY", "Verify", "VERIFY", depends_on=["W3_CALC"], max_retries=0),
            WorkNode("W6_FINALIZE", "Finalize", "FINALIZE", depends_on=["W5_VERIFY"]),
        ]
    )
    assert dag.validate_acyclic() == ["W1_DISCOVER", "W3_CALC", "W5_VERIFY", "W6_FINALIZE"]
    dag.mark_done("W1_DISCOVER")
    dag.mark_done("W3_CALC")
    blocked = dag.mark_failed("W5_VERIFY", "G2 Break Tank missing")
    assert blocked == ["W6_FINALIZE"]
    assert dag.get("W6_FINALIZE").status == NodeStatus.BLOCKED

    dag.inject_repair(
        WorkNode(
            "W5_REPAIR",
            "Add Break Tank & Flowmeter Bypass",
            "REPAIR",
            depends_on=["W3_CALC"],
        ),
        "W5_VERIFY",
    )
    assert dag.get("W6_FINALIZE").status == NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["W5_REPAIR"]


def test_budget_manager_split_and_cancel_window() -> None:
    now = [0.0]
    split = BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08)
    mgr = BudgetManager(21600.0, split=split, clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert not mgr.must_enter_finalize()

    now[0] = 1000.0
    mgr.mark_cancelled()
    assert mgr.must_enter_finalize()
    assert mgr.safe_call_timeout_s(120.0, "FINALIZE") <= 120.0


def test_requirement_mapper_enforces_mandatory_and_raises_canonical_error() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Missing predicate",
                target_artifact="pcw_flush_plan_t25.md",
                locator="Section 2",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-SEC2",
            description="Section 2 Hydraulics present",
            target_artifact="pcw_flush_plan_t25.md",
            locator="Section 2",
            mandatory=True,
            predicate=lambda bundle: (
                "Section 2" in bundle.get("sections", []),
                "Section 2 verified",
            ),
        )
    )
    results = mapper.verify_all({"sections": ["Section 1", "Section 2"]})
    assert len(results) == 1
    assert mapper.mandatory_failures(results) == []
