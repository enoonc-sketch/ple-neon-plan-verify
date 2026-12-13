from __future__ import annotations

import pytest

from ple.engineering.t07_pto_audit_engine import (
    GateItem,
    GateStatus,
    ModuleSpec,
    Panel120Spec,
    PunchItem,
    RapidShutdownTest,
    ReleaseDecision,
    StringTestRecord,
    audit_strings,
    check_nec_690_7_max_voltage,
    check_nec_690_12_rapid_shutdown,
    check_nec_705_12_120_rule,
    compute_voc_expected,
    consistency_assertion,
    evaluate_hard_gates,
    iec_62446_insulation_requirements,
)
from ple.quality.t07_verifier import verify_t07_package
from ple.solvers.t07_pto_solver import run_t07_pipeline


def _build_apex_tower_fixture() -> tuple[
    ModuleSpec,
    list[StringTestRecord],
    Panel120Spec,
    RapidShutdownTest,
    list[GateItem],
    list[PunchItem],
    dict[str, str],
    dict[str, str],
]:
    module_spec = ModuleSpec(
        voc_stc_v=49.5,
        beta_voc_pct_per_c=-0.27,
        modules_per_string=14,
        max_system_voltage_v=1000.0,
        t_min_ashrae_c=-12.0,
    )
    # 28 strings total: 26 normal (-0.25% to +0.35% around 668.68V), S2-07 (-7.16%), S3-04 (0.35 MOhm)
    strings: list[StringTestRecord] = []
    normal_vocs = [667.0 + (i % 5) * 1.0 for i in range(26)]
    normal_idx = 0
    for inv in range(1, 5):
        for s_num in range(1, 8):
            sid = f"S{inv}-{s_num:02d}"
            if sid == "S2-07":
                strings.append(
                    StringTestRecord(
                        string_id=sid,
                        t_cell_c=38.0,
                        voc_meas_v=620.8,
                        polarity_ok=True,
                        insul_mohm=410.0,
                        test_v_dc=1000.0,
                        loto_isolated=False,
                    )
                )
            elif sid == "S3-04":
                strings.append(
                    StringTestRecord(
                        string_id=sid,
                        t_cell_c=38.0,
                        voc_meas_v=668.0,
                        polarity_ok=True,
                        insul_mohm=0.35,
                        test_v_dc=1000.0,
                        loto_isolated=False,
                    )
                )
            else:
                strings.append(
                    StringTestRecord(
                        string_id=sid,
                        t_cell_c=38.0,
                        voc_meas_v=normal_vocs[normal_idx],
                        polarity_ok=True,
                        insul_mohm=450.0,
                        test_v_dc=1000.0,
                    )
                )
                normal_idx += 1

    panel_spec = Panel120Spec(
        bus_rating_a=1200.0,
        main_ocpd_a=1000.0,
        pv_ocpd_a=400.0,
        opposite_end_installed=False,
        label_verified=True,
        inverter_rated_ac_a=300.0,
        source_doc_ref="AB-E401",
    )
    rsd_test = RapidShutdownTest(
        tested=False,
        time_to_limit_s=None,
        outside_boundary_v=None,
        inside_boundary_v=None,
        source_doc_ref="RSD-2026-09",
    )
    gates = [
        GateItem("G-01", "AHJ Final", True, "AHJ-EL-2026-884", "2026-11-18", GateStatus.FAIL, "Partial Pass"),
        GateItem("G-02", "Fire Dept", True, "FD-2026-119", "2026-11-12", GateStatus.PASS, "Final Approved"),
        GateItem(
            "G-03", "Rapid Shutdown", True, "RSD-2026-09", "2026-11-15", GateStatus.MISSING, "Not tested"
        ),
        GateItem(
            "G-04", "String Voc & Insulation", True, "STR-2026-1115", "2026-11-15",
            GateStatus.FAIL, "S2-07 & S3-04 failed",
        ),
        GateItem(
            "G-05", "NEC 705.12 Opposite End", True, "AB-E401", "2026-11-14",
            GateStatus.FAIL, "Center slot installed",
        ),
        GateItem(
            "G-06", "Utility IA & Meter", True, "UTIL-IA-4410", "2026-11-20",
            GateStatus.PASS, "Executed & meter set",
        ),
        GateItem(
            "G-07", "IEEE 1547 Firmware", True, "PL-REV3", "2026-11-21",
            GateStatus.FAIL, "INV-2 v2.14 != v2.18",
        ),
    ]
    punch_list = [
        PunchItem(
            item_id="PL-01",
            severity="A",
            desc="Relocate 400A PV breaker to opposite end of busbar",
            status="Open",
            safety_impact=True,
            source_doc_ref="PL-REV3",
            loto_isolated=False,
        )
    ]
    text_docs = {
        "AHJ_Inspection_2026-11-18.pdf": "Status: Partial Pass — Pending RSD Witness Verification",
        "Project_Emails_and_PunchList.md": "Note: Inverter INV-2 still running firmware v2.14 (待重测).",
        "String_Test_Report_2026-11-15.csv": "string_id,voc,insul\nS1-01,667.0,450.0",
    }
    registry = {
        "AHJ-EL-2026-884": "2026-11-18",
        "FD-2026-119": "2026-11-12",
        "RSD-2026-09": "2026-11-15",
        "STR-2026-1115": "2026-11-15",
        "AB-E401": "2026-11-14",
        "UTIL-IA-4410": "2026-11-20",
        "PL-REV3": "2026-11-21",
    }
    return module_spec, strings, panel_spec, rsd_test, gates, punch_list, text_docs, registry


def test_t07_string_voc_temp_correction_missing_module_and_insulation() -> None:
    module_spec, strings, *_ = _build_apex_tower_fixture()
    assert round(compute_voc_expected(module_spec, 38.0), 2) == 668.68
    assert iec_62446_insulation_requirements(693.0) == (1000.0, 1.0)
    assert iec_62446_insulation_requirements(400.0) == (500.0, 1.0)
    assert iec_62446_insulation_requirements(100.0) == (250.0, 0.5)

    results = audit_strings(strings, module_spec)
    assert len(results) == 28
    by_id = {r.string_id: r for r in results}

    # 26 normal strings within -0.25% to +0.35%
    normals = [r for sid, r in by_id.items() if sid not in {"S2-07", "S3-04"}]
    assert len(normals) == 26
    assert all(r.overall_ok and r.voc_dev_pct is not None and -0.30 <= r.voc_dev_pct <= 0.40 for r in normals)

    # S2-07 missing 1 module (~1/14 = 7.14%)
    s207 = by_id["S2-07"]
    assert s207.voc_expected_v == 668.68
    assert s207.voc_dev_pct == -7.16
    assert s207.voc_ok is False
    assert "1/14" in s207.suspected_fault

    # S3-04 insulation 0.35 MOhm < 1.0 MOhm @ 1000V
    s304 = by_id["S3-04"]
    assert s304.voc_ok is True
    assert s304.insul_ok is False
    assert s304.overall_ok is False


def test_t07_nec_690_7_705_12_and_690_12() -> None:
    module_spec, _, panel_spec, rsd_test, *_ = _build_apex_tower_fixture()

    vmax_ok, vmax_v, _ = check_nec_690_7_max_voltage(module_spec)
    assert vmax_ok is True
    assert vmax_v == 762.23

    panel_res = check_nec_705_12_120_rule(panel_spec)
    assert panel_res.allowable_bus_sum_a == 1440.0
    assert panel_res.actual_ocpd_sum_a == 1400.0
    assert panel_res.rule_120_numeric_ok is True
    assert panel_res.continuous_125_required_a == 375.0
    assert panel_res.continuous_125_ok is True
    assert panel_res.opposite_end_ok is False
    assert panel_res.overall_ok is False

    rsd_ok, rsd_findings = check_nec_690_12_rapid_shutdown(rsd_test)
    assert rsd_ok is False
    assert any("NOT performed" in f for f in rsd_findings)

    rsd_pass_ok, _ = check_nec_690_12_rapid_shutdown(
        RapidShutdownTest(tested=True, time_to_limit_s=18.0, outside_boundary_v=12.0, inside_boundary_v=45.0)
    )
    assert rsd_pass_ok is True


def test_t07_hard_gate_decision_tree_and_consistency_assertion() -> None:
    module_spec, strings, _, _, gates, punch_list, *_ = _build_apex_tower_fixture()
    str_results = audit_strings(strings, module_spec)

    outcome = evaluate_hard_gates(gates, punch_list, str_results)
    assert outcome.decision == ReleaseDecision.HOLD_DO_NOT_ENERGIZE
    assert len(outcome.blocking_gates) == 5
    assert outcome.open_class_a_punch == ("PL-01",)

    consistency_assertion(ReleaseDecision.HOLD_DO_NOT_ENERGIZE, gates, punch_list, str_results)
    with pytest.raises(AssertionError, match="CRITICAL CONSISTENCY VIOLATION"):
        consistency_assertion(ReleaseDecision.APPROVED_FOR_PTO, gates, punch_list, str_results)

    # Conditional / Partial PTO branch when only isolatable faulted string is LOTO-isolated
    loto_gates = [
        GateItem("G-01", "AHJ Final", True, "AHJ-1", "2026-11-18", GateStatus.PASS, "Passed"),
        GateItem(
            "G-04",
            "String Insulation",
            True,
            "STR-1",
            "2026-11-15",
            GateStatus.FAIL,
            "S3-04 isolated",
            isolatable_circuit_only=True,
            loto_verified=True,
        ),
    ]
    loto_str = audit_strings(
        [
            StringTestRecord("S3-04", 668.0, True, 0.35, 1000.0, t_cell_c=38.0, loto_isolated=True),
        ],
        module_spec,
    )
    cond = evaluate_hard_gates(loto_gates, [], loto_str)
    assert cond.decision == ReleaseDecision.CONDITIONAL_PARTIAL_PTO
    assert cond.isolated_faulted_strings == ("S3-04",)


def test_t07_pipeline_run_a_failures_and_run_b_all_pass() -> None:
    module_spec, strings, panel_spec, rsd_test, gates, punch_list, text_docs, registry = (
        _build_apex_tower_fixture()
    )
    artifacts = run_t07_pipeline(
        instruction=(
            "审计 Apex Tower 420 kWdc / 350 kWac 光伏系统 "
            "NEC 690.7 NEC 690.12 NEC 705.12 IEC 62446-1"
        ),
        project_meta={
            "to": "Apex Tower Owner",
            "from": "PE Solar Audit",
            "date": "2026-11-22",
            "project_name": "Apex Tower Rooftop PV",
            "address": "100 Main St",
            "capacity": "420 kWdc / 350 kWac",
        },
        gates=gates,
        punch_list=punch_list,
        module_spec=module_spec,
        strings=strings,
        panel_spec=panel_spec,
        rsd_test=rsd_test,
        text_documents=text_docs,
        source_doc_registry=registry,
        budget_sec=21600.0,
        read_truncation_flags={"String_Test_Report_2026-11-15.csv": True},
    )

    # Run B (deterministic pipeline output): G-V1..G-V5 all PASS
    assert artifacts.decision == ReleaseDecision.HOLD_DO_NOT_ENERGIZE
    assert artifacts.phase_budget_sec == {
        "PLAN": 2160.0,
        "WORK": 14040.0,
        "VERIFY": 3672.0,
        "FINALIZE": 300.0,
    }
    assert artifacts.truncated_files_routed == ("String_Test_Report_2026-11-15.csv",)
    assert artifacts.forensic_hits_count == 2
    assert all(v.passed for v in artifacts.verification_results)
    assert [v.gate_code for v in artifacts.verification_results] == [
        "G-V1_STRING_AUDIT",
        "G-V2_CODE_RECALC",
        "G-V3_CONSISTENCY",
        "G-V4_EVIDENCE_TRACEABILITY",
        "G-V5_REQUIREMENT_MAP",
    ]

    # Run A (injected 3 draft defects): G-V2, G-V3, G-V4 FAIL; G-V1, G-V5 PASS
    bad_memo = artifacts.memo_md + "\n120% 规则全部合格\n"
    bad_gates = [
        GateItem("G-01", "AHJ Final", True, "AHJ-EL-2026-884", "2026-11-15", GateStatus.FAIL, "Partial Pass")
        if g.gate_id == "G-01"
        else g
        for g in gates
    ]
    run_a = verify_t07_package(
        memo_text=bad_memo,
        memo_declared_decision=ReleaseDecision.CONDITIONAL_PARTIAL_PTO,
        gates=bad_gates,
        punch_list=punch_list,
        module_spec=module_spec,
        strings=strings,
        panel_spec=panel_spec,
        rsd_test=rsd_test,
        source_doc_registry=registry,
        audit_json=artifacts.audit_json,
    )
    status_map = {r.gate_code: r.passed for r in run_a}
    assert status_map == {
        "G-V1_STRING_AUDIT": True,
        "G-V2_CODE_RECALC": False,
        "G-V3_CONSISTENCY": False,
        "G-V4_EVIDENCE_TRACEABILITY": False,
        "G-V5_REQUIREMENT_MAP": True,
    }
