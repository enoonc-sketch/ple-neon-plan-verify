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


def test_parser_extracts_verbs_standards_files_and_constraints() -> None:
    text = (
        "Verify les_mesh_t23.json and report.pdf per ASCE 7-22 and AISC 360-22. "
        "Confirm DCR <= 1.0 and clearance >= 0.60 m in markdown report."
    )
    parsed = parse_instruction(text)
    assert "verify" in parsed.verbs
    assert "les_mesh_t23.json" in parsed.files
    assert "report.pdf" in parsed.files
    assert "ASCE 7-22" in parsed.standards
    assert "AISC 360-22" in parsed.standards
    assert "json" in parsed.formats
    assert "pdf" in parsed.formats
    assert any("DCR <= 1.0" in c for c in parsed.constraints)


def test_dag_cycle_detection_blocked_propagation_and_repair() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "WORK", depends_on=["B"]),
                WorkNode("B", "Step B", "WORK", depends_on=["A"]),
            ]
        )

    dag = WorkDAG(
        [
            WorkNode("N1", "Parse", "PLAN", max_retries=0),
            WorkNode("N2", "Solve", "WORK", depends_on=["N1"], max_retries=0),
            WorkNode("N3", "Verify", "VERIFY", depends_on=["N2"], max_retries=0),
            WorkNode("N4", "Finalize", "FINALIZE", depends_on=["N3"], max_retries=0),
        ]
    )
    assert [n.node_id for n in dag.ready_queue()] == ["N1"]
    dag.mark_running("N1")
    dag.mark_done("N1")
    dag.mark_running("N2")
    blocked = dag.mark_failed("N2", "timeout")
    assert blocked == ["N3", "N4"]
    assert dag.get("N3").status == NodeStatus.BLOCKED
    assert dag.get("N4").status == NodeStatus.BLOCKED

    dag.inject_repair(
        WorkNode("R1", "Repair N2", "REPAIR", depends_on=["N1"]),
        target_verify_node_id="N3",
    )
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]
    assert dag.get("N3").status == NodeStatus.PENDING
    assert dag.get("N4").status == NodeStatus.PENDING


def test_budget_manager_split_cap_and_cancel() -> None:
    now = [0.0]

    def fake_clock() -> float:
        return now[0]

    bm = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=fake_clock)
    assert bm.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == 300.0  # capped at 300 s
    assert bm.can_start_work_item(estimated_s=60.0) is True
    assert bm.can_start_verify(estimated_s=30.0) is True

    now[0] = 21350.0  # 250 s remaining <= 300 s finalize reserve
    assert bm.must_enter_finalize() is True
    assert bm.can_start_work_item(estimated_s=60.0) is False
    assert bm.safe_call_timeout_s(120.0, phase="FINALIZE") == 120.0

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_verify() is False


def test_requirement_mapper_unmapped_mandatory_and_verify_all() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement("R-BAD", "No predicate", "report.pdf", "Sec 1", True, None)
        )

    mapper.register(
        ExecutableRequirement(
            "R-OK",
            "Check flag",
            "out.json",
            "json:ok",
            True,
            lambda ctx: (bool(ctx["ok"]), "checked"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            "R-FAIL",
            "Check threshold",
            "out.json",
            "json:val",
            True,
            lambda ctx: (ctx["val"] <= 3.0, f"val={ctx['val']}"),
        )
    )
    results = mapper.verify_all({"ok": True, "val": 4.2})
    failures = mapper.mandatory_failures(results)
    assert len(results) == 2
    assert len(failures) == 1
    assert failures[0].req_id == "R-FAIL"
