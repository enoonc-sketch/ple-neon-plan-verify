"""Comprehensive real tests for T09 LV Cable Schedule Engine and Independent Verifier."""
from __future__ import annotations

import copy

import pytest

from ple.engineering.t09_lv_cable_schedule_engine import (
    CircuitSpec,
    DuctBankSpec,
    calc_voltage_drop_dual,
    compute_fla_and_design,
    evaluate_duct_bank_temperatures,
    ocpd_rule_satisfied,
    rank_ducts_by_thermal_advantage,
    size_conduit_fill,
    size_egc_with_250_122b,
    solve_lv_cable_schedule,
    terminal_temp_limit,
)
from ple.quality.t09_lv_cable_verifier import audit_lv_cable_schedule


def _build_t09_reference_case() -> tuple[DuctBankSpec, list[CircuitSpec]]:
    bank = DuctBankSpec(
        rows=3,
        cols=4,
        duct_spacing_mm=190.5,
        top_depth_mm=762.0,
        conduit_type="PVC_Sch40",
        rho_soil_c_cm_w=90.0,
        rho_conc_c_cm_w=60.0,
        ambient_soil_c=20.0,
        load_factor=1.0,
        spare_ducts_required=2,
    )
    circuits = [
        CircuitSpec(
            id="FDR-MAIN",
            from_eq="MSB-A",
            to_eq="SWBD-1",
            v_ll_v=480.0,
            phases=3,
            wires="3P+G",
            neutral_current_carrying=False,
            load_type="continuous",
            load_kva=720.0,
            pf=0.90,
            ocpd_a=1200,
            length_m=65.0,
            conduit_type="PVC_Sch40",
        ),
        CircuitSpec(
            id="FDR-LONG",
            from_eq="MSB-A",
            to_eq="PUMP-MCC",
            v_ll_v=480.0,
            phases=3,
            wires="3P+G",
            neutral_current_carrying=False,
            load_type="continuous",
            load_kva=120.0,
            pf=0.85,
            ocpd_a=200,
            length_m=180.0,
            conduit_type="RMC_Steel",
        ),
        CircuitSpec(
            id="FDR-UPS",
            from_eq="MSB-A",
            to_eq="UPS-1",
            v_ll_v=480.0,
            phases=3,
            wires="3P+N+G",
            neutral_current_carrying=True,
            load_type="continuous",
            load_kva=200.0,
            pf=0.92,
            ocpd_a=350,
            length_m=55.0,
            conduit_type="PVC_Sch40",
        ),
        CircuitSpec(
            id="MTR-CHLR",
            from_eq="SWBD-1",
            to_eq="CHILLER-1",
            v_ll_v=480.0,
            phases=3,
            wires="3P+G",
            neutral_current_carrying=False,
            load_type="motor",
            load_kva=150.0,
            pf=0.86,
            ocpd_a=300,
            length_m=95.0,
            conduit_type="PVC_Sch40",
            lra_multiplier=6.0,
            lra_pf=0.20,
            max_start_vd_pct=15.0,
        ),
        CircuitSpec(
            id="BR-CTRL",
            from_eq="LP-1",
            to_eq="BMS-PANEL",
            v_ll_v=208.0,
            phases=3,
            wires="3P+N+G",
            neutral_current_carrying=False,
            load_type="continuous",
            load_kva=18.0,
            pf=0.90,
            ocpd_a=70,
            length_m=40.0,
            conduit_type="PVC_Sch40",
        ),
    ]
    return bank, circuits


def test_fla_and_125_percent_design_current() -> None:
    _, circuits = _build_t09_reference_case()
    fla_main, des_main = compute_fla_and_design(circuits[0])
    assert fla_main == pytest.approx(866.025, rel=1e-3)
    assert des_main == pytest.approx(1082.53, rel=1e-3)

    noncont = copy.copy(circuits[4])
    noncont.load_type = "noncontinuous"
    fla_nc, des_nc = compute_fla_and_design(noncont)
    assert des_nc == pytest.approx(fla_nc)


def test_terminal_temp_limits_60c_and_75c() -> None:
    assert terminal_temp_limit(70, None) == 60
    assert terminal_temp_limit(100, None) == 60
    assert terminal_temp_limit(100, 75) == 75
    assert terminal_temp_limit(125, None) == 75
    assert terminal_temp_limit(1200, None) == 75


def test_800a_ocpd_boundary_rule() -> None:
    assert ocpd_rule_satisfied(760.0, 800) is True
    assert ocpd_rule_satisfied(1140.0, 1200) is False
    assert ocpd_rule_satisfied(1200.0, 1200) is True


def test_ac_voltage_drop_pvc_vs_steel_and_phase_angle() -> None:
    vd_pvc_v, vd_pvc_pct, exact_pvc = calc_voltage_drop_dual(
        144.34, 180.0, 1, "4/0", "PVC_Sch40", 0.85, 480.0, 3, t_cond_c=75.0
    )
    vd_stl_v, vd_stl_pct, exact_stl = calc_voltage_drop_dual(
        144.34, 180.0, 1, "4/0", "RMC_Steel", 0.85, 480.0, 3, t_cond_c=75.0
    )
    assert vd_stl_v > vd_pvc_v
    assert vd_stl_pct > vd_pvc_pct
    assert abs(vd_stl_pct - exact_stl) < 0.05
    assert abs(vd_pvc_pct - exact_pvc) < 0.05


def test_egc_250_122b_proportional_upsizing() -> None:
    base, upsized = size_egc_with_250_122b(
        ocpd_a=200, min_phase_size="3/0", actual_phase_size="4/0"
    )
    assert base == "6"
    assert upsized == "4"

    base_same, same = size_egc_with_250_122b(
        ocpd_a=1200, min_phase_size="500", actual_phase_size="500"
    )
    assert base_same == "3/0"
    assert same == "3/0"


def test_conduit_fill_under_40_percent() -> None:
    trade, fill = size_conduit_fill("500", None, "3/0", phases=3, conduit_type="PVC_Sch40")
    assert trade == '3"'
    assert fill <= 40.0


def test_neher_mcgrath_hotspot_and_rho120_sensitivity() -> None:
    bank, _ = _build_t09_reference_case()
    ranked = rank_ducts_by_thermal_advantage(bank)
    # Outer corners ranked ahead of interior hot-spot ducts (1, 1) and (1, 2)
    assert ranked[0] in {(0, 0), (0, 3), (2, 0), (2, 3)}
    assert set(ranked[-2:]) == {(1, 1), (1, 2)}

    entry = {"phase_size": "500", "conduit_type": "PVC_Sch40", "n_ccc": 3, "i_per_set_a": 270.0}
    loads = {pos: dict(entry) for pos in [(0, 0), (1, 1), (0, 1), (2, 1)]}
    t90 = evaluate_duct_bank_temperatures(bank, loads, rho_soil_override=90.0)
    t120 = evaluate_duct_bank_temperatures(bank, loads, rho_soil_override=120.0)
    assert t90[(1, 1)]["t_cond_c"] > t90[(0, 0)]["t_cond_c"]
    assert t120[(1, 1)]["t_cond_c"] > t90[(1, 1)]["t_cond_c"]


def test_motor_lra_starting_voltage_drop_check() -> None:
    bank, circuits = _build_t09_reference_case()
    out = solve_lv_cable_schedule(bank, circuits)
    mtr = next(r for r in out["schedule"] if r["circuit_id"] == "MTR-CHLR")
    assert mtr["lra_start_vd_pct"] is not None
    assert mtr["lra_start_vd_pct"] <= 15.0


def test_full_t09_solver_and_verifier_g0_to_g5_pass() -> None:
    bank, circuits = _build_t09_reference_case()
    out = solve_lv_cable_schedule(bank, circuits)
    audit = audit_lv_cable_schedule(bank, circuits, out)

    assert audit["veto_pass"] is True
    assert audit["veto_failure_count"] == 0
    assert out["duct_utilization"]["spare_ducts_available"] >= bank.spare_ducts_required


def test_verifier_veto_catches_egc_and_800a_and_spare_violations() -> None:
    bank, circuits = _build_t09_reference_case()
    out = solve_lv_cable_schedule(bank, circuits)

    # Inject NEC 250.122(B) EGC un-upsized defect on FDR-LONG
    bad_egc = copy.deepcopy(out)
    for r in bad_egc["schedule"]:
        if r["circuit_id"] == "FDR-LONG":
            r["min_ampacity_phase_size"] = "3/0"
            r["phase_size"] = "4/0"
            r["egc_size"] = "6"
            r["spec_string"] = '1 Set(s) of (3-#4/0, 1-#6 EGC) in 1-2" RMC_Steel'
    res_egc = audit_lv_cable_schedule(bank, circuits, bad_egc)
    assert res_egc["veto_pass"] is False
    assert any(f["gate"] == "G4_EGC_250_122B_AND_250_122F" for f in res_egc["veto_failures"])

    # Inject >800 A under-ampacity defect on FDR-MAIN
    bad_800 = copy.deepcopy(out)
    for r in bad_800["schedule"]:
        if r["circuit_id"] == "FDR-MAIN":
            r["duct_derated_ampacity_total_a"] = 1150.0
    res_800 = audit_lv_cable_schedule(bank, circuits, bad_800)
    assert res_800["veto_pass"] is False
    assert any(f["gate"] == "G1_TERMINAL_AND_800A_OCPD" for f in res_800["veto_failures"])

    # Inject duplicate duct occupancy defect (G0 veto)
    bad_duct = copy.deepcopy(out)
    bad_duct["schedule"][1]["assigned_ducts"] = [bad_duct["schedule"][0]["assigned_ducts"][0]]
    res_duct = audit_lv_cable_schedule(bank, circuits, bad_duct)
    assert res_duct["veto_pass"] is False
    assert any(f["gate"] == "G0_DUCT_CAPACITY_AND_SPARES" for f in res_duct["veto_failures"])
