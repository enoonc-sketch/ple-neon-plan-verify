from __future__ import annotations

import pytest

from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode


def test_dag_topological_sort_and_ready_queue() -> None:
    dag = WorkDAG(
        [
            WorkNode("N1_extract_site_mass", "extract", "PLAN"),
            WorkNode("N2_calc_cs_and_weights", "calc", "WORK", depends_on=["N1_extract_site_mass"]),
            WorkNode("N3_diaphragm_fpx_collectors", "fpx", "WORK", depends_on=["N2_calc_cs_and_weights"]),
            WorkNode("N4_shear_walls_and_ot", "walls", "WORK", depends_on=["N3_diaphragm_fpx_collectors"]),
            WorkNode("N5_verify_gates_and_mapper", "verify", "VERIFY", depends_on=["N4_shear_walls_and_ot"]),
            WorkNode(
                "N6_render_report_and_finalize",
                "finalize",
                "FINALIZE",
                depends_on=["N5_verify_gates_and_mapper"],
            ),
        ]
    )
    order = dag.validate_acyclic()
    assert order == [
        "N1_extract_site_mass",
        "N2_calc_cs_and_weights",
        "N3_diaphragm_fpx_collectors",
        "N4_shear_walls_and_ot",
        "N5_verify_gates_and_mapper",
        "N6_render_report_and_finalize",
    ]
    assert [n.node_id for n in dag.ready_queue()] == ["N1_extract_site_mass"]
    dag.mark_done("N1_extract_site_mass")
    assert [n.node_id for n in dag.ready_queue()] == ["N2_calc_cs_and_weights"]


def test_dag_cycle_raises_canonical_cycle_error() -> None:
    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "a", "WORK", depends_on=["B"]),
                WorkNode("B", "b", "WORK", depends_on=["A"]),
            ]
        )


def test_dag_failed_propagates_blocked_after_retries_exhausted() -> None:
    dag = WorkDAG(
        [
            WorkNode("N1", "extract", "PLAN", max_retries=0),
            WorkNode("N2", "solve", "WORK", depends_on=["N1"]),
            WorkNode("N3", "verify", "VERIFY", depends_on=["N2"]),
        ]
    )
    blocked = dag.mark_failed("N1", "parse error")
    assert blocked == ["N2", "N3"]
    assert dag.get("N3").status == NodeStatus.BLOCKED


def test_dag_inject_repair_unblocks_verify() -> None:
    dag = WorkDAG(
        [
            WorkNode("N1", "solve", "WORK"),
            WorkNode("N2", "verify", "VERIFY", depends_on=["N1"], max_retries=0),
        ]
    )
    dag.mark_done("N1")
    dag.mark_failed("N2", "V3 equilibrium fail")
    dag.inject_repair(WorkNode("R1", "fix_mass_split", "WORK", depends_on=["N1"]), "N2")
    assert [n.node_id for n in dag.ready_queue()] == ["R1"]
