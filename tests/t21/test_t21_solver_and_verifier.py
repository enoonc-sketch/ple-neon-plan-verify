"""Comprehensive tests for T21 staggered-grid MEP optimizer and 5-gate independent verifier."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from ple.engineering.t21_staggered_mep_optimizer import (
    build_t21_execution_plan,
    calc_duct_airflow,
    calc_hydraulics_dw,
    concentric_offset_shift,
    seg_to_aabb_exact_3d,
    seg_to_seg_exact_3d,
    solve_t21,
    verify_fabrication_angles,
)
from ple.planner.budget import BudgetSplit
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)
from ple.quality.t21_verifier import (
    T21_MANDATORY_REQ_IDS,
    _independent_colebrook_newton,
    build_t21_requirement_mapper,
    evaluate_t21_coverage,
    verify_t21_solution,
)


def _sample_t21_schema() -> dict[str, Any]:
    return {
        "ceiling_z_m": 6.0,
        "grid_step_m": 0.5,
        "z_layers_m": [3.75, 4.35],
        "columns": [
            {"id": "C-12", "x": 12.5, "y": 8.0, "w_bare_m": 0.50, "d_bare_m": 0.50, "fireproofing_m": 0.050},
            {"id": "C-21", "x": 9.5, "y": 13.0, "w_bare_m": 0.50, "d_bare_m": 0.50, "fireproofing_m": 0.050},
        ],
        "beams": [
            {"id": "B-04", "p1": [0.0, 8.0], "p2": [24.0, 8.0], "width_m": 0.40, "bos_m": 4.65},
            {"id": "B-07", "p1": [15.0, 6.0], "p2": [15.0, 14.0], "width_m": 0.40, "bos_m": 4.05},
        ],
        "nec_no_water_zones": [
            {"id": "NEC-PANEL-1", "bmin": [1.0, 1.0, 0.0], "bmax": [4.0, 3.0, 6.0]},
        ],
        "constraints": {
            "min_clear_z_m": 3.30,
            "ab_min_sep_m": 1.20,
            "busway_allowed_angles_deg": [45, 90],
            "busway_min_seg_m": 0.45,
            "duct_max_aspect_ratio": 4.0,
            "max_water_dp_kpa": 45.0,
            "max_air_dp_pa": 180.0,
        },
        "routes": [
            {
                "id": "BUS-A",
                "type": "busway",
                "path": "A",
                "r_env_m": 0.18,
                "start_m": [1.0, 5.5, 4.35],
                "end_m": [22.0, 5.5, 4.35],
            },
            {
                "id": "BUS-B",
                "type": "busway",
                "path": "B",
                "r_env_m": 0.18,
                "start_m": [1.0, 15.5, 4.35],
                "end_m": [22.0, 15.5, 4.35],
            },
            {
                "id": "PCW-A-MAIN",
                "type": "water",
                "path": "A",
                "id_m": 0.2027,
                "r_env_m": 0.195,
                "flow_m3_s": 0.065,
                "start_m": [1.0, 8.0, 3.75],
                "end_m": [22.0, 8.0, 3.75],
            },
            {
                "id": "PCW-B-MAIN",
                "type": "water",
                "path": "B",
                "id_m": 0.2027,
                "r_env_m": 0.195,
                "flow_m3_s": 0.065,
                "start_m": [1.0, 13.0, 3.75],
                "end_m": [22.0, 13.0, 3.75],
            },
            {
                "id": "DUCT-SUP-1",
                "type": "duct",
                "path": "COMMON",
                "width_m": 1.20,
                "height_m": 0.40,
                "r_env_m": 0.22,
                "flow_m3_s": 2.4,
                "start_m": [1.0, 10.5, 3.75],
                "end_m": [22.0, 10.5, 3.75],
            },
        ],
    }


def test_seg_to_aabb_exact_3d_diagonal_precision_vs_aabb_bloat() -> None:
    bmin, bmax = (12.2, 7.7, 0.0), (12.8, 8.3, 6.0)
    d = seg_to_aabb_exact_3d((11.2, 7.7, 3.75), (12.2, 6.7, 3.75), bmin, bmax)
    assert math.isclose(d, math.sqrt(0.5), rel_tol=1e-9)
    assert seg_to_aabb_exact_3d((12.0, 8.0, 3.75), (13.0, 8.0, 3.75), bmin, bmax) == 0.0
    assert math.isclose(seg_to_aabb_exact_3d((11.2, 8.0, 3.75), (11.2, 8.0, 3.75), bmin, bmax), 1.0, rel_tol=1e-9)


def test_seg_to_seg_exact_3d() -> None:
    assert math.isclose(seg_to_seg_exact_3d((0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (0.0, 2.0, 0.0), (5.0, 2.0, 0.0)), 2.0)
    assert math.isclose(seg_to_seg_exact_3d((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (1.0, -1.0, 3.0), (1.0, 1.0, 3.0)), 3.0)


def test_fabrication_angles_min_segment_and_concentric_offset() -> None:
    valid_wps = [(0.0, 0.0, 4.0), (2.0, 0.0, 4.0), (3.0, 1.0, 4.0), (5.0, 1.0, 4.0)]
    res_ok = verify_fabrication_angles(valid_wps, [45, 90], min_seg_m=0.45)
    assert res_ok["passed"] is True
    assert [f["angle_deg"] for f in res_ok["fittings"]] == [45.0, 45.0]

    bad_angle = [(0.0, 0.0, 4.0), (2.0, 0.0, 4.0), (4.0, 1.0, 4.0)]
    res_bad = verify_fabrication_angles(bad_angle, [45, 90], min_seg_m=0.45)
    assert res_bad["passed"] is False
    assert any("not in allowed" in v for v in res_bad["violations"])

    short_seg = [(0.0, 0.0, 4.0), (0.38, 0.0, 4.0), (1.38, 1.0, 4.0)]
    res_short = verify_fabrication_angles(short_seg, [45, 90], min_seg_m=0.45)
    assert res_short["passed"] is False
    assert any("< min_seg_m" in v for v in res_short["violations"])

    assert math.isclose(concentric_offset_shift(0.5, 45.0), 0.5 * math.tan(math.radians(22.5)), rel_tol=1e-9)


def test_hydraulics_dw_45_vs_90_and_independent_newton_crosscheck() -> None:
    wps_45 = [
        (0.0, 0.0, 3.75),
        (10.0, 0.0, 3.75),
        (11.0, 1.0, 3.75),
        (13.0, 1.0, 3.75),
        (14.0, 0.0, 3.75),
        (25.0, 0.0, 3.75),
        (26.0, 1.0, 3.75),
        (28.0, 1.0, 3.75),
        (29.0, 0.0, 3.75),
        (40.0, 0.0, 3.75),
        (41.0, 1.0, 3.75),
        (43.0, 1.0, 3.75),
        (44.0, 0.0, 3.75),
        (60.0, 0.0, 3.75),
    ]
    wps_90 = [
        (0.0, 0.0, 3.75),
        (10.0, 0.0, 3.75),
        (10.0, 1.0, 3.75),
        (14.0, 1.0, 3.75),
        (14.0, 0.0, 3.75),
        (25.0, 0.0, 3.75),
        (25.0, 1.0, 3.75),
        (29.0, 1.0, 3.75),
        (29.0, 0.0, 3.75),
        (40.0, 0.0, 3.75),
        (40.0, 1.0, 3.75),
        (44.0, 1.0, 3.75),
        (44.0, 0.0, 3.75),
        (60.0, 0.0, 3.75),
    ]
    h45 = calc_hydraulics_dw(wps_45, d_in_m=0.2027, flow_m3_s=0.065)
    h90 = calc_hydraulics_dw(wps_90, d_in_m=0.2027, flow_m3_s=0.065)
    assert h45["elbow_counts"] == {45: 12, 90: 0}
    assert h90["elbow_counts"] == {45: 0, 90: 12}
    assert h45["dp_total_kpa"] < h90["dp_total_kpa"] * 0.65
    assert h45["dp_total_kpa"] <= 45.0

    f_newton = _independent_colebrook_newton(h45["reynolds"], 4.5e-5 / 0.2027)
    rel_diff = abs(f_newton - h45["friction_factor"]) / f_newton
    assert rel_diff < 0.005


def test_duct_airflow_turning_vanes_reduction() -> None:
    wps = [(0.0, 0.0, 3.75), (10.0, 0.0, 3.75), (10.0, 4.0, 3.75), (20.0, 4.0, 3.75)]
    with_vanes = calc_duct_airflow(wps, 1.20, 0.40, 2.4, turning_vanes=True)
    no_vanes = calc_duct_airflow(wps, 1.20, 0.40, 2.4, turning_vanes=False)
    assert with_vanes["aspect_ratio"] == 3.0
    assert with_vanes["dp_minor_pa"] < no_vanes["dp_minor_pa"]


def test_canonical_execution_plan_wiring() -> None:
    parsed, dag, budget, split = build_t21_execution_plan(
        "Verify staggered MEP per ASCE 7-22; input staggered_mep_t21.json; >= 1.20 m",
        total_timeout_s=21600.0,
    )
    assert isinstance(split, BudgetSplit)
    assert budget.split == split
    assert dag.validate_acyclic() == ["N1_PARSE", "N2_SOLVE", "N3_REPORT", "N4_VERIFY", "N5_FINALIZE"]
    assert "verify" in parsed.verbs


def test_end_to_end_solve_and_five_gates_pass_and_failure_injection(tmp_path: Path) -> None:
    in_path = tmp_path / "staggered_mep_t21.json"
    sol_path = tmp_path / "t21_solution.json"
    rep_path = tmp_path / "t21_design_report.md"
    ver_path = tmp_path / "t21_verify_report.json"

    in_path.write_text(json.dumps(_sample_t21_schema()), encoding="utf-8")
    rep_path.write_text(
        "\n".join(f"## Section {i} — Title {i}" for i in range(1, 6)),
        encoding="utf-8",
    )

    sol = solve_t21(in_path, sol_path)
    assert len(sol["routes"]) == 5

    ver = verify_t21_solution(sol_path, rep_path, ver_path)
    assert ver["overall_pass"] is True
    for gname in ("G1_EXACT_CLASH", "G2_FABRICATION", "G3_HYDRAULICS", "G4_2N_SEPARATION", "G5_CONSTRUCTABILITY"):
        assert ver["gates"][gname]["passed"] is True

    results = evaluate_t21_coverage(tmp_path, "t21_verify_report.json", "t21_design_report.md")
    assert RequirementMapper.mandatory_failures(results) == []
    assert len(results) == len(T21_MANDATORY_REQ_IDS)

    mapper = build_t21_requirement_mapper("t21_verify_report.json", "t21_design_report.md")
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement("REQ_UNMAPPED_EXTRA", "No predicate", "x.json", "x", mandatory=True, predicate=None)
        )

    bad_sol = json.loads(sol_path.read_text(encoding="utf-8"))
    for rt in bad_sol["routes"]:
        if rt["id"] == "PCW-B-MAIN":
            rt["waypoints_m"] = [[1.0, 8.8, 3.75], [22.0, 8.8, 3.75]]
    bad_sol_path = tmp_path / "bad_sol.json"
    bad_ver_path = tmp_path / "bad_ver.json"
    bad_sol_path.write_text(json.dumps(bad_sol), encoding="utf-8")
    bad_ver = verify_t21_solution(bad_sol_path, rep_path, bad_ver_path)
    assert bad_ver["gates"]["G4_2N_SEPARATION"]["passed"] is False
    assert bad_ver["overall_pass"] is False
