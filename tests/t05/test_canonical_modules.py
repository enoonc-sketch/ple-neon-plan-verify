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


def test_canonical_parser_extracts_verbs_files_and_standards() -> None:
    parsed = parse_instruction(
        "Verify and audit BOD_Readiness_Center.pdf per ASCE 7-22 and output report.md with DCR <= 1.0."
    )
    assert "verify" in parsed.verbs
    assert "audit" in parsed.verbs
    assert "BOD_Readiness_Center.pdf" in parsed.files
    assert "ASCE 7-22" in parsed.standards
    assert "md" in parsed.formats


def test_canonical_dag_cycle_and_blocked_propagation() -> None:
    cyclic = WorkDAG()
    cyclic.add_node(WorkNode("a", "A", "WORK", depends_on=["b"]))
    cyclic.add_node(WorkNode("b", "B", "WORK", depends_on=["a"]))
    with pytest.raises(CycleError):
        cyclic.validate_acyclic()

    dag = WorkDAG(
        [
            WorkNode("root", "Root", "PLAN", max_retries=0),
            WorkNode("child", "Child", "WORK", depends_on=["root"]),
        ]
    )
    blocked = dag.mark_failed("root", "fatal error")
    assert blocked == ["child"]
    assert dag.get("child").status == NodeStatus.BLOCKED


def test_canonical_budget_21600s_split_and_cancel() -> None:
    now = [0.0]
    mgr = BudgetManager(
        total_timeout_s=21600.0,
        split=BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08),
        clock=lambda: now[0],
    )
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(60.0) is False


def test_canonical_requirement_mapper_unmapped_and_verify() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ_UNMAPPED",
                description="Missing predicate",
                target_artifact="Section 26 20 00",
                locator="section:26 20 00",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ_OK",
            description="Check key present",
            target_artifact="spec_matrix",
            locator="json:project",
            mandatory=True,
            predicate=lambda b: ("project" in b, "project key checked"),
        )
    )
    res = mapper.verify_all({"project": {"sdc": "C"}})
    assert RequirementMapper.mandatory_failures(res) == []


def test_shared_critic_52_samples_precision_recall_perfect() -> None:
    report = measure_precision_recall()
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.precision == pytest.approx(1.0)
    assert report.recall == pytest.approx(1.0)
    assert report.mismatches == ()
