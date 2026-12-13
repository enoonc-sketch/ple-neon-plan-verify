from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from ple.engineering.t12_datacenter_site_ifc import (
    IfcBackendStatus,
    PureStepIfcWriter,
    UnmappedMandatoryRequirementError,
    apply_step_fallback_replan,
    audit_ifc_roundtrip,
    build_ifc_model,
    build_t12_budget,
    build_t12_dag,
    build_t12_requirement_mapper,
    ensure_ifcopenshell,
    prismoidal_pond_volume,
    solve_grading_and_detention,
    validate_2d_zoning,
    verify_t12_requirements,
    verify_wheel_sha256,
)
from ple.planner.dag import NodeStatus
from ple.quality.requirement_mapper import RequirementMapper


def _compliant_site_cfg() -> dict[str, Any]:
    """合成合规测试夹具（依据 T12 §3.2 Schema 结构，非任何题目硬编码答案）。"""
    return {
        "ifc_config": {
            "schema": "IFC4",
            "length_unit": "METRE",
            "origin_offset_easting": 500000.0,
            "origin_offset_northing": 4000000.0,
            "true_north_deg": 0.0,
            "crs_name": "EPSG:32616",
        },
        "parcel": {
            "boundary_xy": [[0, 0], [240, 0], [240, 180], [0, 180]],
            "setbacks_m": {"front": 15.0, "side": 10.0, "rear": 10.0},
            "max_coverage": 0.40,
            "max_impervious": 0.75,
        },
        "fire_access": {
            "clear_width_m": 8.0,
            "aerial_width_m": 8.0,
            "inner_turn_radius_m": 8.5,
            "outer_turn_radius_m": 16.5,
            "max_dead_end_m": 0.0,
            "has_turnaround": True,
        },
        "parking": {
            "total_stalls": 80,
            "ada_stalls": 4,
            "van_ada_stalls": 1,
        },
        "safety_rules": {
            "min_gen_to_bldg_m": 9.0,
        },
        "grading": {
            "bfe_m": 98.0,
            "main_bldg_ffe_m": 100.5,
            "min_bfe_freeboard_m": 0.6,
            "apron_3m_samples": [
                {"side": "N", "elev_m": 100.30, "offset_m": 3.0},
                {"side": "S", "elev_m": 100.30, "offset_m": 3.0},
                {"side": "E", "elev_m": 100.28, "offset_m": 3.0},
                {"side": "W", "elev_m": 100.29, "offset_m": 3.0},
            ],
            "min_slope_pct": 0.5,
            "max_road_slope_pct": 6.0,
            "ada_ramp_slope_pct": 5.0,
            "drainage_paths": [
                {"id": "DP-1", "z_start_m": 100.25, "z_end_m": 99.10, "length_m": 95.0, "is_road": True},
                {"id": "DP-2", "z_start_m": 99.10, "z_end_m": 98.60, "length_m": 45.0, "is_road": False},
            ],
            "detention_req_m3": 3500.0,
            "detention_pond": {
                "hwl_m": 98.65,
                "stages": [
                    {"elev_m": 96.50, "area_m2": 1200.0},
                    {"elev_m": 97.50, "area_m2": 1500.0},
                    {"elev_m": 99.00, "area_m2": 1900.0},
                ],
            },
            "max_boundary_grade_diff_m": 1.6,
            "min_boundary_slope_buffer_m": 4.0,
        },
        "elements": [
            {
                "id": "BLDG-DC1",
                "ifc_class": "IfcBuilding",
                "role": "datahall",
                "footprint_xy": [[40, 50], [140, 50], [140, 110], [40, 110]],
                "z_bot": 100.5,
                "height": 14.0,
                "impervious": True,
                "pset": {"Function": "DataHall", "FFE_m": 100.5},
            },
            {
                "id": "GEN-YARD-01",
                "ifc_class": "IfcCivilElement",
                "role": "generator_yard",
                "footprint_xy": [[150, 60], [190, 60], [190, 90], [150, 90]],
                "z_bot": 100.0,
                "height": 4.5,
                "impervious": True,
                "pset": {"Function": "GeneratorYard"},
            },
            {
                "id": "FIRE-LOOP-01",
                "ifc_class": "IfcCivilElement",
                "role": "fire_lane",
                "footprint_xy": [[20, 20], [160, 20], [160, 35], [20, 35]],
                "z_bot": 99.8,
                "height": 0.25,
                "impervious": True,
                "pset": {"Function": "FireLane"},
            },
            {
                "id": "POND-01",
                "ifc_class": "IfcGeographicElement",
                "role": "detention_pond",
                "footprint_xy": [[180, 15], [225, 15], [225, 55], [180, 55]],
                "z_bot": 96.5,
                "height": 2.5,
                "impervious": False,
                "pset": {"Function": "DetentionPond", "Volume_m3": 3893.75},
            },
        ],
    }


def test_validate_2d_zoning_compliant_passes() -> None:
    cfg = _compliant_site_cfg()
    res = validate_2d_zoning(cfg)
    assert res.passed is True
    assert res.parcel_area_m2 == 43200.0
    assert res.roof_area_m2 == 6000.0
    assert res.lot_coverage == pytest.approx(6000.0 / 43200.0, abs=1e-4)
    assert res.ada_parking_required == 4
    assert res.van_ada_required == 1


def test_validate_2d_zoning_catches_setback_impervious_fire_and_schema_violations() -> None:
    cfg = _compliant_site_cfg()
    cfg["elements"][1]["footprint_xy"] = [[225, 60], [238, 60], [238, 90], [225, 90]]
    cfg["elements"][2]["ifc_class"] = "IfcRoad"
    cfg["parcel"]["max_impervious"] = 0.10
    cfg["fire_access"]["aerial_width_m"] = 6.5
    cfg["fire_access"]["inner_turn_radius_m"] = 6.0

    res = validate_2d_zoning(cfg)
    codes = {i.code for i in res.issues if i.severity == "FATAL"}
    assert res.passed is False
    assert "ERR_SETBACK_VIOLATION" in codes
    assert "ERR_SCHEMA_CLASS_MISMATCH" in codes
    assert "ERR_IMPERVIOUS_EXCEEDED" in codes
    assert "ERR_AERIAL_WIDTH" in codes
    assert "ERR_TURN_INNER_RADIUS" in codes


def test_solve_grading_and_detention_pass_and_backslope_fail() -> None:
    cfg = _compliant_site_cfg()
    ok_res = solve_grading_and_detention(cfg)
    assert ok_res.passed is True
    assert ok_res.ffe_freeboard_m == 2.5
    expected_v = prismoidal_pond_volume(cfg["grading"]["detention_pond"]["stages"])
    assert ok_res.detention_volume_m3 == round(expected_v, 2)
    assert ok_res.detention_volume_m3 > 3500.0
    assert ok_res.detention_freeboard_m == 0.35
    assert ok_res.retaining_wall_required is True

    bad = deepcopy(cfg)
    bad["grading"]["apron_3m_samples"][0]["elev_m"] = 100.55
    bad["grading"]["detention_req_m3"] = 5000.0
    bad["grading"]["detention_pond"]["hwl_m"] = 98.85
    bad_res = solve_grading_and_detention(bad)
    codes = {i.code for i in bad_res.issues if i.severity == "FATAL"}
    assert bad_res.passed is False
    assert "ERR_APRON_BACKSLOPE" in codes
    assert "ERR_DETENTION_UNDERCAPACITY" in codes
    assert "ERR_DETENTION_FREEBOARD" in codes


def test_ifcopenshell_wheel_hash_mismatch_triggers_step_fallback_and_dag_replan(tmp_path: Path) -> None:
    fake_whl = tmp_path / "ifcopenshell-0.8.0-cp312-cp312-manylinux_2_28_x86_64.whl"
    fake_whl.write_bytes(b"corrupted-wheel-bytes-simulating-docker-hash-drift")

    ok, msg = verify_wheel_sha256(fake_whl, "0" * 64)
    assert ok is False
    assert "SHA256 mismatch" in msg

    status = ensure_ifcopenshell(
        allow_pip_install=True,
        wheel_dir=tmp_path,
        expected_sha256="0" * 64,
    )
    if status.backend == "pure_step_fallback":
        assert status.hash_warning is not None
        assert "SHA256 mismatch" in status.hash_warning

    dag = build_t12_dag()
    dag.mark_done("N01_DISCOVER")
    dag.mark_failed("N02_ENV_IFC", "wheel hash mismatch")
    fallback = apply_step_fallback_replan(dag)
    assert fallback.node_id == "N02B_STEP_FALLBACK"
    assert set(dag.get("N05_COMPILE_IFC").depends_on) == {"N02B_STEP_FALLBACK", "N04_GRADING_POND"}
    assert dag.get("N05_COMPILE_IFC").status == NodeStatus.PENDING


def test_pure_step_compile_and_independent_roundtrip_audit_plus_scale_trap(tmp_path: Path) -> None:
    cfg = _compliant_site_cfg()
    ifc_path = tmp_path / "data_center_site.ifc"
    fallback_status = IfcBackendStatus(
        backend="pure_step_fallback",
        version=None,
        has_api=False,
        has_validate=False,
    )
    used_backend = build_ifc_model(cfg, ifc_path, fallback_status)
    assert used_backend == "pure_step_fallback"
    assert ifc_path.exists()

    audit = audit_ifc_roundtrip(ifc_path, fallback_status)
    assert audit.passed is True
    assert audit.schema == "IFC4"
    assert audit.length_unit == "METRE"
    assert audit.orphan_products == []
    assert audit.total_roof_area_m2 == 6000.0
    assert audit.total_impervious_area_m2 == 9300.0
    assert 20.0 < audit.building_bbox_m["dx_m"] < 500.0

    corrupted_ifc = tmp_path / "mini_scale_bug.ifc"
    raw = ifc_path.read_text(encoding="utf-8")
    corrupted_ifc.write_text(
        raw.replace("IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.);", "IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);"),
        encoding="utf-8",
    )
    bad_audit = audit_ifc_roundtrip(corrupted_ifc, fallback_status)
    codes = {i.code for i in bad_audit.issues if i.severity == "FATAL"}
    assert bad_audit.passed is False
    assert "ERR_SCALE_SANITY" in codes


def test_t12_budget_and_requirement_mapper_end_to_end(tmp_path: Path) -> None:
    cfg = _compliant_site_cfg()
    zoning = validate_2d_zoning(cfg)
    grading = solve_grading_and_detention(cfg)

    ifc_path = tmp_path / "data_center_site.ifc"
    PureStepIfcWriter("IFC4").write(cfg, ifc_path)
    fallback_status = IfcBackendStatus("pure_step_fallback", None, False, False)
    roundtrip = audit_ifc_roundtrip(ifc_path, fallback_status)

    report_path = tmp_path / "site_validation_report.md"
    report_path.write_text(
        "# T12 Report\n## 1. 经济技术指标汇总\n## 2. 消防与竖向排水计算\n## 3. IFC 信息架构\n## 4. 独立逆向审计结果\n",
        encoding="utf-8",
    )
    plot_path = tmp_path / "plan_view.png"
    plot_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 2500)

    budget = build_t12_budget(total_timeout_s=21600.0, clock=lambda: 100.0)
    assert budget.must_enter_finalize() is False

    ctx = {
        "ifc_path": str(ifc_path),
        "roundtrip": roundtrip,
        "zoning": zoning,
        "grading": grading,
        "report_path": str(report_path),
        "plan_plot_path": str(plot_path),
    }
    results = verify_t12_requirements(ctx, strict=True)
    assert len(results) == 6
    assert RequirementMapper.mandatory_failures(results) == []

    incomplete_mapper = build_t12_requirement_mapper()
    incomplete_mapper._items.pop()
    with pytest.raises(UnmappedMandatoryRequirementError):
        verify_t12_requirements(ctx, mapper=incomplete_mapper, strict=True)
