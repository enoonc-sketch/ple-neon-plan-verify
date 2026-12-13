from __future__ import annotations

from typing import Any

import pytest

from ple.engineering.t25_pcw_flushing_calculator import (
    audit_material_compatibility,
    calc_chemical_dosing_and_waste,
    calc_zone_hydraulics,
    lookup_true_id_mm,
)
from ple.engineering.t25_pcw_verifier import verify_t25_package


def _sample_t25_input() -> dict[str, Any]:
    return {
        "water_source": {
            "type": "Municipal_Softened",
            "cl_ppm": 25.0,
            "ph": 7.4,
            "supply_flow_l_s": 12.0,
        },
        "materials_present": [
            "Carbon_Steel_Sch40",
            "SS316L",
            "Copper_Brazed",
            "EPDM_Gaskets",
        ],
        "aluminum_present": False,
        "segments": [
            {
                "id": "M-1",
                "zone": "Main_Ring",
                "nps_in": 8,
                "sched": "40",
                "id_mm": 202.72,
                "length_m": 180.0,
                "v_target_m_s": 1.50,
            },
            {
                "id": "B-1",
                "zone": "Branch_A",
                "nps_in": 4,
                "sched": "40",
                "id_mm": 102.26,
                "length_m": 65.0,
                "v_target_m_s": 1.25,
            },
        ],
        "chemicals": {
            "cleaner": {
                "name": "Neutral/Mild-Alkaline Dispersant",
                "dose_pct_vol": 1.5,
                "sg": 1.08,
                "circ_hours": 24,
            },
            "passivator": {
                "name": "Nitrite-Molybdate-Azole Inhibitor",
                "target_ppm": 800.0,
                "active_frac": 0.30,
                "sg": 1.12,
            },
        },
        "potw_limits": {"ph_min": 6.0, "ph_max": 9.0, "tss_max_mg_l": 250.0},
    }


def _build_valid_bundle(inp: dict[str, Any]) -> dict[str, Any]:
    _, _, v_pipe = calc_zone_hydraulics(
        inp["segments"],
        supply_flow_l_s=inp["water_source"]["supply_flow_l_s"],
        pump_npsh_r_m=4.5,
    )
    chem = calc_chemical_dosing_and_waste(v_pipe, inp["chemicals"])
    return {
        "calc_summary": {
            "v_sys_total_m3": chem.v_sys_total_m3,
            "cleaner_mass_kg": chem.cleaner_mass_kg,
            "passivator_product_kg": chem.passivator_product_kg,
            "waste_multiplier": chem.waste_multiplier,
            "v_waste_total_m3": chem.v_waste_total_m3,
        },
        "pump_selection": {"npsh_r_m": 4.5, "flow_l_s": 50.0},
        "break_tank_plan": {"enabled": True, "recirc_pump_l_s": 50.0},
        "chemical_audit": {
            "cleaner_ph": 7.8,
            "contains_hcl": False,
            "contains_ammonia": False,
        },
        "isolation_list": [
            {
                "tag": "CH-01",
                "category": "chiller",
                "line_nps_in": 8,
                "bypass_nps_in": 8,
                "physically_bypassed": True,
            },
            {
                "tag": "PHE-01",
                "category": "phe",
                "line_nps_in": 8,
                "bypass_nps_in": 8,
                "physically_bypassed": True,
            },
            {
                "tag": "CDU-01",
                "category": "cdu",
                "line_nps_in": 4,
                "bypass_nps_in": 4,
                "physically_bypassed": True,
            },
            {
                "tag": "CRAH-01",
                "category": "crah",
                "line_nps_in": 4,
                "bypass_nps_in": 4,
                "physically_bypassed": True,
            },
            {
                "tag": "FM-01",
                "category": "flowmeter",
                "line_nps_in": 8,
                "bypass_nps_in": 8,
                "physically_bypassed": True,
            },
        ],
        "sop": {
            "drain_empty_overnight": False,
            "dynamic_displacement_rinse": True,
            "rinse_to_passivation_max_hours": 2.0,
            "stages": [{"stage": i, "hold_point_id": f"HP-{i + 1}"} for i in range(6)],
        },
        "potw_plan": {
            "discharge_ph_target": 7.2,
            "max_temp_c": 35.0,
            "oil_grease_max_mg_l": 100.0,
        },
        "acceptance_criteria": {"microbiology": ["TVC", "SRB", "Pseudomonas"]},
        "quality_checks": {
            "present_sections": [
                "Section 1",
                "Section 2",
                "Section 3",
                "Section 4",
                "Section 5",
            ],
            "critic_findings": [],
        },
    }


def test_calculator_lookup_true_id_asme_table() -> None:
    assert lookup_true_id_mm(8, "40", 202.72) == pytest.approx(202.72)
    assert lookup_true_id_mm(8, "80") == pytest.approx(193.68)
    assert lookup_true_id_mm(4, "40", 102.26) == pytest.approx(102.26)
    with pytest.raises(ValueError):
        lookup_true_id_mm(8, "40", 200.0)


def test_calculator_hydraulics_exact_t25_numbers() -> None:
    inp = _sample_t25_input()
    segs, zones, total_v = calc_zone_hydraulics(
        inp["segments"],
        supply_flow_l_s=12.0,
        pump_npsh_r_m=4.5,
    )
    m1, b1 = segs[0], segs[1]
    assert m1.volume_m3 == pytest.approx(5.8097, abs=1e-4)
    assert m1.q_flush_l_s == pytest.approx(48.41, abs=1e-2)
    assert m1.reynolds == pytest.approx(3.03e5, rel=0.01)

    assert b1.volume_m3 == pytest.approx(0.5338, abs=1e-4)
    assert b1.q_flush_l_s == pytest.approx(10.27, abs=1e-2)
    assert b1.reynolds == pytest.approx(1.27e5, rel=0.01)

    assert total_v == pytest.approx(6.3436, abs=1e-4)
    direct_v = (12.0 / 1000.0) / m1.area_m2
    assert direct_v == pytest.approx(0.37, abs=0.01)
    assert direct_v < 0.60

    z_main = next(z for z in zones if z.zone == "Main_Ring")
    assert z_main.requires_break_tank is True
    assert z_main.npsh_a_m is not None
    assert z_main.npsh_a_m == pytest.approx(10.90, abs=0.05)
    assert z_main.npsh_ok is True


def test_calculator_dosing_and_waste_exact_t25_numbers() -> None:
    inp = _sample_t25_input()
    _, _, total_v = calc_zone_hydraulics(inp["segments"])
    res = calc_chemical_dosing_and_waste(total_v, inp["chemicals"])
    assert res.v_sys_total_m3 == pytest.approx(6.3436, abs=1e-4)
    assert res.cleaner_mass_kg == pytest.approx(102.77, abs=0.01)
    assert res.passivator_product_kg == pytest.approx(16.92, abs=0.01)
    assert res.v_waste_total_m3 == pytest.approx(25.37, abs=0.01)


def test_calculator_material_compatibility_redlines() -> None:
    ok_findings = audit_material_compatibility(
        ["Carbon_Steel_Sch40", "SS316L", "Copper_Brazed", "EPDM_Gaskets"],
        aluminum_present=False,
        cleaner_name="Neutral/Mild-Alkaline Dispersant",
        cleaner_ph=7.8,
        water_cl_ppm=25.0,
        passivator_name="Nitrite-Molybdate-Azole Inhibitor",
    )
    assert [f for f in ok_findings if f.severity == "VETO"] == []

    veto_findings = audit_material_compatibility(
        ["Aluminum_HX", "SS316L", "Copper_Brazed", "EPDM_Gaskets"],
        aluminum_present=True,
        cleaner_name="Hydrocarbon HCl Ammonia Cleaner",
        cleaner_ph=10.5,
        water_cl_ppm=120.0,
        passivator_name="Nitrite Inhibitor",
        contains_hcl=True,
        contains_ammonia=True,
        potw_nitrite_banned=True,
    )
    codes = {f.code for f in veto_findings if f.severity == "VETO"}
    expected_vetos = {
        "CHEM_AL_HIGH_PH",
        "CHEM_SS_HCL",
        "CHEM_SS_HIGH_CL",
        "CHEM_CU_AMMONIA_OXIDIZER",
        "CHEM_EPDM_SOLVENT",
        "POTW_NITRITE_BANNED",
    }
    assert expected_vetos <= codes


def test_verifier_draft_v1_fails_g2_g4_and_final_v2_passes_g1_to_g7() -> None:
    inp = _sample_t25_input()
    draft_v1 = _build_valid_bundle(inp)
    draft_v1["break_tank_plan"]["enabled"] = False
    draft_v1["isolation_list"] = [
        item for item in draft_v1["isolation_list"] if item["category"] != "flowmeter"
    ]

    rep_v1 = verify_t25_package(inp, draft_v1)
    gm_v1 = rep_v1.gate_map()
    assert not rep_v1.passed
    assert gm_v1["G1_DUAL_CALC"].passed
    assert not gm_v1["G2_HYDRAULICS"].passed
    assert gm_v1["G3_CHEM_COMPAT"].passed
    assert not gm_v1["G4_ISOLATION"].passed
    assert gm_v1["G5_SOP_FLASH_RUST"].passed
    assert gm_v1["G6_POTW_MICRO"].passed
    assert gm_v1["G7_REQ_MAPPER_CRITIC"].passed

    final_v2 = _build_valid_bundle(inp)
    rep_v2 = verify_t25_package(inp, final_v2)
    assert rep_v2.passed
    assert rep_v2.veto_failures == []
    assert len(rep_v2.gates) == 7


def test_verifier_individual_veto_gates_g1_g3_g5_g6_g7() -> None:
    inp = _sample_t25_input()
    bad = _build_valid_bundle(inp)
    bad["calc_summary"]["v_sys_total_m3"] = 6.10
    bad["chemical_audit"]["contains_hcl"] = True
    bad["sop"]["rinse_to_passivation_max_hours"] = 8.0
    bad["potw_plan"]["discharge_ph_target"] = 10.5
    bad["quality_checks"]["critic_findings"] = ["W_FLASH_RUST_GAP"]

    rep = verify_t25_package(inp, bad)
    gm = rep.gate_map()
    assert not gm["G1_DUAL_CALC"].passed
    assert not gm["G3_CHEM_COMPAT"].passed
    assert not gm["G5_SOP_FLASH_RUST"].passed
    assert not gm["G6_POTW_MICRO"].passed
    assert not gm["G7_REQ_MAPPER_CRITIC"].passed
