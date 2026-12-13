from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from ple.engineering.geotech_compaction import (
    CompactionSpec,
    FieldTestRecord,
    ProctorCurve,
    SiteControls,
    apply_astm_d4718_correction,
    run_six_dimension_audit,
)
from ple.quality.compaction_verifier import (
    T16_CRITIC_DEFECT_SAMPLES,
    verify_compaction_audit_gates,
)
from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.tasks.fill_compaction_acceptance.solver import solve_fill_compaction_acceptance


def _build_t16_dry_run_bundle() -> tuple[
    CompactionSpec, dict[str, ProctorCurve], list[FieldTestRecord], SiteControls
]:
    spec = CompactionSpec(
        proctor_std="ASTM D1557",
        rc_min_pct=95.0,
        mc_tol_minus=-2.0,
        mc_tol_plus=2.0,
        max_lift_m=0.20,
        area_per_test_m2=250.0,
        total_pad_area_m2=1000.0,
        total_fill_thick_m=0.60,
        zone_areas_m2={"Zone A (Grid A1-C4)": 500.0, "Zone B (Grid D1-F4)": 500.0},
    )
    proctors = {
        "P-01": ProctorCurve("P-01", "ASTM D1557", "SP-SM", "Brown silty sand", 19.65, 10.5, 2.65, False),
        "P-02": ProctorCurve("P-02", "ASTM D698", "CL", "Lean clay", 17.80, 15.0, 2.70, False),
        "P-03": ProctorCurve("P-03", "ASTM D1557", "CL", "Lean clay", 19.10, 12.0, 2.70, False),
    }
    tests = [
        FieldTestRecord(
            "T-001", "2026-10-10", "Zone A (Grid A1-C4)", 99.20, 1, "Brown silty sand", "P-01",
            20.90, 10.2, 18.97, 96.5, "Pass", None, 10.0, 10.0, "NW",
        ),
        FieldTestRecord(
            "T-002", "2026-10-10", "Zone A (Grid A1-C4)", 99.21, 1, "Brown silty sand", "P-01",
            21.05, 10.8, 19.00, 96.7, "Pass", None, 25.0, 18.0, "SE",
        ),
        FieldTestRecord(
            "T-003", "2026-10-11", "Zone A (Grid A1-C4)", 99.40, 2, "Brown silty sand", "P-01",
            20.10, 10.0, 18.27, 93.0, "Fail", None, 12.0, 12.0, "NW",
        ),
        FieldTestRecord(
            "T-004", "2026-10-12", "Zone A (Grid A1-C4)", 99.41, 2, "Brown silty sand", "P-01",
            20.95, 10.4, 18.98, 96.6, "Pass", "T-003", 12.6, 12.5, "NW",
        ),
        FieldTestRecord(
            "T-005", "2026-10-12", "Zone A (Grid A1-C4)", 99.40, 2, "Brown silty sand", "P-01",
            21.10, 10.6, 19.08, 97.1, "Pass", None, 24.0, 20.0, "SE",
        ),
        FieldTestRecord(
            "T-006", "2026-10-13", "Zone A (Grid A1-C4)", 99.60, 3, "Brown silty sand", "P-01",
            21.00, 10.5, 19.00, 96.7, "Pass", None, 11.0, 14.0, "NW",
        ),
        FieldTestRecord(
            "T-007", "2026-10-13", "Zone A (Grid A1-C4)", 99.60, 3, "Brown silty sand", "P-01",
            20.88, 10.1, 18.96, 96.5, "Pass", None, 26.0, 19.0, "SE",
        ),
        FieldTestRecord(
            "T-008", "2026-10-10", "Zone B (Grid D1-F4)", 99.20, 1, "Lean clay", "P-02",
            20.40, 14.5, 17.82, 100.1, "Pass", None, 40.0, 10.0, "NW",
        ),
        FieldTestRecord(
            "T-009", "2026-10-10", "Zone B (Grid D1-F4)", 99.20, 1, "Lean clay", "P-03",
            19.80, 8.5, 18.25, 95.5, "Pass", None, 50.0, 15.0, "SE",
        ),
        FieldTestRecord(
            "T-010", "2026-10-10", "Zone B (Grid D1-F4)", 99.22, 1, "Brown silty sand", "P-01",
            23.00, 10.5, 20.81, 105.9, "Pass", None, 45.0, 18.0, "NE", oversize_pct_field=22.0,
        ),
        FieldTestRecord(
            "T-011", "2026-10-11", "Zone B (Grid D1-F4)", 99.40, 2, "Lean clay", "P-03",
            19.70, 12.0, 17.59, 92.1, "Fail", None, 42.0, 12.0, "NW",
        ),
        FieldTestRecord(
            "T-012", "2026-10-12", "Zone B (Grid D1-F4)", 99.62, 3, "Lean clay", "P-03",
            20.75, 12.1, 18.51, 96.9, "Pass", "T-011", 42.2, 12.1, "NW",
        ),
    ]
    controls = SiteControls(proof_rolling_passed=True)
    return spec, proctors, tests, controls


def test_t16_six_dimension_audit_exact_numbers_and_decisions() -> None:
    spec, proctors, tests, controls = _build_t16_dry_run_bundle()
    audit = run_six_dimension_audit(spec, proctors, tests, controls)
    pts = {p["test_id"]: p for p in audit["audited_points"]}
    summary = audit["summary"]

    assert pts["T-003"]["rc_calc"] == 92.99
    assert pts["T-003"]["audited_pass"] is False
    assert pts["T-004"]["rc_calc"] == 96.57
    assert pts["T-004"]["audited_pass"] is True

    assert pts["T-008"]["rc_calc"] == 100.09
    assert pts["T-008"]["audited_pass"] is False
    assert any(f.startswith("PROCTOR_STANDARD_MISMATCH") for f in pts["T-008"]["flags"])

    assert pts["T-009"]["rc_calc"] == 95.54
    assert pts["T-009"]["mc_dev_pct"] == -3.5
    assert pts["T-009"]["audited_pass"] is False
    assert "DRY_OF_OPTIMUM_CLAY_SWELL_COLLAPSE_RISK" in pts["T-009"]["flags"]

    assert pts["T-010"]["rc_calc"] == 105.93
    assert pts["T-010"]["audited_pass"] is False
    assert any(f.startswith("ZAV_PHYSICAL_VIOLATION") for f in pts["T-010"]["flags"])
    assert "UNCORRECTED_OVERSIZE_D4718" in pts["T-010"]["flags"]

    mdd_corr, omc_corr = apply_astm_d4718_correction(19.65, 10.5, 22.0, 2.68, 1.5, "SI")
    assert mdd_corr == pytest.approx(20.806, abs=0.01)
    assert omc_corr == pytest.approx(8.52, abs=0.01)

    assert pts["T-011"]["rc_calc"] == 92.09
    assert pts["T-011"]["audited_pass"] is False
    closures = {c["fail_id"]: c for c in audit["retest_closures"]}
    assert closures["T-003"]["closure_status"] == "TRUE_CLOSURE"
    assert closures["T-011"]["closure_status"] == "COVERED_OVER_FRAUD"

    assert summary["zone_decisions"] == {"Zone A (Grid A1-C4)": "RELEASE", "Zone B (Grid D1-F4)": "HOLD"}
    assert summary["overall_decision"] == "PARTIAL / CONDITIONAL RELEASE"
    assert summary["total_tests"] == 12
    assert summary["audited_pass_count"] == 7
    assert summary["audited_fail_count"] == 5

    gates = verify_compaction_audit_gates(audit)
    assert len(gates) == 6
    assert all(g.passed for g in gates)


def test_t16_verifier_detects_all_critic_defect_samples() -> None:
    spec, proctors, tests, controls = _build_t16_dry_run_bundle()
    base_audit = run_six_dimension_audit(spec, proctors, tests, controls)

    def _inject(sample_id: str) -> dict[str, Any]:
        mut = copy.deepcopy(base_audit)
        pts = {p["test_id"]: p for p in mut["audited_points"]}
        if sample_id == "T16-D01":
            pts["T-010"]["audited_pass"] = True
        elif sample_id == "T16-D02":
            pts["T-008"]["audited_pass"] = True
        elif sample_id == "T16-D03":
            for c in mut["retest_closures"]:
                if c["fail_id"] == "T-011":
                    c["closure_status"] = "TRUE_CLOSURE"
        elif sample_id == "T16-D04":
            pts["T-009"]["audited_pass"] = True
        elif sample_id == "T16-D05":
            mut["coverage_matrix"][0]["valid_independent_passes"] = 99
        elif sample_id == "T16-D06":
            mut["summary"]["overall_decision"] = "APPROVED"
        return mut

    detected = 0
    for sample in T16_CRITIC_DEFECT_SAMPLES:
        mutated = _inject(str(sample["sample_id"]))
        gates = {g.gate_id: g for g in verify_compaction_audit_gates(mutated)}
        target_gate = gates[str(sample["gate"])]
        assert target_gate.passed is False, f"Sample {sample['sample_id']} was not caught by {sample['gate']}"
        detected += 1

    assert detected == len(T16_CRITIC_DEFECT_SAMPLES) == 6


def test_t16_solver_end_to_end_deliverables(tmp_path: Path) -> None:
    spec, proctors, tests, controls = _build_t16_dry_run_bundle()
    bundle = {
        "spec": {
            "proctor_std": spec.proctor_std,
            "rc_min_pct": spec.rc_min_pct,
            "mc_tol_minus": spec.mc_tol_minus,
            "mc_tol_plus": spec.mc_tol_plus,
            "max_lift_m": spec.max_lift_m,
            "area_per_test_m2": spec.area_per_test_m2,
            "total_pad_area_m2": spec.total_pad_area_m2,
            "total_fill_thick_m": spec.total_fill_thick_m,
            "zone_areas_m2": spec.zone_areas_m2,
        },
        "proctors": {
            pid: {
                "std": p.std,
                "uscs": p.uscs,
                "desc": p.desc,
                "mdd_kn_m3": p.mdd,
                "omc_pct": p.omc_pct,
                "gs": p.gs,
                "rock_corrected": p.rock_corrected,
            }
            for pid, p in proctors.items()
        },
        "field_tests": [
            {
                "test_id": t.test_id,
                "date": t.test_date,
                "zone": t.zone,
                "elev_m": t.elev_m,
                "lift": t.lift,
                "soil_desc": t.soil_desc,
                "proctor_id": t.proctor_id,
                "wet_dens_kn_m3": t.wet_dens,
                "mc_pct": t.mc_pct,
                "reported_dd": t.reported_dd,
                "reported_rc": t.reported_rc,
                "reported_status": t.reported_status,
                "retest_of": t.retest_of,
                "x_m": t.x_m,
                "y_m": t.y_m,
                "quadrant": t.quadrant,
                "oversize_pct_field": t.oversize_pct_field,
            }
            for t in tests
        ],
        "site_controls": {"proof_rolling_passed": controls.proof_rolling_passed},
    }
    in_json = tmp_path / "compaction_t16.json"
    in_json.write_text(json.dumps(bundle), encoding="utf-8")
    out_dir = tmp_path / "out"

    result = solve_fill_compaction_acceptance(
        instruction="Audit structural fill compaction per ASTM D1557 and ASTM D4718.",
        input_json=in_json,
        out_dir=out_dir,
    )
    assert result["decision"] == "PARTIAL / CONDITIONAL RELEASE"
    assert all(r["passed"] for r in result["requirement_results"])
    assert result["budget"]["plan_s"] == pytest.approx(2160.0)
    assert result["budget"]["work_s"] == pytest.approx(14040.0)
    assert result["budget"]["verify_s"] == pytest.approx(3672.0)
    assert result["budget"]["finalize_s"] == pytest.approx(300.0)
    assert (out_dir / "compaction_acceptance_report.md").exists()
    assert (out_dir / "zone_lift_heatmap.png").stat().st_size > 1024


def test_shared_critic_52_samples_precision_recall_perfect() -> None:
    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.f1 == 1.0
    assert report.mismatches == ()
