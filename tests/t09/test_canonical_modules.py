"""Tests for T17 v3 canonical planner & requirement_mapper modules, zero mocks."""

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


def test_parser_extracts_verbs_files_formats_and_constraints() -> None:
    instruction = (
        "Calculate and verify LV cable schedule and duct bank ampacity "
        "(>= 190.5 mm spacing, DCR <= 1.0). Produce cable_schedule.xlsx and report.docx."
    )
    parsed = parse_instruction(instruction)
    assert "calculate" in parsed.verbs
    assert "verify" in parsed.verbs
    assert "produce" in parsed.verbs
    assert "cable_schedule.xlsx" in parsed.files
    assert "report.docx" in parsed.files
    assert "xlsx" in parsed.formats
    assert "docx" in parsed.formats
    assert "DCR <= 1.0" in parsed.constraints
    assert parsed.discipline_hint == "general"


def test_dag_t09_pipeline_order_cycle_and_repair() -> None:
    dag = WorkDAG()
    pipeline = [
        ("W1_EXTRACT_SCHEMA", "Extract circuit and duct bank schema", "WORK", []),
        ("W2_FIVE_GATE_SOLVE", "Five-gate NEC cable sizing", "WORK", ["W1_EXTRACT_SCHEMA"]),
        ("W3_DUCT_THERMAL_COUPLE", "Neher-McGrath mutual heating", "WORK", ["W2_FIVE_GATE_SOLVE"]),
        ("W4_BUILD_DELIVERABLES", "Build schedule and calc report", "WORK", ["W3_DUCT_THERMAL_COUPLE"]),
        ("W5_INDEPENDENT_VERIFY", "Independent verifier G0-G5", "VERIFY", ["W4_BUILD_DELIVERABLES"]),
        ("W6_FINALIZE", "Package final deliverables", "FINALIZE", ["W5_INDEPENDENT_VERIFY"]),
    ]
    for node_id, title, phase, deps in pipeline:
        dag.add_node(WorkNode(node_id=node_id, title=title, phase=phase, depends_on=deps))

    order = dag.validate_acyclic()
    assert order == [item[0] for item in pipeline]

    assert [n.node_id for n in dag.ready_queue()] == ["W1_EXTRACT_SCHEMA"]
    dag.mark_running("W1_EXTRACT_SCHEMA")
    dag.mark_done("W1_EXTRACT_SCHEMA")
    assert [n.node_id for n in dag.ready_queue()] == ["W2_FIVE_GATE_SOLVE"]

    # Exhaust retries on W5_INDEPENDENT_VERIFY to test FAILED -> BLOCKED -> inject_repair
    dag.mark_failed("W5_INDEPENDENT_VERIFY", "MTR-CHLR LRA VD 16.4% > 15%")
    dag.mark_failed("W5_INDEPENDENT_VERIFY", "MTR-CHLR LRA VD 16.4% > 15%")
    blocked = dag.mark_failed("W5_INDEPENDENT_VERIFY", "MTR-CHLR LRA VD 16.4% > 15%")
    assert dag.get("W5_INDEPENDENT_VERIFY").status == NodeStatus.FAILED
    assert "W6_FINALIZE" in blocked
    assert dag.get("W6_FINALIZE").status == NodeStatus.BLOCKED

    repair = WorkNode(
        node_id="W5_REPAIR_LRA",
        title="Upsize MTR-CHLR to 350 kcmil",
        phase="WORK",
        depends_on=["W4_BUILD_DELIVERABLES"],
    )
    dag.inject_repair(repair, "W5_INDEPENDENT_VERIFY")
    assert "W5_REPAIR_LRA" in dag.get("W5_INDEPENDENT_VERIFY").depends_on
    assert dag.get("W5_INDEPENDENT_VERIFY").status == NodeStatus.PENDING
    assert dag.get("W6_FINALIZE").status == NodeStatus.PENDING

    cyclic = WorkDAG()
    cyclic.add_node(WorkNode(node_id="A", title="A", phase="WORK", depends_on=["B"]))
    cyclic.add_node(WorkNode(node_id="B", title="B", phase="WORK", depends_on=["A"]))
    with pytest.raises(CycleError):
        cyclic.validate_acyclic()


def test_budget_manager_21600s_canonical_finalize_cap_300s() -> None:
    now = [1000.0]

    def clock() -> float:
        return now[0]

    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=clock)
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert mgr.must_enter_finalize() is False
    assert mgr.can_start_work_item(600.0) is True
    assert mgr.can_start_verify(60.0) is True

    now[0] = 1000.0 + 21350.0  # 250 s remaining <= 300 s finalize reserve
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_work_item(10.0) is False

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True


def test_requirement_mapper_enforces_mandatory_and_predicates() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-EMPTY",
                description="Missing artifact locator",
                target_artifact="",
                locator="",
                mandatory=True,
            )
        )

    def _check_gates(bundle: dict[str, Any]) -> tuple[bool, str]:
        ok = bool(bundle.get("verification_report", {}).get("gates_all_pass"))
        return ok, "G0-G5 all pass" if ok else "One or more gates failed"

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-G0-G5",
            description="All G0-G5 gates must pass",
            target_artifact="verification_report",
            locator="gates_all_pass",
            mandatory=True,
            predicate=_check_gates,
        )
    )
    results_pass = mapper.verify_all({"verification_report": {"gates_all_pass": True}})
    assert mapper.mandatory_failures(results_pass) == []

    results_fail = mapper.verify_all({"verification_report": {"gates_all_pass": False}})
    assert len(mapper.mandatory_failures(results_fail)) == 1
