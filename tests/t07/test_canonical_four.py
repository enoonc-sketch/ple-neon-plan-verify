from __future__ import annotations

from typing import Any

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_canonical_parser_extracts_standards_files_and_formats() -> None:
    instruction = (
        "Audit and verify `commissioning_log.csv` and `audit_summary.json` "
        "against ASCE 7-22 and OSHA 29 CFR 1926 Subpart P with FS >= 1.50. "
        "Generate a Markdown report."
    )
    parsed = parse_instruction(instruction)
    assert "audit" in parsed.verbs
    assert "verify" in parsed.verbs
    assert "ASCE 7-22" in parsed.standards
    assert "OSHA 29 CFR 1926 Subpart P" in parsed.standards
    assert "commissioning_log.csv" in parsed.files
    assert "audit_summary.json" in parsed.files
    assert "md" in parsed.formats
    assert "json" in parsed.formats
    assert any("1.50" in c for c in parsed.constraints)


def test_canonical_dag_detects_cycle_and_supports_repair_injection() -> None:
    cyclic = WorkDAG()
    cyclic.add_node(WorkNode("A", "Step A", "WORK", depends_on=["B"]))
    cyclic.add_node(WorkNode("B", "Step B", "WORK", depends_on=["A"]))
    with pytest.raises(CycleError):
        cyclic.validate_acyclic()

    dag = WorkDAG()
    dag.add_node(WorkNode("N1", "Work", "WORK"))
    dag.add_node(WorkNode("N2", "Verify", "VERIFY", depends_on=["N1"]))
    dag.validate_acyclic()
    assert [n.node_id for n in dag.ready_queue()] == ["N1"]
    dag.mark_running("N1")
    dag.mark_done("N1", ["memo.md"])
    assert dag.get("N1").status is NodeStatus.DONE

    dag.mark_running("N2")
    dag.mark_failed("N2", "gate failed")
    dag.inject_repair(WorkNode("R1", "Repair", "WORK", depends_on=["N1"]), "N2")
    assert "R1" in dag.get("N2").depends_on
    assert dag.get("N2").status is NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]


def test_canonical_budget_manager_21600s_splits_and_finalize_cap() -> None:
    now = [1000.0]
    manager = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])

    assert manager.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert manager.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert manager.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert manager.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert manager.must_enter_finalize() is False
    assert manager.can_start_work_item(120.0) is True
    assert manager.can_start_verify(30.0) is True

    now[0] = 1000.0 + 21350.0
    assert manager.must_enter_finalize() is True
    assert manager.can_start_work_item(10.0) is False

    manager.mark_cancelled()
    assert manager.must_enter_finalize() is True


def test_canonical_requirement_mapper_enforces_mandatory_predicate_and_verifies() -> None:
    bad_mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        bad_mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Mandatory requirement missing predicate",
                target_artifact="memo.md",
                locator="section:Decision",
                mandatory=True,
                predicate=None,
            )
        )

    def _check_decision(bundle: dict[str, Any]) -> tuple[bool, str]:
        ok = "HOLD / DO NOT ENERGIZE" in str(bundle.get("memo.md", ""))
        return ok, "decision verified" if ok else "decision missing"

    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="REQ-DECISION",
            description="Decision must be HOLD / DO NOT ENERGIZE",
            target_artifact="memo.md",
            locator="text:HOLD / DO NOT ENERGIZE",
            mandatory=True,
            predicate=_check_decision,
        )
    )
    results = mapper.verify_all({"memo.md": "Final decision: HOLD / DO NOT ENERGIZE"})
    assert len(results) == 1
    assert results[0].passed is True
    assert RequirementMapper.mandatory_failures(results) == []
