"""T03 mv-conveyance-study real solver & verifier tests — zero mocks."""

from __future__ import annotations

import json
import math
from copy import deepcopy
from pathlib import Path
from typing import Any

from ple.engineering.t03_power_delivery_study import (
    _transformer_z_pu_sys,
    optimize_mitigation,
    run_contingency_suite,
    short_circuit_zbus,
    solve_nr_power_flow,
    solve_zbus_gauss_crosscheck,
)
from ple.quality.t03_verifier import build_t03_requirement_mapper, verify_t03_study


def _sample_t03_network() -> dict[str, Any]:
    """Representative 13.8 kV dual-transformer industrial MV network matching dry-run topology."""
    return {
        "base": {"s_base_mva": 100.0, "v_base_kv": 13.8},
        "utility_source": {"bus": "UTIL", "v_set_pu": 1.00, "mva_sc_3ph": 500.0, "xr_3ph": 15.0},
        "transformers": [
            {
                "id": "T1",
                "from_bus": "UTIL",
                "to_bus": "BUS_A",
                "s_onan_mva": 15.0,
                "s_onaf_mva": 20.0,
                "z_pct_on_onan": 7.5,
                "xr": 18.0,
                "tap_pu": 1.00,
                "ltc_range": [0.90, 1.10],
                "status": "closed",
            },
            {
                "id": "T2",
                "from_bus": "UTIL",
                "to_bus": "BUS_B",
                "s_onan_mva": 15.0,
                "s_onaf_mva": 20.0,
                "z_pct_on_onan": 7.5,
                "xr": 18.0,
                "tap_pu": 1.00,
                "ltc_range": [0.90, 1.10],
                "status": "closed",
            },
        ],
        "branches": [
            {
                "id": "F1",
                "from_bus": "BUS_A",
                "to_bus": "SUB_1",
                "length_km": 0.85,
                "sets": 1,
                "r1_ohm_km": 0.148,
                "x1_ohm_km": 0.125,
                "ampacity_norm_a": 380.0,
                "ampacity_emerg_a": 430.0,
                "status": "closed",
            },
            {
                "id": "F2",
                "from_bus": "BUS_A",
                "to_bus": "SUB_2",
                "length_km": 1.40,
                "sets": 1,
                "r1_ohm_km": 0.148,
                "x1_ohm_km": 0.125,
                "ampacity_norm_a": 380.0,
                "ampacity_emerg_a": 430.0,
                "status": "closed",
            },
            {
                "id": "F3",
                "from_bus": "BUS_B",
                "to_bus": "SUB_3",
                "length_km": 1.10,
                "sets": 1,
                "r1_ohm_km": 0.148,
                "x1_ohm_km": 0.125,
                "ampacity_norm_a": 380.0,
                "ampacity_emerg_a": 430.0,
                "status": "closed",
            },
            {
                "id": "TIE_AB",
                "from_bus": "BUS_A",
                "to_bus": "BUS_B",
                "length_km": 0.0,
                "sets": 1,
                "ampacity_norm_a": 1200.0,
                "ampacity_emerg_a": 1200.0,
                "status": "open",
            },
            {
                "id": "TIE_12",
                "from_bus": "SUB_1",
                "to_bus": "SUB_2",
                "length_km": 0.0,
                "sets": 1,
                "ampacity_norm_a": 600.0,
                "ampacity_emerg_a": 600.0,
                "status": "open",
            },
        ],
        "loads": [
            {
                "bus": "SUB_1", "p_exist_kw": 4200.0, "pf_exist": 0.87,
                "p_new_kw": 2800.0, "pf_new": 0.88, "diversity": 1.0,
            },
            {
                "bus": "SUB_2", "p_exist_kw": 3600.0, "pf_exist": 0.85,
                "p_new_kw": 2400.0, "pf_new": 0.86, "diversity": 1.0,
            },
            {
                "bus": "SUB_3", "p_exist_kw": 5000.0, "pf_exist": 0.88,
                "p_new_kw": 2500.0, "pf_new": 0.88, "diversity": 1.0,
            },
        ],
        "contingencies": [
            {"id": "N-1_T1", "open": ["T1"], "close": ["TIE_AB"], "desc": "Loss of T1, close Tie AB"},
            {"id": "N-1_F1", "open": ["F1"], "close": ["TIE_12"], "desc": "Loss of F1, close Ring Tie 12"},
        ],
        "breaker_ratings_ka": {"BUS_A": 25.0, "BUS_B": 25.0, "SUB_1": 25.0, "SUB_2": 25.0, "SUB_3": 25.0},
    }


def test_t03_onan_base_conversion_and_onaf_guard() -> None:
    net = _sample_t03_network()
    xf = net["transformers"][0]
    r_pu, x_pu = _transformer_z_pu_sys(xf, s_base_mva=100.0, v_base_kv=13.8)
    z_mag = math.hypot(r_pu, x_pu)
    assert abs(z_mag - 0.5000) < 1e-6

    wrong_z = (xf["z_pct_on_onan"] / 100.0) * (100.0 / xf["s_onaf_mva"])
    assert abs(wrong_z - 0.3750) < 1e-6

    bad_net = deepcopy(net)
    bad_net["transformers"][0]["s_onan_mva"] = 25.0
    bad_net["transformers"][0]["s_onaf_mva"] = 20.0
    suite = run_contingency_suite(net)
    sc = short_circuit_zbus(net)
    summary = verify_t03_study(bad_net, suite, net, suite, sc)
    v1 = next(g for g in summary.gates if g.gate_id == "V1")
    assert v1.passed is False
    assert any("rating swap" in msg for msg in v1.failures)


def test_t03_case0_case1_case2_violations() -> None:
    net = _sample_t03_network()
    suite = run_contingency_suite(net)

    c0 = suite["Case_0_Existing"]
    assert c0.converged is True
    assert all(x["loading_onan_pct"] < 100.0 for x in c0.transformer_results)
    assert all(b["loading_pct"] < 100.0 for b in c0.branch_results if b["status"] == "closed")
    assert c0.v_mag_pu["BUS_A"] >= 0.95 and c0.v_mag_pu["BUS_B"] >= 0.95

    c1 = suite["Case_1_Future_N0"]
    t1_c1 = next(x for x in c1.transformer_results if x["id"] == "T1")
    assert t1_c1["loading_onan_pct"] > 100.0
    assert c1.v_mag_pu["SUB_2"] < 0.95

    c2a = suite["Case_2a_N-1_T1"]
    t2_c2a = next(x for x in c2a.transformer_results if x["id"] == "T2")
    assert t2_c2a["loading_onaf_pct"] > 100.0
    assert c2a.v_mag_pu["SUB_2"] < 0.917

    c2b = suite["Case_2b_N-1_F1"]
    f2_c2b = next(b for b in c2b.branch_results if b["id"] == "F2")
    assert f2_c2b["loading_pct"] > 100.0
    assert c2b.v_mag_pu["SUB_1"] < 0.917


def test_t03_short_circuit_c37_010_and_xr_check() -> None:
    net = _sample_t03_network()
    sc_list = short_circuit_zbus(net, c_factor=1.0, freq_hz=60.0, contact_parting_s=0.05)
    bus_a = next(s for s in sc_list if s.bus == "BUS_A")

    assert 5.90 <= bus_a.ik_3ph_ka <= 6.05
    assert bus_a.xr_c37_010 > 17.0
    assert bus_a.asymmetric_check_required is True
    assert bus_a.asym_multiplying_factor > 1.0
    assert bus_a.ik_asym_ka <= 25.0
    assert bus_a.status == "PASS"


def test_t03_dual_solver_crosscheck_and_power_conservation() -> None:
    net = _sample_t03_network()
    res_nr = solve_nr_power_flow(net, case_id="Case_1_Future_N0", mode="future")
    res_zb = solve_zbus_gauss_crosscheck(net, case_id="Case_1_Future_N0", mode="future")

    assert res_nr.converged and res_nr.max_mismatch_pu < 1e-8
    assert res_zb.converged and res_zb.max_mismatch_pu < 1e-8
    assert res_nr.p_balance_residual_pu < 1e-6

    for bus, va in res_nr.v_mag_pu.items():
        vb = res_zb.v_mag_pu[bus]
        assert (100.0 * abs(va - vb) / va) < 0.01

    zb_map = {br["id"]: br["i_a"] for br in res_zb.branch_results}
    for br in res_nr.branch_results:
        if br["i_a"] > 1.0:
            assert (100.0 * abs(br["i_a"] - zb_map[br["id"]]) / br["i_a"]) < 0.05


def test_t03_light_load_overvoltage_guard_and_switched_cap_fix() -> None:
    net = _sample_t03_network()
    opt = optimize_mitigation(net)
    mitigated_net = opt["mitigated_net"]
    post_cases = opt["post_cases"]

    c3_switched = post_cases["Case_3_LightLoad"]
    max_v_switched = max(v for b, v in c3_switched.v_mag_pu.items() if b not in ("GRID_INF", "UTIL"))
    assert max_v_switched <= 1.05

    fixed_net = deepcopy(mitigated_net)
    for cap in fixed_net.get("capacitors", []):
        cap["switched"] = False
    c3_fixed = solve_nr_power_flow(fixed_net, "Case_3_LightLoad", mode="light", light_load_scale=0.30)
    max_v_fixed = max(v for b, v in c3_fixed.v_mag_pu.items() if b not in ("GRID_INF", "UTIL"))
    assert max_v_fixed > 1.05


def test_t03_verifier_anti_constant_and_13_mandatory_mappings(tmp_path: Path) -> None:
    net = _sample_t03_network()
    base_suite = run_contingency_suite(net)
    opt = optimize_mitigation(net)
    sc = short_circuit_zbus(opt["mitigated_net"])

    fake_constant = {k: base_suite["Case_1_Future_N0"] for k in base_suite}
    v4_summary = verify_t03_study(net, fake_constant, opt["mitigated_net"], opt["post_cases"], sc)
    v4 = next(g for g in v4_summary.gates if g.gate_id == "V4")
    assert v4.passed is False
    assert any("W_SCENARIO_CONSTANT" in msg for msg in v4.failures)

    (tmp_path / "report").mkdir()
    (tmp_path / "output").mkdir()
    (tmp_path / "report" / "mv_conveyance_report.md").write_text(
        "\n".join(
            [
                "# Section 1 — Executive Summary & Key Findings",
                "# Section 2 — System Modeling & Input Assumptions",
                "# Section 3 — Baseline (N-0) & Contingency (N-1) Power Flow Results",
                "# Section 4 — Short-Circuit & Equipment Duty Evaluation",
                "# Section 5 — Bottleneck Mitigation Analysis & Verification",
                "# Appendix — Dual-Verification Log & Convergence Diagnostics",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "output" / "t03_results.json").write_text(
        json.dumps(
            {
                "cases": {
                    "Case_0_Existing": {"converged": True},
                    "Case_1_Future_N0": {"converged": True},
                    "Case_3_LightLoad": {"converged": True},
                },
                "short_circuit": [{"bus": "BUS_A", "ik_3ph_ka": 5.98}],
                "mitigation": {"post_cases": {"Case_1_Future_N0": {"converged": True}}},
                "dual_verification": {"max_v_diff_pct": 0.0002},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "output" / "t03_power_delivery_study.py").write_text("# reproducible solver script\n", encoding="utf-8")

    mapper = build_t03_requirement_mapper()
    summary = verify_t03_study(
        net,
        base_suite,
        opt["mitigated_net"],
        opt["post_cases"],
        sc,
        workspace_root=tmp_path,
        requirement_mapper=mapper,
    )
    v6 = next(g for g in summary.gates if g.gate_id == "V6")
    assert v6.passed is True
    assert v6.metrics == {"mandatory_passed": 13, "mandatory_total": 13}
