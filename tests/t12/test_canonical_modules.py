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


def test_parser_extracts_verbs_standards_files_and_constraints() -> None:
    text = (
        "Verify and audit site_t12.json and report.md per ASCE 7-22 and ACI 318-19; "
        "require FS_slide >= 1.5 and DCR <= 1.0."
    )
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert "audit" in parsed.verbs
    assert "site_t12.json" in parsed.files
    assert "report.md" in parsed.files
    assert "json" in parsed.formats
    assert "md" in parsed.formats
    assert any("ASCE 7-22" in s for s in parsed.standards)
    assert any("DCR <= 1.0" in c for c in parsed.constraints)


def test_dag_cycle_detection_raises_canonical_cycle_error() -> None:
    n1 = WorkNode("A", "Node A", "PLAN", depends_on=["B"])
    n2 = WorkNode("B", "Node B", "PLAN", depends_on=["A"])
    with pytest.raises(CycleError):
        WorkDAG([n1, n2])


def test_dag_blocked_propagation_and_inject_repair() -> None:
    dag = WorkDAG([
        WorkNode("A", "Primary", "PLAN", max_retries=0),
        WorkNode("B", "Compile", "WORK", depends_on=["A"]),
        WorkNode("C", "Finalize", "FINALIZE", depends_on=["B"]),
    ])
    blocked = dag.mark_failed("A", "wheel hash mismatch")
    assert set(blocked) == {"B", "C"}
    assert dag.get("B").status == NodeStatus.BLOCKED
    assert dag.get("C").status == NodeStatus.BLOCKED

    dag.get("B").depends_on = []
    dag.inject_repair(WorkNode("A_FB", "STEP Fallback", "REPAIR"), target_verify_node_id="B")
    assert dag.get("B").status == NodeStatus.PENDING
    dag.mark_done("A_FB")
    assert [n.node_id for n in dag.ready_queue()] == ["B"]


def test_budget_manager_phases_low_timeout_and_cancel() -> None:
    now = [1000.0]
    split = BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08)
    mgr = BudgetManager(total_timeout_s=21600.0, split=split, clock=lambda: now[0])

    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.finalize_reserve_s == pytest.approx(300.0)
    assert mgr.can_start_work_item(1000.0) is True
    assert mgr.must_enter_finalize() is False

    now[0] = 22400.0  # remaining 200s <= finalize_reserve_s (300s)
    assert mgr.must_enter_finalize() is True
    assert mgr.safe_call_timeout_s(600.0, phase="FINALIZE") <= 195.0

    mgr.mark_cancelled()
    assert mgr.can_start_verify() is False


def test_requirement_mapper_unmapped_raises_canonical_error_and_critic_52_samples() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(ExecutableRequirement(
            req_id="REQ-UNMAPPED",
            description="Descriptive only",
            target_artifact="data_center_site.ifc",
            locator="FILE:data_center_site.ifc",
            mandatory=True,
            predicate=None,
        ))

    mapper.register(ExecutableRequirement(
        req_id="REQ-OK",
        description="Check ok",
        target_artifact="site_validation_report.md",
        locator="MD:headings",
        mandatory=True,
        predicate=lambda ctx: (bool(ctx.get("ok")), "verified"),
    ))
    res = mapper.verify_all({"ok": True})
    assert RequirementMapper.mandatory_failures(res) == []

    # 实测 T27 v3 共享 Critic 52 样本 Precision / Recall
    pr = measure_precision_recall()
    assert pr.total == 52
    assert pr.tp == 44
    assert pr.fp == 0
    assert pr.fn == 0
    assert pr.tn == 8
    assert pr.precision == 1.0
    assert pr.recall == 1.0
