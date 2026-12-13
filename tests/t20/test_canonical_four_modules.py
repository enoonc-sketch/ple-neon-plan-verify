"""Unit tests for canonical four foundation modules (zero mocks):
  - ple.planner.parser
  - ple.planner.dag (CycleError, ready_queue, blocked propagation, inject_repair)
  - ple.planner.budget (BudgetManager, BudgetSplit, reserves, finalize gate)
  - ple.quality.requirement_mapper (UnmappedMandatoryRequirementError, verify_all)
"""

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


def test_parser_extracts_verbs_standards_files_formats_and_constraints() -> None:
    text = (
        "Verify shoring design per AISC 360-22 and ASCE 7-22 using input_data.csv "
        "and report.pdf; ensure FS_p >= 1.5 and DCR <= 1.0."
    )
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert any("AISC 360-22" in s for s in parsed.standards)
    assert any("ASCE 7-22" in s for s in parsed.standards)
    assert "input_data.csv" in parsed.files
    assert "report.pdf" in parsed.files
    assert "pdf" in parsed.formats
    assert any("FS_p" in c for c in parsed.constraints)
    assert parsed.discipline_hint == "geotechnical_structural"


def test_dag_topological_order_and_ready_queue() -> None:
    dag = WorkDAG(
        [
            WorkNode("n1", "Discover", "PLAN"),
            WorkNode("n2", "Compute", "WORK", depends_on=["n1"]),
            WorkNode("n3", "Verify", "VERIFY", depends_on=["n2"]),
        ]
    )
    assert dag.validate_acyclic() == ["n1", "n2", "n3"]
    assert [n.node_id for n in dag.ready_queue()] == ["n1"]
    dag.mark_done("n1", ["out1.json"])
    assert [n.node_id for n in dag.ready_queue()] == ["n2"]


def test_dag_rejects_cycle_with_cycle_error() -> None:
    with pytest.raises(CycleError, match="Dependency cycle"):
        WorkDAG(
            [
                WorkNode("a", "A", "WORK", depends_on=["b"]),
                WorkNode("b", "B", "WORK", depends_on=["a"]),
            ]
        )


def test_dag_failure_propagates_blocked_and_inject_repair_unblocks() -> None:
    dag = WorkDAG(
        [
            WorkNode("work", "Work", "WORK", max_retries=0),
            WorkNode("verify", "Verify", "VERIFY", depends_on=["work"]),
            WorkNode("finalize", "Finalize", "FINALIZE", depends_on=["verify"]),
        ]
    )
    blocked = dag.mark_failed("work", "boom")
    assert set(blocked) == {"verify", "finalize"}
    assert dag.get("verify").status == NodeStatus.BLOCKED
    assert dag.get("finalize").status == NodeStatus.BLOCKED

    repair = WorkNode("repair_1", "Repair Work", "REPAIR")
    dag.inject_repair(repair, target_verify_node_id="verify")
    assert dag.get("verify").status == NodeStatus.PENDING
    assert dag.get("finalize").status == NodeStatus.PENDING
    assert "repair_1" in dag.get("verify").depends_on


def test_budget_manager_split_and_reserves() -> None:
    now = [0.0]
    bm = BudgetManager(
        total_timeout_s=1000.0,
        split=BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08),
        clock=lambda: now[0],
    )
    assert bm.phase_budget_s("PLAN") == pytest.approx(100.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(650.0)
    assert bm.finalize_reserve_s == pytest.approx(80.0)
    assert bm.verify_reserve_s == pytest.approx(170.0)
    assert bm.can_start_work_item(estimated_s=500.0) is True
    assert bm.must_enter_finalize() is False


def test_budget_manager_finalize_trigger_and_timeout_clamping() -> None:
    now = [0.0]
    bm = BudgetManager(total_timeout_s=1000.0, clock=lambda: now[0])
    now[0] = 930.0  # 70s remaining <= 80s finalize_reserve_s
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(estimated_s=10.0) is False
    assert bm.safe_call_timeout_s(requested_s=120.0, phase="FINALIZE") == pytest.approx(65.0)
    bm.mark_cancelled()
    assert bm.can_start_verify(estimated_s=10.0) is False


def test_requirement_mapper_raises_on_unmapped_mandatory_requirement() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError, match="REQ-MAND-1"):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-MAND-1",
                description="Must have executable predicate",
                target_artifact="memo.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )


def test_requirement_mapper_verify_all_and_mandatory_failures() -> None:
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="R1",
            description="Value positive",
            target_artifact="metrics.json",
            locator="json:val",
            mandatory=True,
            predicate=lambda b: (b.get("val", 0) > 0, "checked val"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="R2",
            description="Optional note",
            target_artifact="memo.md",
            locator="Section 2",
            mandatory=False,
            predicate=None,
        )
    )
    res_ok = mapper.verify_all({"val": 5})
    assert len(res_ok) == 2
    assert RequirementMapper.mandatory_failures(res_ok) == []

    res_fail = mapper.verify_all({"val": -1})
    failures = RequirementMapper.mandatory_failures(res_fail)
    assert len(failures) == 1
    assert failures[0].req_id == "R1"
