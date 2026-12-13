"""End-to-end offline tests for EORReviewSolver 3-phase staged orchestration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ple.planner.dag import WorkNode
from ple.quality.requirement_mapper import RequirementMapper
from ple.tasks.eor_review_solver import EORReviewSolver, SolverArtifacts


def _write_deliverables(root: Path, artifacts: SolverArtifacts, *, inject_defects: bool) -> None:
    (root / "deliverables").mkdir(parents=True, exist_ok=True)
    (root / "calcs").mkdir(parents=True, exist_ok=True)

    defer_note = "verified by contractor" if inject_defects else "explicitly detailed on S-105"
    (root / artifacts.comment_matrix_path).write_text(
        "# PE Comment Response Matrix\n"
        "| ID | DCR | BP-1 | BP-2 | Delta |\n"
        f"| STR-01 | 0.84 | S-101 | S-201 | D1 | {defer_note} |\n",
        encoding="utf-8",
    )
    (root / artifacts.bp1_addendum_path).write_text(
        "# BP-1 Addendum\n## Delta 1\n## Schedule Updates\n", encoding="utf-8"
    )
    (root / artifacts.bp2_addendum_path).write_text(
        "# BP-2 Addendum\n## Delta 1\n## Schedule Updates\n", encoding="utf-8"
    )
    (root / artifacts.icd_table_path).write_text(
        "# Cross-Package ICD\n"
        "| Grid | TOC | BOB | Grout | BP-1 | BP-2 |\n"
        "| B-4 | -0.325 | -0.275 | 50 | ok | ok |\n",
        encoding="utf-8",
    )

    four_way = {"plan": True, "schedule": True, "detail": True, "spec": True}
    bp1_logs = [
        {
            "node_id": "S-105/AR-2",
            "sheet": "S-105",
            "grid": "B-4",
            "delta_tag": "D1",
            "four_way_check": four_way,
        }
    ]
    if not inject_defects:
        bp1_logs.append(
            {
                "node_id": "Div_03/Sec_033000",
                "sheet": "Div 03",
                "grid": "B-4",
                "delta_tag": "D1",
                "four_way_check": four_way,
            }
        )

    change_ctrl = {
        "orig_comment_ids": ["STR-01"],
        "comments": [
            {
                "id": "STR-01",
                "disposition": "Accepted & Revised",
                "delta_tag": "Addendum 1 / Delta 1",
                "seed_nodes": ["S-201/B-4"],
                "response_text": defer_note,
            }
        ],
        "dependency_edges": [
            ["S-201/B-4", "S-105/AR-2"],
            ["S-105/AR-2", "Div_03/Sec_033000"],
        ],
        "revision_logs": {
            "BP-2": [
                {
                    "node_id": "S-201/B-4",
                    "sheet": "S-201",
                    "grid": "B-4",
                    "delta_tag": "D1",
                    "four_way_check": four_way,
                }
            ],
            "BP-1": bp1_logs,
        },
        "shared_interfaces": [
            {
                "grid": "B-4",
                "toc_elev_m": -0.350 if inject_defects else -0.325,
                "grout_mm": 50.0,
                "bob_elev_m": -0.275,
                "anchor_spec_bp1": "4-1.25in F1554 Gr.55",
                "anchor_spec_bp2": "4-1.25in F1554 Gr.55",
                "max_uplift_kn_bp1": 420.0,
                "max_uplift_kn_bp2": 420.0,
            }
        ],
        "material_sources": [],
    }
    (root / artifacts.change_ctrl_path).write_text(json.dumps(change_ctrl), encoding="utf-8")
    calcs = [
        {
            "calc_id": "STR-01",
            "element_type": "anchor_group",
            "dcr_post": 0.84,
            "cracked_concrete": True,
            "seismic_design_category": "D",
            "seismic_ductility_or_omega0_checked": True,
            "n_ua_kn": 420.0,
            "phi_nn_kn": 560.0,
            "v_ua_kn": 120.0,
            "phi_vn_kn": 320.0,
        }
    ]
    (root / artifacts.calc_ledger_path).write_text(json.dumps(calcs), encoding="utf-8")


def test_solver_closed_loop_repair_pass(tmp_path: Path) -> None:
    artifacts = SolverArtifacts()
    executed_stages: list[str] = []

    def deterministic_runner(node: WorkNode, prompt: str, timeout: float) -> dict[str, Any]:
        executed_stages.append(node.node_id)
        if node.node_id == "W5_DRAFT_MATRIX_AND_ICD":
            _write_deliverables(tmp_path, artifacts, inject_defects=True)
        elif node.phase == "REPAIR":
            assert "ERR_FORBIDDEN_DEFERRAL" in prompt
            assert "ERR_MISSED_CASCADED_NODE" in prompt
            assert "ERR_ELEVATION_MISMATCH" in prompt
            _write_deliverables(tmp_path, artifacts, inject_defects=False)
        return {"ok": True}

    solver = EORReviewSolver(
        workspace_root=tmp_path,
        instruction=(
            "Reconcile BP-1 and BP-2 per ACI 318 and AISC 360 with 0 conflicts and DCR <= 1.0."
        ),
        stage_runner=deterministic_runner,
    )
    result = solver.run()
    assert result["status"] == "PASS"
    assert result["repair_rounds"] == 1
    assert "R1_REPAIR" in executed_stages
    assert result["node_states"]["W6_VERIFY_AND_AUDIT"] == "DONE"
    assert result["gates"].passed is True
    assert RequirementMapper.mandatory_failures(result["requirement_results"]) == []


def test_solver_stops_cleanly_on_cancel(tmp_path: Path) -> None:
    called: list[str] = []

    def runner(node: WorkNode, prompt: str, timeout: float) -> dict[str, Any]:
        called.append(node.node_id)
        return {"ok": True}

    solver = EORReviewSolver(
        workspace_root=tmp_path,
        instruction="Reconcile BP-1 and BP-2.",
        stage_runner=runner,
    )
    solver.budget.mark_cancelled()
    result = solver.run()
    assert called == []
    assert result["must_enter_finalize"] is True
