"""WP-02 & WP-04 Canonical Module + Shared Critic Tests (T17 v3 & T27 v3) — zero mocks."""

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
from ple.quality.t03_verifier import build_t03_default_dag


def test_canonical_parser_extracts_verbs_files_formats() -> None:
    parsed = parse_instruction(
        "Verify and calculate power flow using inputs_t03.json and deliver PDF report and json schema."
    )
    assert "verify" in parsed.verbs
    assert "calculate" in parsed.verbs
    assert "inputs_t03.json" in parsed.files
    assert "pdf" in parsed.formats
    assert "json" in parsed.formats


def test_canonical_dag_toposort_cycle_blocked_and_repair() -> None:
    dag = build_t03_default_dag()
    order = dag.validate_acyclic()
    assert order == [
        "W1_DISCOVER",
        "W2_PLAN",
        "W3_BASE_PF_SC",
        "W4_MITIGATE",
        "W5_DUAL_VERIFY",
        "W6_REPORT",
    ]

    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "WORK", ["B"]),
                WorkNode("B", "Step B", "WORK", ["A"]),
            ]
        )

    dag.mark_running("W1_DISCOVER")
    dag.mark_done("W1_DISCOVER", outputs=["inputs_t03.json"])
    dag.mark_done("W2_PLAN")
    dag.mark_done("W3_BASE_PF_SC")
    dag.mark_done("W4_MITIGATE")
    # Exhaust max_retries=2 on W5_DUAL_VERIFY
    dag.mark_failed("W5_DUAL_VERIFY", "Light-load overvoltage")
    dag.mark_failed("W5_DUAL_VERIFY", "Light-load overvoltage")
    blocked = dag.mark_failed("W5_DUAL_VERIFY", "Light-load overvoltage")
    assert dag.get("W5_DUAL_VERIFY").status == NodeStatus.FAILED
    assert "W6_REPORT" in blocked
    assert dag.get("W6_REPORT").status == NodeStatus.BLOCKED

    dag.inject_repair(
        WorkNode("W5R_SWITCHED_CAP", "Switch capacitor off at light load", "REPAIR", ["W4_MITIGATE"]),
        target_verify_node_id="W5_DUAL_VERIFY",
    )
    assert dag.get("W5_DUAL_VERIFY").status == NodeStatus.PENDING
    assert dag.get("W6_REPORT").status == NodeStatus.PENDING


def test_canonical_budget_manager_21600s_and_cancel() -> None:
    now = [1000.0]
    bm = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert bm.phase_budget_s("PLAN") == 2160.0
    assert bm.phase_budget_s("WORK") == 14040.0
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == 300.0

    now[0] = 1100.0
    assert bm.elapsed_s() == 100.0
    assert bm.remaining_s() == 21500.0
    assert bm.can_start_work_item(600.0) is True
    assert bm.can_start_verify(60.0) is True
    assert bm.must_enter_finalize() is False

    now[0] = 22350.0  # 250s left <= 300s FINALIZE cap
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(60.0) is False
    assert bm.safe_call_timeout_s(300.0, "FINALIZE") <= 245.0

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_verify() is False


def test_canonical_requirement_mapper_unmapped_and_execution() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-BAD",
                description="Passive text without predicate",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-OK",
            description="Check status key",
            target_artifact="results.json",
            locator="json:status",
            mandatory=True,
            predicate=lambda bundle: (bundle.get("status") == "PASS", "status verified"),
        )
    )
    results = mapper.verify_all({"status": "PASS"})
    assert len(results) == 1
    assert mapper.mandatory_failures(results) == []


def test_shared_critic_52_samples_precision_recall_perfect() -> None:
    critic = build_default_critic()
    report = measure_precision_recall(ALL_CRITIC_SAMPLES, critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.f1 == 1.0
    assert report.mismatches == ()
