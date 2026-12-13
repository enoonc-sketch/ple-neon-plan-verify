"""Comprehensive tests for T11 solver and 5-gate independent verifier."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from ple.tasks.t11_landscape_solver import (
    Interval,
    Obstacle,
    build_t11_work_dag,
    compute_feasible_intervals,
    compute_max_feasible_capacity,
    export_t11_deliverables,
    solve_t11_revision,
)
from ple.tasks.t11_street_tree_verifier import (
    check_species_and_height,
    reconcile_plan_vs_schedule,
    run_t11_verification,
    verify_all_trees,
    verify_comment_closure,
    verify_statutory_count_and_waiver,
)


def _sample_t11_task() -> dict[str, Any]:
    return {
        "project_meta": {
            "project_name": "Civic Corridor Streetscape",
            "permit_no": "PRM-2026-1104",
            "resubmittal_round": "Resubmittal #2",
        },
        "frontage_length_m": 180.0,
        "effective_frontage_m": 180.0,
        "required_tree_spacing_m": 10.0,
        "min_tree_spacing_m": 7.62,
        "max_tree_spacing_m": 12.19,
        "overhead_max_height_m": 7.62,
        "max_species_share": 0.30,
        "default_sidewalk_w_m": 3.0,
        "root_barrier_credit_m": 0.30,
        "in_lieu_fee_per_tree": 1200.0,
        "clearances_m": {
            "hydrant": 3.05,
            "streetlight": 4.57,
            "driveway": 3.05,
            "curb_return": 9.14,
            "utility_line": 1.52,
            "ada_min_width": 1.52,
        },
        "approved_species": [
            {
                "code": "AC-RU",
                "botanical_name": "Acer rubrum",
                "common_name": "Red Maple",
                "category": "large_shade",
                "mature_height_m": 15.0,
                "mature_spread_m": 10.0,
                "min_caliper_mm": 63.5,
                "min_soil_vol_m3": 25.0,
            },
            {
                "code": "QU-BI",
                "botanical_name": "Quercus bicolor",
                "common_name": "Swamp White Oak",
                "category": "large_shade",
                "mature_height_m": 16.0,
                "mature_spread_m": 11.0,
                "min_caliper_mm": 63.5,
                "min_soil_vol_m3": 25.0,
            },
            {
                "code": "CA-BE",
                "botanical_name": "Carpinus betulus 'Fastigiata'",
                "common_name": "Columnar Hornbeam",
                "category": "columnar",
                "mature_height_m": 10.5,
                "mature_spread_m": 4.5,
                "min_caliper_mm": 50.8,
                "min_soil_vol_m3": 18.0,
            },
            {
                "code": "AM-LA",
                "botanical_name": "Amelanchier laevis",
                "common_name": "Allegheny Serviceberry",
                "category": "small_understory",
                "mature_height_m": 6.1,
                "mature_spread_m": 4.8,
                "min_caliper_mm": 50.8,
                "min_soil_vol_m3": 12.0,
            },
            {
                "code": "CE-CA",
                "botanical_name": "Cercis canadensis",
                "common_name": "Eastern Redbud",
                "category": "small_understory",
                "mature_height_m": 6.7,
                "mature_spread_m": 5.5,
                "min_caliper_mm": 50.8,
                "min_soil_vol_m3": 12.0,
            },
            {
                "code": "SY-RE",
                "botanical_name": "Syringa reticulata",
                "common_name": "Japanese Tree Lilac",
                "category": "small_understory",
                "mature_height_m": 6.4,
                "mature_spread_m": 4.9,
                "min_caliper_mm": 50.8,
                "min_soil_vol_m3": 12.0,
            },
        ],
        "obstacles": [
            {"id": "ST-TRI-01", "type": "sight_triangle", "station_range_m": [0.0, 11.5]},
            {"id": "FH-01", "type": "hydrant", "station_m": 24.5},
            {"id": "SL-01", "type": "streetlight", "station_m": 31.0},
            {"id": "DW-01", "type": "driveway", "station_m": 52.0},
            {"id": "OHL-1", "type": "overhead_power", "station_range_m": [60.0, 120.0]},
            {"id": "WL-01", "type": "utility_line", "station_m": 136.0},
        ],
        "existing_trees": [
            {"tree_id": "ST-01", "species_code": "AC-RU", "station_m": 13.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-02", "species_code": "AC-RU", "station_m": 25.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-03", "species_code": "QU-BI", "station_m": 37.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-04", "species_code": "AC-RU", "station_m": 62.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-05", "species_code": "AC-RU", "station_m": 71.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-06", "species_code": "AC-RU", "station_m": 80.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-07", "species_code": "AC-RU", "station_m": 89.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-08", "species_code": "AM-LA", "station_m": 98.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-09", "species_code": "AM-LA", "station_m": 106.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-10", "species_code": "QU-BI", "station_m": 126.0, "pit_w_m": 1.2, "sidewalk_w_m": 2.4},
            {"tree_id": "ST-11", "species_code": "QU-BI", "station_m": 135.2, "pit_w_m": 1.2, "sidewalk_w_m": 2.4},
            {"tree_id": "ST-12", "species_code": "CA-BE", "station_m": 154.0, "pit_w_m": 1.2, "sidewalk_w_m": 2.4},
            {"tree_id": "ST-13", "species_code": "QU-BI", "station_m": 162.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-14", "species_code": "CA-BE", "station_m": 170.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
            {"tree_id": "ST-15", "species_code": "CA-BE", "station_m": 178.0, "pit_w_m": 1.2, "sidewalk_w_m": 3.0},
        ],
        "review_comments": [
            {
                "comment_id": "TRF-01",
                "department": "Traffic",
                "sheet": "L-101",
                "summary": "ST-01 intrudes into intersection sight triangle [0, 12m].",
                "target_tree_ids": ["ST-01"],
            },
            {
                "comment_id": "FIR-01",
                "department": "Fire",
                "sheet": "L-101",
                "summary": "ST-02 violates 3.05m hydrant clearance at FH-01.",
                "target_tree_ids": ["ST-02"],
            },
            {
                "comment_id": "FOR-01",
                "department": "Forestry",
                "sheet": "L-101",
                "summary": "Replace tall AC-RU under overhead power with approved small trees (<=30% diversity).",
                "target_tree_ids": ["ST-04", "ST-05", "ST-06", "ST-07"],
            },
            {
                "comment_id": "ENG-01",
                "department": "Engineering",
                "sheet": "L-101",
                "summary": "Maintain >= 1.52m ADA pedestrian clear width on 2.4m sidewalk.",
                "target_tree_ids": ["ST-10", "ST-12"],
            },
            {
                "comment_id": "UTL-01",
                "department": "Utilities",
                "sheet": "L-101",
                "summary": "ST-11 conflicts with water line WL-01; relocate and add root barrier.",
                "target_tree_ids": ["ST-11"],
            },
            {
                "comment_id": "FOR-02",
                "department": "Forestry",
                "sheet": "L-102",
                "summary": "Meet statutory 18-tree frontage requirement and sync Plant Schedule 1:1.",
                "target_tree_ids": [],
            },
        ],
    }


def test_feasible_interval_union_difference_and_overhead_partition() -> None:
    obstacles = [
        Obstacle("ST-TRI-01", "sight_triangle", station_range_m=(0.0, 12.0)),
        Obstacle("FH-01", "hydrant", station_m=24.5),
        Obstacle("SL-01", "streetlight", station_m=31.0),
        Obstacle("OHL-1", "overhead_power", station_range_m=(60.0, 120.0)),
    ]
    clearances = {"hydrant": 3.05, "streetlight": 4.57}
    zones = compute_feasible_intervals(180.0, obstacles, clearances)

    # FH-01 [21.45, 27.55] and SL-01 [26.43, 35.57] merge into [21.45, 35.57]
    assert Interval(21.45, 35.57) in zones["forbidden"]
    assert zones["feasible_overhead"] == [Interval(60.0, 120.0)]
    assert all(iv.end <= 21.45 + 1e-6 or iv.start >= 35.57 - 1e-6 for iv in zones["feasible_all"])
    assert compute_max_feasible_capacity(zones["feasible_all"], 7.62) >= 18


def test_t11_solver_end_to_end_passes_all_five_gates(tmp_path: Path) -> None:
    task = _sample_t11_task()
    dag = build_t11_work_dag()
    assert dag.validate_acyclic()[0] == "N1_PARSE"
    assert dag.validate_acyclic()[-1] == "N7_FINALIZE"

    sol = solve_t11_revision(task)
    report = run_t11_verification(task, sol)

    assert report.passed_all is True, report.to_dict()
    assert report.failed_veto == ()
    assert report.unmapped_mandatory == ()
    assert sol["planted_count"] + sol["in_lieu_count"] >= 18

    # Verify ST-02 avoided both FH-01 and SL-01 without secondary collision
    st02 = next(t for t in sol["trees_revised"] if t["tree_id"] == "ST-02")
    assert abs(st02["station_m"] - 24.5) >= 3.05 - 1e-6
    assert abs(st02["station_m"] - 31.0) >= 4.57 - 1e-6

    # Export check
    out = export_t11_deliverables(sol, tmp_path)
    assert Path(out["revised_json"]).exists()
    assert Path(out["plant_schedule_csv"]).exists()
    assert Path(out["comment_response_md"]).exists()


def test_verifier_catches_secondary_collision_and_ada_violation() -> None:
    task = _sample_t11_task()
    sol = solve_t11_revision(task)
    bad_trees = copy.deepcopy(sol["trees_revised"])
    # Inject classic secondary collision: move ST-02 to Sta 28.5 (clears FH-01, hits SL-01)
    for t in bad_trees:
        if t["tree_id"] == "ST-02":
            t["station_m"] = 28.5
        if t["tree_id"] == "ST-10":
            t["ada_clear_m"] = 1.20

    ok, errs = verify_all_trees(bad_trees, task["obstacles"], task["clearances_m"], 7.62, 0.30)
    assert ok is False
    assert any("SL-01" in e for e in errs)
    assert any("ADA clear width" in e for e in errs)


def test_verifier_catches_overhead_height_whitelist_and_diversity() -> None:
    task = _sample_t11_task()
    sol = solve_t11_revision(task)
    bad_trees = copy.deepcopy(sol["trees_revised"])
    bad_trees[4]["species_code"] = "AC-RU"  # tall tree under overhead power
    bad_trees[0]["species_code"] = "UNLISTED-99"

    ok, errs = check_species_and_height(bad_trees, task["obstacles"], task["approved_species"], 7.62, 0.30)
    assert ok is False
    assert any("not in approved municipal whitelist" in e for e in errs)
    assert any("under overhead power" in e for e in errs)

    # Diversity cap (>30%)
    mono_trees = copy.deepcopy(sol["trees_revised"])
    for t in mono_trees[:7]:
        t["species_code"] = "AM-LA"
    ok_div, errs_div = check_species_and_height(mono_trees, task["obstacles"], task["approved_species"], 7.62, 0.30)
    assert ok_div is False
    assert any("exceeds cap 30%" in e for e in errs_div)


def test_verifier_catches_schedule_mismatch_vague_reply_and_unjustified_waiver() -> None:
    task = _sample_t11_task()
    sol = solve_t11_revision(task)

    # Gate 4: schedule mismatch
    bad_sched = copy.deepcopy(sol["plant_schedule"])
    bad_sched[0]["qty_revised"] = max(0, bad_sched[0]["qty_revised"] - 1)
    ok_sched, errs_sched = reconcile_plan_vs_schedule(sol["trees_revised"], bad_sched, sol["revision_block"])
    assert ok_sched is False
    assert any("mismatch" in e.lower() for e in errs_sched)

    # Gate 1: vague reply ("已修改")
    bad_resp = copy.deepcopy(sol["review_comments"])
    bad_resp[-1]["action_taken"] = "已修改"
    ok_resp, errs_resp = verify_comment_closure(task["review_comments"], bad_resp)
    assert ok_resp is False
    assert any("vague/empty" in e for e in errs_resp)

    # Gate 3a: unjustified in-lieu waiver when feasible capacity still has room
    bad_sol = copy.deepcopy(sol)
    bad_sol["trees_revised"] = bad_sol["trees_revised"][:10]
    bad_sol["in_lieu_count"] = 8
    ok_cnt, errs_cnt = verify_statutory_count_and_waiver(task, bad_sol)
    assert ok_cnt is False
    assert any("Unjustified in-lieu/waiver" in e for e in errs_cnt)
