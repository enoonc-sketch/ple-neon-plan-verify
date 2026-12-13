from __future__ import annotations

from typing import Any

import pytest

from ple.engineering.seismic_t28 import (
    calc_diaphragm_fpx,
    calc_seismic_params_and_cs,
    compare_wind_vs_seismic_envelope,
    solve_t28_seismic,
)
from ple.quality.requirement_mapper import RequirementMapper
from ple.quality.seismic_t28_verifier import (
    T28_CRITIC_DEFECT_SAMPLES,
    build_t28_requirement_mapper,
    verify_t28_gates,
)


def _baseline_t28_input() -> dict[str, Any]:
    return {
        "code": {
            "asce7_edition": "7-16",
            "risk_cat": "II",
            "ie": 1.0,
            "site_class": "D",
            "ss": 1.25,
            "s1": 0.45,
            "tl_s": 8.0,
        },
        "system": {
            "name": "Special Reinforced Masonry Shear Walls",
            "R": 5.0,
            "omega_0": 2.5,
            "cd": 3.5,
            "rho": 1.0,
            "ct_si": 0.0488,
            "x_exp": 0.75,
        },
        "geometry": {
            "len_x_m": 40.0,
            "wid_y_m": 24.0,
            "h_n_m": 7.5,
            "parapet_h_m": 1.0,
            "diaphragm_type": "Flexible",
        },
        "masses": {
            "roof_dl_kpa": 1.20,
            "snow_pf_kpa": 1.60,
            "storage_ll_kpa": 0.0,
            "ext_wall_wt_kpa": 2.80,
            "point_equip": [{"id": "RTU-1", "wt_kn": 65.0, "x_m": 15.0, "y_m": 12.0}],
        },
        "shear_walls": [
            {
                "id": "SW-W", "dir": "Y", "x_m": 0.0, "y_m": 12.0,
                "len_m": 20.0, "trib_facade_len_m": 24.0, "rel_k": 1.0,
            },
            {
                "id": "SW-E", "dir": "Y", "x_m": 40.0, "y_m": 12.0,
                "len_m": 20.0, "trib_facade_len_m": 24.0, "rel_k": 1.0,
            },
            {
                "id": "SW-S", "dir": "X", "x_m": 20.0, "y_m": 0.0,
                "len_m": 32.0, "trib_facade_len_m": 40.0, "rel_k": 1.0,
            },
            {
                "id": "SW-N", "dir": "X", "x_m": 20.0, "y_m": 24.0,
                "len_m": 32.0, "trib_facade_len_m": 40.0, "rel_k": 1.0,
            },
        ],
    }


def _baseline_bundle() -> dict[str, Any]:
    res = solve_t28_seismic(_baseline_t28_input())
    res["report_md"] = (
        "Section 1 — Executive Summary\n"
        "Section 2 — Seismic Hazard & Cs\n"
        "Section 3 — Effective Seismic Weight\n"
        "Section 4 — Diaphragm Fpx & Collectors\n"
        "Section 5 — Shear Wall Distribution & Envelope (LRFD 1.0W vs 1.0E, ASD 0.6W vs 0.7E)\n"
    )
    return res


def test_t28_baseline_exact_engineering_values() -> None:
    b = _baseline_bundle()
    assert b["site_and_sdc"]["sds"] == pytest.approx(0.8333333333, rel=1e-6)
    assert b["site_and_sdc"]["sd1"] == pytest.approx(0.5550, rel=1e-6)
    assert b["site_and_sdc"]["sdc"] == "D"
    assert b["site_and_sdc"]["sec_11_4_8_triggered"] is True
    assert b["cs_derivation"]["cs_governing"] == pytest.approx(0.1666666667, rel=1e-6)
    assert "12.8-2" in b["cs_derivation"]["governing_eq"]
    assert b["weights"]["W_total_kn"] == pytest.approx(3226.60, abs=1e-6)
    assert b["base_shear_kn"] == pytest.approx(537.7666667, rel=1e-6)
    assert b["diaphragm"]["Y"]["fpx_design_kn"] == pytest.approx(431.3666667, rel=1e-6)
    assert b["diaphragm"]["X"]["fpx_design_kn"] == pytest.approx(360.4333333, rel=1e-6)
    assert b["diaphragm"]["Y"]["unit_shear_max_kn_m"] == pytest.approx(9.04322917, rel=1e-5)
    assert b["diaphragm"]["X"]["unit_shear_max_kn_m"] == pytest.approx(4.50541667, rel=1e-5)
    assert b["equilibrium"]["rel_err_x"] == pytest.approx(0.0, abs=1e-12)
    assert b["equilibrium"]["rel_err_y"] == pytest.approx(0.0, abs=1e-12)


def test_t28_v1_to_v6_gates_and_requirement_mapper_all_pass() -> None:
    b = _baseline_bundle()
    ok, gates = verify_t28_gates(b)
    assert ok is True
    assert len(gates) == 6
    assert all(g.passed for g in gates)

    mapper = build_t28_requirement_mapper()
    results = mapper.verify_all(b)
    assert len(results) == 10
    assert RequirementMapper.mandatory_failures(results) == []


def test_t28_supplemental_defect_samples_six_of_six_caught() -> None:
    clean = _baseline_bundle()
    clean_ok, _ = verify_t28_gates(clean)
    assert clean_ok is True

    tp = 0
    for _sample_id, injector, expected_gate in T28_CRITIC_DEFECT_SAMPLES:
        mutated = injector(clean)
        ok, gates = verify_t28_gates(mutated)
        failed_ids = {g.gate_id for g in gates if not g.passed}
        if (not ok) and (expected_gate in failed_ids):
            tp += 1
    assert tp == 6


def test_fpx_lower_bound_clips_upward_for_high_ductility_r65() -> None:
    sds = 0.8333333333
    cs_r65 = sds / 6.5
    res = calc_diaphragm_fpx(cs_r65, w_px=2588.20, sds=sds, ie=1.0)
    assert res["governed_by"] == "lower_bound_0.2*SDS*Ie*w_px"
    assert res["fpx_design_kn"] == pytest.approx(0.2 * sds * 2588.20, rel=1e-6)
    assert res["fpx_design_kn"] > res["fpx_raw_kn"]


def test_rigid_diaphragm_torsion_ax_and_no_negative_torsion_reduction() -> None:
    data = _baseline_t28_input()
    data["geometry"]["diaphragm_type"] = "Rigid"
    data["shear_walls"][0]["rel_k"] = 3.5
    data["shear_walls"][1]["rel_k"] = 0.5
    res = solve_t28_seismic(data)
    assert res["torsion"]["checked"] is True
    assert 1.0 <= res["torsion"]["ax_y"] <= 3.0
    assert res["torsion"]["details"]["Y"]["torsional_irregular"] is True
    assert res["torsion"]["ax_y"] > 1.0
    assert res["equilibrium"]["rel_err_y"] < 1e-6


def test_light_frame_collector_exemption_and_s1_ge_06_bound() -> None:
    data = _baseline_t28_input()
    data["system"]["name"] = "Light-Frame Wood Structural Panel Shear Walls"
    data["system"]["R"] = 6.5
    data["code"]["s1"] = 0.65
    res = solve_t28_seismic(data)
    assert res["collectors"]["light_frame_exempt"] is True
    assert res["collectors"]["omega_0_applied"] is False
    assert res["cs_derivation"]["cs_min_2"] > 0.0


def test_sec_11_4_8_site_class_e_triggers_15x_multiplier() -> None:
    code_cfg = {
        "asce7_edition": "7-16", "risk_cat": "II", "ie": 1.0,
        "site_class": "E", "ss": 1.0, "s1": 0.40, "tl_s": 8.0,
    }
    sys_cfg = {"name": "Masonry", "R": 5.0, "omega_0": 2.5, "cd": 3.5, "rho": 1.0, "ct_si": 0.0488, "x_exp": 0.75}
    site, _ = calc_seismic_params_and_cs(code_cfg, sys_cfg, h_n_m=7.5)
    assert site["sec_11_4_8_triggered"] is True
    assert site["sec_11_4_8_cs_multiplier"] == pytest.approx(1.5)


def test_wind_vs_seismic_envelope_uses_06w_vs_07e() -> None:
    env = compare_wind_vs_seismic_envelope(seismic_wall_qe_kn=270.24, wind_wall_w_kn=290.0, rho=1.0)
    assert env["lrfd_governing"] == "Wind (1.0W)"
    assert env["asd_wind_kn"] == pytest.approx(174.0)
    assert env["asd_seismic_kn"] == pytest.approx(189.168)
    assert env["asd_governing"] == "Seismic (0.7E)"
