from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    veto: bool
    passed: bool
    message: str


def verify_compaction_audit_gates(audit: dict[str, Any]) -> list[GateResult]:
    """Independent post-audit verifier gates matching T16 Section 10."""
    pts: list[dict[str, Any]] = audit["audited_points"]
    summary: dict[str, Any] = audit["summary"]
    closures: list[dict[str, Any]] = audit["retest_closures"]
    cov: list[dict[str, Any]] = audit["coverage_matrix"]
    spec: dict[str, Any] = audit["spec"]

    gates: list[GateResult] = []

    # Gate V1 [VETO]: 100% point recalculation & ZAV / Proctor standard check
    missing_math = [p["test_id"] for p in pts if "dd_calc" not in p or "zav_dd" not in p]
    zav_passed_wrongly = [
        p["test_id"]
        for p in pts
        if p.get("audited_pass")
        and (
            float(p.get("dd_calc", 0.0)) > float(p.get("zav_dd", 1e9))
            or float(p.get("rc_calc", 0.0)) > float(spec["zav_rc_alarm_pct"])
        )
    ]
    std_passed_wrongly = [
        p["test_id"]
        for p in pts
        if p.get("audited_pass") and str(p.get("proctor_std", "")).upper() != str(spec["proctor_std"]).upper()
    ]
    v1_ok = not (missing_math or zav_passed_wrongly or std_passed_wrongly)
    gates.append(
        GateResult(
            gate_id="V1_MATH_ZAV_PROCTOR_VETO",
            veto=True,
            passed=v1_ok,
            message=(
                "OK"
                if v1_ok
                else f"missing={missing_math}, zav_pass={zav_passed_wrongly}, std_pass={std_passed_wrongly}"
            ),
        )
    )

    # Gate V2 [VETO]: 100% failed points tracked in 3D retest closure; zero covered-over passed
    failed_ids = {str(p["test_id"]) for p in pts if not p.get("audited_pass")}
    tracked_ids = {str(c["fail_id"]) for c in closures}
    untracked = sorted(failed_ids - tracked_ids)
    bad_closures = [
        c["fail_id"]
        for c in closures
        if c["closure_status"] == "TRUE_CLOSURE"
        and (
            abs(float(c["retest_elev_m"]) - float(c["fail_elev_m"])) > float(spec["retest_elev_tol_m"])
            or int(c["retest_lift"]) != int(c["fail_lift"])
        )
    ]
    v2_ok = not (untracked or bad_closures)
    gates.append(
        GateResult(
            gate_id="V2_3D_RETEST_CLOSURE_VETO",
            veto=True,
            passed=v2_ok,
            message="OK" if v2_ok else f"untracked={untracked}, illegal_true_closure={bad_closures}",
        )
    )

    # Gate V3: Dual criteria enforcement (no moisture-out-of-window point marked pass)
    dry_passed = [
        p["test_id"]
        for p in pts
        if p.get("audited_pass")
        and any("DRY_OF_OPTIMUM" in str(f) or "MOISTURE_OUT" in str(f) for f in p.get("flags", []))
    ]
    gates.append(
        GateResult(
            gate_id="V3_DUAL_CRITERIA_MOISTURE",
            veto=False,
            passed=not dry_passed,
            message="OK" if not dry_passed else f"Moisture violation marked pass: {dry_passed}",
        )
    )

    # Gate V4: Frequency deduplication (valid_independent_passes never exceeds passing tests in cell)
    inflated_cells = []
    for cell in cov:
        cell_passes = sum(
            1
            for p in pts
            if p["zone"] == cell["zone"]
            and p["lift"] == cell["lift"]
            and p["audited_pass"]
            and not p.get("is_trench")
        )
        if int(cell["valid_independent_passes"]) > cell_passes:
            inflated_cells.append((cell["zone"], cell["lift"]))
    gates.append(
        GateResult(
            gate_id="V4_FREQUENCY_DEDUP",
            veto=False,
            passed=not inflated_cells,
            message="OK" if not inflated_cells else f"Inflated frequency cells: {inflated_cells}",
        )
    )

    # Gate V5: Decision tree logical self-consistency
    zone_decisions: dict[str, str] = summary["zone_decisions"]
    has_any_hold_zone = any(v == "HOLD" for v in zone_decisions.values())
    has_any_release_zone = any(v == "RELEASE" for v in zone_decisions.values())
    if summary["site_defects"] or not has_any_release_zone:
        expected_dec = "REJECTED / HOLD"
    elif not has_any_hold_zone:
        expected_dec = "APPROVED"
    else:
        expected_dec = "PARTIAL / CONDITIONAL RELEASE"
    v5_ok = summary["overall_decision"] == expected_dec
    gates.append(
        GateResult(
            gate_id="V5_DECISION_CONSISTENCY",
            veto=True,
            passed=v5_ok,
            message="OK" if v5_ok else f"decision={summary['overall_decision']} != expected={expected_dec}",
        )
    )

    # Gate V6: Count conservation (pass + fail == total)
    v6_ok = int(summary["audited_pass_count"]) + int(summary["audited_fail_count"]) == int(summary["total_tests"])
    gates.append(
        GateResult(
            gate_id="V6_COUNT_CONSERVATION",
            veto=False,
            passed=v6_ok,
            message="OK" if v6_ok else "Audited pass + fail != total_tests",
        )
    )

    return gates


# Offline Critic defect benchmark samples for T16 (contributes 6 reproducible samples toward P1's 20 -> 40+ target)
T16_CRITIC_DEFECT_SAMPLES: list[dict[str, Any]] = [
    {
        "sample_id": "T16-D01",
        "defect": "ZAV_PASSED_AS_SUPER_COMPACTED",
        "expected_detect": True,
        "gate": "V1_MATH_ZAV_PROCTOR_VETO",
    },
    {
        "sample_id": "T16-D02",
        "defect": "D698_CURVE_ON_D1557_SPEC",
        "expected_detect": True,
        "gate": "V1_MATH_ZAV_PROCTOR_VETO",
    },
    {
        "sample_id": "T16-D03",
        "defect": "COVERED_OVER_RETEST_LIFT_JUMP",
        "expected_detect": True,
        "gate": "V2_3D_RETEST_CLOSURE_VETO",
    },
    {
        "sample_id": "T16-D04",
        "defect": "CLAY_DRY_OF_OPTIMUM_PASSED",
        "expected_detect": True,
        "gate": "V3_DUAL_CRITERIA_MOISTURE",
    },
    {
        "sample_id": "T16-D05",
        "defect": "FAILED_RETESTS_COUNTED_IN_FREQ",
        "expected_detect": True,
        "gate": "V4_FREQUENCY_DEDUP",
    },
    {
        "sample_id": "T16-D06",
        "defect": "APPROVED_DESPITE_HOLD_ZONE",
        "expected_detect": True,
        "gate": "V5_DECISION_CONSISTENCY",
    },
]
