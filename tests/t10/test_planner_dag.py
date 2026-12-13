from __future__ import annotations

import pytest

from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode


def test_dag_topological_sort_and_ready_queue() -> None:
    dag = WorkDAG(
        [
            WorkNode("A", "Plan", "PLAN"),
            WorkNode("B", "Calc 1", "WORK", depends_on=["A"]),
            WorkNode("C", "Calc 2", "WORK", depends_on=["A"]),
            WorkNode("D", "Verify", "VERIFY", depends_on=["B", "C"]),
        ]
    )
    assert dag.validate_acyclic() == ["A", "B", "C", "D"]
    assert [n.node_id for n in dag.ready_queue()] == ["A"]

    dag.mark_running("A")
    dag.mark_done("A")
    assert [n.node_id for n in dag.ready_queue()] == ["B", "C"]


def test_dag_cycle_detection_raises_canonical_cycle_error() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "Step A", "PLAN", depends_on=["B"]),
                WorkNode("B", "Step B", "WORK", depends_on=["A"]),
            ]
        )


def test_dag_failed_blocked_propagation_and_replan_insert() -> None:
    dag = WorkDAG(
        [
            WorkNode("W0", "Plan", "PLAN", max_retries=0),
            WorkNode("W1", "Execute", "WORK", depends_on=["W0"], max_retries=0),
            WorkNode("W2", "Verify", "VERIFY", depends_on=["W1"], max_retries=0),
            WorkNode("W3", "Finalize", "FINALIZE", depends_on=["W2"], max_retries=0),
        ]
    )
    dag.mark_running("W0")
    dag.mark_done("W0")
    dag.mark_running("W1")
    blocked = dag.mark_failed("W1", "drift > 0.5%")
    assert blocked == ["W2", "W3"]
    assert dag.get("W2").status == NodeStatus.BLOCKED
    assert dag.get("W3").status == NodeStatus.BLOCKED

    dag.inject_repair(
        WorkNode("W1_REPAIR", "Fix drift", "REPAIR", depends_on=["W0"]),
        target_verify_node_id="W2",
    )
    assert dag.get("W2").status == NodeStatus.PENDING
    assert "W1_REPAIR" in dag.get("W2").depends_on


def test_dag_inject_repair_detects_cycle() -> None:
    dag = WorkDAG(
        [
            WorkNode("A", "A", "PLAN"),
            WorkNode("B", "B", "WORK", depends_on=["A"]),
        ]
    )
    with pytest.raises(CycleError):
        dag.inject_repair(WorkNode("R", "Repair", "REPAIR", depends_on=["B"]), target_verify_node_id="A")
