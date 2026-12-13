"""T1 Domain Tests for T02 solar-witness-test-package solver & 9-gate verifier (zero mocks)."""

from __future__ import annotations

import copy
from typing import Any

from ple.engineering.t02_witness_schedule_verifier import register_t02_requirements, verify_t02_package
from ple.engineering.t02_witness_solver import build_witness_package
from ple.quality.requirement_mapper import RequirementMapper

HOLIDAYS_2026 = ["2026-07-03"]
WITNESS_DATE = "2026-07-08"


def _sample_inputs() -> dict[str, Any]:
    return {
        "site": {
            "name": "Municipal Water Treatment Plant Carport PV",
            "address": "100 Civic Water Way",
            "work_window": ["07:30", "16:30"],
            "outage_window": ["08:00", "10:00"],
            "min_irradiance_wm2": 250,
        },
        "system": {
            "kw_dc": 750.0,
            "kw_ac": 600.0,
            "pcc_voltage_v": 480,
            "inverters": [
                {"id": "INV-1", "model": "PV-200K", "kw_ac": 200.0},
                {"id": "INV-2", "model": "PV-200K", "kw_ac": 200.0},
                {"id": "INV-3", "model": "PV-200K", "kw_ac": 200.0},
            ],
            "has_relay": True,
            "has_dtt": False,
            "has_scada": True,
        },
        "protection_settings": [
            {
                "ansi_code": "59-1", "function": "OV1", "pickup_pu": 1.10,
                "clearing_time_s": 2.0, "tol_v_pct": 2.0, "tol_t_s": 0.1,
            },
            {
                "ansi_code": "27-1", "function": "UV1", "pickup_pu": 0.88,
                "clearing_time_s": 2.0, "tol_v_pct": 2.0, "tol_t_s": 0.1,
            },
            {
                "ansi_code": "81O", "function": "OF1", "pickup_pu": 61.2,
                "clearing_time_s": 0.16, "tol_v_pct": 0.1, "tol_t_s": 0.05,
            },
            {
                "ansi_code": "81U", "function": "UF1", "pickup_pu": 58.5,
                "clearing_time_s": 0.16, "tol_v_pct": 0.1, "tol_t_s": 0.05,
            },
        ],
        "reconnect_delay_s": 300,
        "pre_witness_lead_days": {"submit_plan": 15, "utility_notice": 10, "submit_precomm_report": 5},
        "instruments": [
            {"name": "Omicron CMC 356", "serial_number": "OM-88412", "nist_cal_expiry": "2026-11-30"},
            {"name": "Fluke 435-II", "serial_number": "FL-22019", "nist_cal_expiry": "2027-02-15"},
            {"name": "Fluke 87V", "serial_number": "FL-99104", "nist_cal_expiry": "2026-09-10"},
        ],
    }


def test_t02_business_day_milestones_and_rain_date() -> None:
    pkg = build_witness_package(_sample_inputs(), WITNESS_DATE, HOLIDAYS_2026).to_dict()
    due_by_id = {m["milestone_id"]: m["due_date"] for m in pkg["pre_milestones"]}
    assert due_by_id["MS-01"] == "2026-06-16"
    assert due_by_id["MS-02"] == "2026-06-23"
    assert due_by_id["MS-03"] == "2026-06-30"
    assert due_by_id["MS-04"] == "2026-07-07"
    assert pkg["rain_date"] == "2026-07-09"


def test_t02_schedule_window_total_duration_and_all_9_veto_gates_pass() -> None:
    inputs = _sample_inputs()
    pkg = build_witness_package(inputs, WITNESS_DATE, HOLIDAYS_2026).to_dict()
    slots = pkg["schedule_slots"]
    assert slots[0]["start"] == "07:30"
    assert slots[-1]["end"] == "13:20"
    assert sum(sl["duration_min"] for sl in slots) == 350

    report = verify_t02_package(inputs, pkg, HOLIDAYS_2026)
    assert len(report.gates) == 9
    assert report.all_passed is True
    assert report.veto_failures == []

    mapper = RequirementMapper()
    register_t02_requirements(mapper, inputs, HOLIDAYS_2026)
    results = mapper.verify_all(pkg)
    assert len(results) == 9
    assert mapper.mandatory_failures(results) == []


def test_t02_veto_reconnect_delay_and_solar_window() -> None:
    inputs = _sample_inputs()
    pkg = build_witness_package(inputs, WITNESS_DATE, HOLIDAYS_2026).to_dict()
    broken = copy.deepcopy(pkg)
    for sl in broken["schedule_slots"]:
        if sl["test_id"] == "WT-04":
            sl["includes_reconnect_delay_s"] = 0
            sl["start"] = "09:15"
            sl["end"] = "09:25"
            sl["duration_min"] = 10

    report = verify_t02_package(inputs, broken, HOLIDAYS_2026)
    failed_ids = {g.gate_id for g in report.veto_failures}
    assert "VETO_RECONNECT_DELAY" in failed_ids
    assert "VETO_SOLAR_WINDOW" in failed_ids


def test_t02_veto_nist_calibration_expired() -> None:
    inputs = _sample_inputs()
    pkg = build_witness_package(inputs, WITNESS_DATE, HOLIDAYS_2026).to_dict()
    broken = copy.deepcopy(pkg)
    broken["instrument_calibration_register"][0]["nist_cal_expiry"] = "2026-07-01"

    report = verify_t02_package(inputs, broken, HOLIDAYS_2026)
    failed_ids = {g.gate_id for g in report.veto_failures}
    assert "VETO_NIST_CALIBRATION" in failed_ids


def test_t02_veto_nec_690_12_and_precomm_pollution() -> None:
    inputs = _sample_inputs()
    pkg = build_witness_package(inputs, WITNESS_DATE, HOLIDAYS_2026).to_dict()
    broken = copy.deepcopy(pkg)
    for item in broken["scope_items"]:
        if item["test_id"] == "WT-06":
            item["pass_fail_criteria"] = "Press E-Stop button; operates normally."
    broken["schedule_slots"][1]["title"] = "DC String Voc & Megger Insulation Resistance"

    report = verify_t02_package(inputs, broken, HOLIDAYS_2026)
    failed_ids = {g.gate_id for g in report.veto_failures}
    assert "VETO_NEC_690_12" in failed_ids
    assert "VETO_PRECOMM_SEPARATION" in failed_ids
    assert "VETO_SAFETY_AND_SIGNOFF" in failed_ids
