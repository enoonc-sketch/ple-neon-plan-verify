from __future__ import annotations

from typing import Any

import pytest

from ple.engineering.t15_construction_loads_checker import (
    check_crash_deck_impact,
    check_critical_lift,
    check_existing_roof_capacity,
    design_spreader_beam,
)
from ple.quality.t15_verifier import run_t15_verification
from ple.solvers.t15_frame_extension_solver import T15FrameExtensionSolver


def _fixture_pkg_input() -> dict[str, Any]:
    return {
        "existing_structure": {
            "roof_allow_live_kpa": 1.0,
            "roof_reserve_cap_kpa": 1.5,
            "has_pt_tendons": True,
            "grid_spacing_m": [8.0, 8.0],
        },
        "new_frame": {
            "max_piece_mass_kg": 2400.0,
            "total_columns": 12,
            "connection_type": "Exposed existing column stub + welded/bolted splice",
        },
        "crane_plan": {
            "crane_type": "120t Mobile Crane",
            "max_radius_m": 32.0,
            "rated_cap_at_radius_kg": 4800.0,
            "rigging_mass_kg": 350.0,
            "over_occupied_fly_zone": True,
        },
        "occupancy": {
            "use": "Occupied Office / Lab",
            "noisy_work_window": "Weekends & 19:00-06:00",
            "max_ppv_mm_s": 5.0,
            "zero_leak_critical": True,
        },
        "phasing": {"zones": 4, "max_open_penetrations_per_day": 2},
    }


def _fixture_calc_inputs() -> dict[str, Any]:
    return {
        "roof": {
            "exist_dl_kpa": 4.20,
            "phi_r_roof_kpa": 8.14,
            "crash_deck_dl_kpa": 0.45,
            "const_live_cl_kpa": 1.20,
            "const_material_cp_kpa": 0.25,
            "require_crash_deck_weight": True,
        },
        "spreader": {
            "stack_kn": 60.0,
            "span_m": 8.0,
            "fy_mpa": 345.0,
            "zx_mm3": 610_000.0,
            "web_area_mm2": 1798.0,
            "r_exist_col_kn": 1850.0,
            "phi_pn_col_kn": 2400.0,
            "n_beams": 2,
            "beam_self_weight_kn_m": 0.38,
            "bearing_on_primary_columns": True,
        },
        "crash_deck_impact": {
            "dropped_mass_kg": 25.0,
            "drop_height_m": 4.0,
            "cushion_deflection_m": 0.04,
            "deck_punching_capacity_kn": 12.0,
        },
        "critical_lift": {
            "piece_kg": 2400.0,
            "rigging_kg": 350.0,
            "hook_block_kg": 450.0,
            "chart_cap_kg": 4800.0,
            "outrigger_kn": 420.0,
            "soil_allow_kpa": 150.0,
            "provided_pad_area_m2": 4.0,
            "over_occupied_fly_zone": True,
            "has_exclusion_zone_or_crash_deck": True,
            "wind_cutoff_mph": 22.0,
        },
    }


def _make_method_md() -> str:
    return (
        "Section 1 Executive Summary\n"
        "Section 2 Structural Safety & ASCE/SEI 37 Construction Loads\n"
        "Section 3 Critical Lift Plan OSHA 1926.753\n"
        "Section 4 Hold Point 1 Hold Point 2 Hold Point 3 Hold Point 4 Hold Point 5\n"
        "Section 5 Five-Protection Plans NFPA 241\n"
        "Section 6 Real-Time SHM PPV Red 停工阈值\n"
    )


def _round1_defective_bundle() -> dict[str, Any]:
    return {
        "method_package_md": _make_method_md(),
        "controls_json": {
            "stage0_gpr_hold_point": True,
            "dunnage_over_primary_columns_only": True,
            "hot_work": {"ahu_intake_sealed": False, "fire_watch_minutes": 45},
            "erection": {"temp_bracing_every_bay": False},
            "waterproofing": {"rigid_waterproof_caps": True, "planned_open_penetrations": 2},
            "shm_thresholds": {"red_ppv_mm_s": 4.5, "has_three_tier_levels": True},
        },
        "schedule_tasks": [
            {"id": "S4-CORE", "name": "Column Stub Coring", "is_noisy": True, "scheduled_window": "WEEKDAY_DAYTIME"},
            {"id": "S5-LIFT", "name": "Steel Frame Lift", "is_overhead_lift": True, "scheduled_window": "WEEKEND"},
        ],
    }


def _round2_fixed_bundle() -> dict[str, Any]:
    return {
        "method_package_md": _make_method_md(),
        "controls_json": {
            "stage0_gpr_hold_point": True,
            "dunnage_over_primary_columns_only": True,
            "hot_work": {"ahu_intake_sealed": True, "fire_watch_minutes": 45},
            "erection": {"temp_bracing_every_bay": True},
            "waterproofing": {"rigid_waterproof_caps": True, "planned_open_penetrations": 2},
            "shm_thresholds": {"red_ppv_mm_s": 4.5, "has_three_tier_levels": True},
        },
        "schedule_tasks": [
            {"id": "S4-CORE", "name": "Column Stub Coring", "is_noisy": True, "scheduled_window": "NIGHT_19_06"},
            {"id": "S5-LIFT", "name": "Steel Frame Lift", "is_overhead_lift": True, "scheduled_window": "WEEKEND"},
        ],
    }


def test_t15_roof_capacity_asce37_and_crash_deck_veto() -> None:
    res = check_existing_roof_capacity(**_fixture_calc_inputs()["roof"])
    assert res.q_const_u_kpa == pytest.approx(7.66, abs=0.01)
    assert res.dcr == pytest.approx(0.941, abs=0.001)
    assert res.passed is True
    assert res.crash_deck_included is True

    omitted = check_existing_roof_capacity(
        exist_dl_kpa=4.20, phi_r_roof_kpa=8.14, crash_deck_dl_kpa=0.0, const_live_cl_kpa=1.20
    )
    assert omitted.passed is False
    assert omitted.crash_deck_included is False


def test_t15_spreader_beam_flexure_shear_and_column_reaction() -> None:
    res = design_spreader_beam(**_fixture_calc_inputs()["spreader"])
    assert res.mu_knm_per_beam == pytest.approx(99.648, abs=0.01)
    assert res.vu_kn_per_beam == pytest.approx(25.824, abs=0.01)
    assert res.r_col_u_kn == pytest.approx(1901.648, abs=0.01)
    assert res.dcr_column == pytest.approx(0.7924, abs=0.001)
    assert res.passed is True


def test_t15_crash_deck_impact_daf_and_force() -> None:
    res = check_crash_deck_impact(**_fixture_calc_inputs()["crash_deck_impact"])
    assert res.dynamic_amplification_factor == pytest.approx(15.177, abs=0.01)
    assert res.f_imp_kn == pytest.approx(3.722, abs=0.01)
    assert res.passed is True


def test_t15_critical_lift_over_occupied_and_outrigger_bearing() -> None:
    res = check_critical_lift(**_fixture_calc_inputs()["critical_lift"])
    assert res.utilization_pct == pytest.approx(66.67, abs=0.01)
    assert res.is_critical_lift is True
    assert res.outrigger_sigma_kpa == pytest.approx(105.0, abs=0.01)
    assert res.pad_dcr == pytest.approx(0.700, abs=0.001)
    assert res.passed is True


def test_t15_verifier_round1_veto_6_7_8_and_round2_all_pass() -> None:
    pkg = _fixture_pkg_input()
    calcs = _fixture_calc_inputs()

    r1 = run_t15_verification(pkg, calcs, _round1_defective_bundle())
    assert r1.overall_passed is False
    assert r1.veto_triggered is True
    g2 = next(g for g in r1.gates if g.gate_id == "G2")
    g3 = next(g for g in r1.gates if g.gate_id == "G3")
    assert g2.passed is False
    assert any("VETO-6" in f for f in g2.findings)
    assert any("VETO-7" in f for f in g2.findings)
    assert any("VETO-8" in f for f in g2.findings)
    assert g3.passed is False
    assert r1.mandatory_passed == 7
    assert r1.mandatory_total == 9

    r2 = run_t15_verification(pkg, calcs, _round2_fixed_bundle())
    assert r2.overall_passed is True
    assert r2.veto_triggered is False
    assert all(g.passed for g in r2.gates)
    assert r2.mandatory_passed == 9
    assert r2.mandatory_total == 9


def test_t15_solver_end_to_end_round1_repair_to_round2_pass() -> None:
    solver = T15FrameExtensionSolver()
    calls = {"n": 0}

    def _draft_gen(
        _pkg: dict[str, Any], _calcs: dict[str, Any], _hints: tuple[str, ...]
    ) -> dict[str, Any]:
        calls["n"] += 1
        return _round1_defective_bundle() if calls["n"] == 1 else _round2_fixed_bundle()

    result = solver.run(
        instruction_text="编制 T15 施工方法包，满足 ASCE/SEI 37、OSHA 1926.753、NFPA 241，输出 method_pkg_t15.json。",
        pkg_input=_fixture_pkg_input(),
        calc_inputs=_fixture_calc_inputs(),
        draft_generator=_draft_gen,
    )
    assert result.repair_rounds == 1
    assert result.final_status == "PASS"
    assert result.verification.overall_passed is True
    assert result.verification.mandatory_passed == 9
    assert result.verification.mandatory_total == 9
    assert result.dag_summary["N6_FINALIZE"] == "DONE"
