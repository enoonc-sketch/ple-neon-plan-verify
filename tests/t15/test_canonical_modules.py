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


def test_canonical_parser_extracts_standards_files_and_constraints() -> None:
    text = (
        "核对 method_pkg_t15.json，依据 OSHA 29 CFR 1926 与 AISC 360-22、ACI 318-19 验算，"
        "确保 DCR <= 1.0 且 >= 150 kPa。"
    )
    parsed = parse_instruction(text)
    assert "OSHA 29 CFR 1926" in parsed.standards
    assert "AISC 360-22" in parsed.standards
    assert "method_pkg_t15.json" in parsed.files
    assert any("DCR" in c for c in parsed.constraints)


def test_canonical_dag_cycle_detection_and_blocked_propagation_with_inject_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "PLAN", ["B"]),
                WorkNode("B", "Step B", "WORK", ["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("N1", "Draft", "WORK"),
            WorkNode("N2", "Verify", "VERIFY", ["N1"], max_retries=0),
            WorkNode("N3", "Finalize", "FINALIZE", ["N2"]),
        ]
    )
    dag.mark_running("N1")
    dag.mark_done("N1")
    dag.mark_running("N2")
    blocked = dag.mark_failed("N2", "veto")
    assert blocked == ["N3"]
    assert dag.get("N3").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("N1_FIX", "Repair Draft", "REPAIR", ["N1"]), target_verify_node_id="N2")
    assert dag.get("N2").status == NodeStatus.PENDING
    assert dag.get("N3").status == NodeStatus.PENDING
    assert [n.node_id for n in dag.ready_queue()] == ["N1_FIX"]


def test_canonical_budget_split_cap_and_cancel_finalize() -> None:
    now = [0.0]
    bm = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert bm.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert bm.can_start_work_item(600.0) is True
    assert bm.can_start_verify(120.0) is True

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(10.0) is False
    assert bm.safe_call_timeout_s(120.0, phase="FINALIZE") == pytest.approx(120.0)


def test_canonical_requirement_mapper_unmapped_error_and_execution() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Missing predicate",
                target_artifact="controls_json",
                locator="stage0_gpr_hold_point",
                mandatory=True,
                predicate=None,
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-1",
            description="GPR scan enabled",
            target_artifact="controls_json",
            locator="stage0_gpr_hold_point",
            mandatory=True,
            predicate=lambda b: (bool(b.get("stage0_gpr_hold_point")), "checked"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="REQ-2",
            description="AHU sealed",
            target_artifact="controls_json",
            locator="ahu_sealed",
            mandatory=True,
            predicate=lambda b: (bool(b.get("ahu_sealed")), "checked"),
        )
    )
    results = mapper.verify_all({"stage0_gpr_hold_point": True, "ahu_sealed": False})
    failures = mapper.mandatory_failures(results)
    assert len(failures) == 1
    assert failures[0].req_id == "REQ-2"
