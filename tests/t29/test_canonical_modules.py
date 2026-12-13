"""tests/test_canonical_modules.py — Tests for T17 v3 canonical four modules."""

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


def test_canonical_parser_extracts_verbs_files_standards_constraints() -> None:
    text = (
        "Verify roof_deck_t29.json per ASCE 7-22 and AISC 360-22. "
        "Check DCR <= 1.00 and generate markdown report."
    )
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert "roof_deck_t29.json" in parsed.files
    assert any("ASCE 7-22" in s for s in parsed.standards)
    assert any("DCR <= 1.00" in c for c in parsed.constraints)
    assert "md" in parsed.formats


def test_canonical_dag_toposort_cycle_and_repair() -> None:
    dag = WorkDAG(
        [
            WorkNode("W1_EXTRACT", "Extract inputs", "PLAN"),
            WorkNode("W2_OPT_SOLVE", "Optimize deck", "WORK", depends_on=["W1_EXTRACT"]),
            WorkNode("W3_DIAPH_DEFL", "Check G' and delta", "WORK", depends_on=["W2_OPT_SOLVE"]),
            WorkNode("W4_REPORT_GEN", "Generate report", "WORK", depends_on=["W3_DIAPH_DEFL"]),
            WorkNode("W5_IND_VERIFY", "Verify V1-V7", "VERIFY", depends_on=["W4_REPORT_GEN"]),
        ]
    )
    assert dag.validate_acyclic() == [
        "W1_EXTRACT",
        "W2_OPT_SOLVE",
        "W3_DIAPH_DEFL",
        "W4_REPORT_GEN",
        "W5_IND_VERIFY",
    ]
    assert [n.node_id for n in dag.ready_queue()] == ["W1_EXTRACT"]

    dag.mark_done("W1_EXTRACT")
    assert dag.get("W1_EXTRACT").status == NodeStatus.DONE

    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Node A", "WORK", depends_on=["B"]),
                WorkNode("B", "Node B", "WORK", depends_on=["A"]),
            ]
        )


def test_canonical_budget_manager_21600s_split_and_cancel() -> None:
    now_box = [0.0]
    bm = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now_box[0])
    assert bm.phase_budget_s("PLAN") == 2160.0
    assert bm.phase_budget_s("WORK") == 14040.0
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == 300.0

    assert bm.can_start_work_item(600.0) is True
    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(1.0) is False


def test_canonical_requirement_mapper_unmapped_mandatory_raises() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Missing predicate",
                target_artifact="report_md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )
