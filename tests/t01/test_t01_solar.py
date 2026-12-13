"""Real end-to-end tests for T01 Solar Supplemental Review solver and verifier (zero mocks)."""
from __future__ import annotations

from typing import Any

import pytest

from ple.solvers.t01_solar_supplemental_review import (
    build_t01_dag,
    load_and_validate_inputs,
    render_memo_markdown,
    run_t01_review,
    v120_to_pu,
)
from ple.verifiers.t01_verifier import verify_t01_deliverables


def _t01_synthetic_feeder() -> dict[str, Any]:
    """Synthetic 13.8 kV feeder exercising all 6 T01 engineering traps."""
    return {
        "project": {
            "id": "PV-2026-041",
            "p_dc_kw": 2860.0,
            "p_ac_kw": 2200.0,
            "s_ac_kva": 2445.0,
            "inverter_count": 22,
            "inverter_max_fault_pu": 1.2,
            "ul1741_cert": "SB",
            "pf_capability_min": 0.90,
            "step_up_xfmr": {
                "mva": 2.5,
                "hv_kv": 13.8,
                "lv_kv": 0.48,
                "vector_group": "Delta-Yg",
                "z_pct": 5.75,
                "xr_ratio": 8.0,
            },
        },
        "feeder": {
            "substation": "SUB-NORTH",
            "feeder_id": "FDR-14",
            "v_nom_kv": 13.8,
            "v_source_pu": 1.025,
            "dml_feeder_kw": 4200.0,
            "dml_section_kw": 2500.0,
            "peak_load_kw": 12000.0,
            "utility_fault_3ph_a": 2800.0,
            "der_queue": [
                {"id": "DER-01", "p_ac_kw": 800.0, "status": "existing"},
                {"id": "DER-02", "p_ac_kw": 600.0, "status": "queued_ahead"},
                {"id": "DER-03", "p_ac_kw": 1500.0, "status": "withdrawn"},
            ],
            "regulators": [
                {
                    "id": "VR-1",
                    "distance_km": 2.0,
                    "mode": "unidirectional",
                    "setpoint_v_120": 123.0,
                }
            ],
            "segments": [
                {
                    "id": "S1",
                    "from": "SUB",
                    "to": "N1",
                    "length_km": 2.0,
                    "r1_ohm_per_km": 0.25,
                    "x1_ohm_per_km": 0.35,
                    "ampacity_a": 400.0,
                },
                {
                    "id": "S2",
                    "from": "N1",
                    "to": "PCC",
                    "length_km": 5.0,
                    "r1_ohm_per_km": 0.50,
                    "x1_ohm_per_km": 0.40,
                    "ampacity_a": 96.5,
                },
            ],
            "bus_dml_net_kw": {"N1": -1300.0, "PCC": 200.0},
            "bus_dml_net_kvar": {"N1": 0.0, "PCC": 0.0},
            "bus_peak_net_kw": {"N1": -8000.0, "PCC": -2600.0},
            "bus_peak_net_kvar": {"N1": -1500.0, "PCC": -500.0},
        },
        "criteria": {
            "dml_penetration_limit_pct": 100.0,
            "steady_v_max_pu": 1.05,
            "single_project_dv_limit_pct": 3.0,
            "rvc_limit_pct": 3.0,
            "fault_increase_limit_pct": 10.0,
            "thermal_limit_pct": 100.0,
        },
    }


def test_t01_ac_only_queue_exclusion_and_120v_conversion() -> None:
    raw = _t01_synthetic_feeder()
    validated = load_and_validate_inputs(raw)
    assert validated["feeder"]["existing_der_kw"] == 800.0
    assert validated["feeder"]["queued_ahead_der_kw"] == 600.0  # Withdrawn 1500 kWac excluded
    assert v120_to_pu(123.0) == pytest.approx(1.025)
    assert validated["feeder"]["regulators"][0]["setpoint_pu"] == pytest.approx(1.025)

    # Reject impossible p_ac > p_dc
    bad = _t01_synthetic_feeder()
    bad["project"]["p_ac_kw"] = 3000.0
    with pytest.raises(ValueError, match="p_ac_kw"):
        load_and_validate_inputs(bad)


def test_t01_screen_m_penetration_reverse_flow_and_unidirectional_vr() -> None:
    res = run_t01_review(_t01_synthetic_feeder())
    sm = res["screen_m"]
    assert sm["total_der_ac_kw"] == pytest.approx(3600.0)
    assert sm["penetration_section_pct"] == pytest.approx(144.0)
    assert sm["reverse_power_section_kw"] == pytest.approx(1100.0)
    assert sm["penetration_feeder_pct"] == pytest.approx(85.714, rel=1e-3)
    assert sm["substation_reverse_flow"] is False
    assert len(sm["unidirectional_vr_alerts"]) == 1
    assert sm["unidirectional_vr_alerts"][0]["risk"] == "TAP_RUNAWAY_HIGH_VOLTAGE"


def test_t01_dual_method_power_flow_rvc_and_post_volt_var_thermal_overload() -> None:
    res = run_t01_review(_t01_synthetic_feeder())
    vpq = res["voltage_pq"]
    # Dual-method agreement (<0.1%) and power conservation (<1e-5)
    assert vpq["dual_verify_rel_err"] < 1e-3
    assert vpq["p_balance_err"] < 1e-5
    # Base unity-PF exceeds ANSI 1.05 p.u. and RVC > 3.0%
    assert vpq["v_pcc_on_a_pu"] > 1.05
    assert vpq["rvc_base_pct"] > 3.0
    assert res["safety_base"]["thermal_pass"] is True
    # Volt-VAR resolves voltage/RVC but triggers thermal overload on lateral S2 (>100%)
    vv = vpq["mitigation"]["volt_var"]
    assert vv["vmax_pu"] <= 1.05
    assert vv["rvc_pct"] <= 3.0
    assert vv["voltage_pass"] is True
    assert vv["q_inv_kvar"] < 0.0
    assert vv["post_mitigation_thermal_pass"] is False
    assert vv["post_mitigation_max_loading_pct"] > 100.0


def test_t01_tov_grounding_short_circuit_and_fail_to_sis_verdict() -> None:
    res = run_t01_review(_t01_synthetic_feeder())
    sb = res["safety_base"]
    assert sb["hv_ungrounded"] is True
    assert sb["effectively_grounded"] is False
    assert sb["estimated_tov_pu"] == pytest.approx(1.732)
    assert sb["fault_pass"] is True
    assert res["verdict"] == "Fail-to-SIS"
    assert len(res["hard_sis_triggers"]) >= 1


def test_t01_verifier_all_veto_gates_and_req_01_09_pass() -> None:
    raw = _t01_synthetic_feeder()
    res = run_t01_review(raw)
    memo = render_memo_markdown(res, raw)
    report = verify_t01_deliverables(raw, res, memo)

    assert len(report.gates) == 8
    assert [g.gate_id for g in report.gates] == [f"VETO-0{i}" for i in range(1, 9)]
    assert report.veto_failures == []
    assert report.requirement_coverage == 1.0
    assert report.missing_mandatory_reqs == []
    assert report.can_finalize is True


def test_t01_dag_structure_is_acyclic() -> None:
    dag = build_t01_dag()
    order = dag.validate_acyclic()
    assert order[0] == "N1_PARSE_INPUTS"
    assert order[-1] == "N8_DRAFT_MEMO"
    assert len(order) == 8
