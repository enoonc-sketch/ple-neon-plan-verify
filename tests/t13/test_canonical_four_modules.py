"""Unit tests for T17 v3 canonical four modules and T27 v3 shared Critic (52 samples)."""

from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.critic_samples import ALL_CRITIC_SAMPLES
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_parser_extracts_verbs_files_formats_and_standards() -> None:
    text = (
        "Audit inputs/original_opcc.xlsx and verify ASCE 7-22 compliance. "
        "Deliver revised_opcc_live.xlsx and bond_audit_report.md report."
    )
    parsed = parse_instruction(text)
    assert "audit" in parsed.verbs
    assert "verify" in parsed.verbs
    assert "ASCE 7-22" in parsed.standards
    assert "inputs/original_opcc.xlsx" in parsed.files
    assert "xlsx" in parsed.formats
    assert "md" in parsed.formats


def test_dag_topo_cycle_error_blocked_propagation_and_repair() -> None:
    dag = WorkDAG(
        [
            WorkNode("A", "Discover", "PLAN", []),
            WorkNode("B", "Execute", "WORK", ["A"]),
            WorkNode("C", "Verify", "VERIFY", ["B"], max_retries=0),
            WorkNode("D", "Finalize", "FINALIZE", ["C"]),
        ]
    )
    assert dag.validate_acyclic() == ["A", "B", "C", "D"]
    assert [n.node_id for n in dag.ready_queue()] == ["A"]

    dag.mark_done("A")
    dag.mark_done("B")
    blocked = dag.mark_failed("C", "Gate V2 failed")
    assert blocked == ["D"]
    assert dag.get("D").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("R1", "Fix formulas", "REPAIR", ["B"]), "C")
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]
    assert dag.get("D").status == NodeStatus.PENDING

    with pytest.raises(CycleError, match="Dependency cycle"):
        WorkDAG(
            [
                WorkNode("X", "X", "WORK", ["Y"]),
                WorkNode("Y", "Y", "WORK", ["X"]),
            ]
        )


def test_budget_manager_split_low_time_and_cancel() -> None:
    now = [0.0]
    split = BudgetSplit()
    bm = BudgetManager(total_timeout_s=21600.0, split=split, clock=lambda: now[0])
    assert bm.phase_budget_s("PLAN") == 2160.0
    assert bm.phase_budget_s("WORK") == 14040.0
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == 300.0
    assert bm.can_start_work_item(600.0) is True
    assert bm.must_enter_finalize() is False

    now[0] = 21350.0
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(120.0) is False
    assert bm.safe_call_timeout_s(600.0, "WORK") == 5.0

    bm2 = BudgetManager(total_timeout_s=3600.0, clock=lambda: 10.0)
    bm2.mark_cancelled()
    assert bm2.must_enter_finalize() is True
    assert bm2.can_start_verify() is False


def test_requirement_mapper_unmapped_error_and_critic_52_samples() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R-UNMAPPED",
                description="Missing predicate",
                target_artifact="a.xlsx",
                locator="Sheet1!A1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="R1",
            description="Check ok",
            target_artifact="a.xlsx",
            locator="Sheet1!A1",
            mandatory=True,
            predicate=lambda ctx: (bool(ctx.get("ok")), "checked"),
        )
    )
    results = mapper.verify_all({"ok": True})
    assert RequirementMapper.mandatory_failures(results) == []

    # Shared T27 v3 Critic 52-sample precision/recall benchmark
    critic = build_default_critic()
    pr = measure_precision_recall(ALL_CRITIC_SAMPLES, critic)
    assert pr.total == 52
    assert (pr.tp, pr.fp, pr.fn, pr.tn) == (44, 0, 0, 8)
    assert pr.precision == 1.0
    assert pr.recall == 1.0
