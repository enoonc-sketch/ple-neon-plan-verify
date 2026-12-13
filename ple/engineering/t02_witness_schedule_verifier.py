"""T02 Verifier: Hard-veto schedule, scope, NIST calibration, NEC 690.12 & business-day verifier."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ple.engineering.t02_witness_solver import parse_hhmm, subtract_business_days
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


@dataclass
class GateResult:
    """Result of a single T02 verification gate."""

    gate_id: str
    veto: bool
    passed: bool
    message: str


@dataclass
class T02VerificationReport:
    """Aggregate report across all 9 T02 VETO gates."""

    gates: list[GateResult] = field(default_factory=list)

    @property
    def veto_failures(self) -> list[GateResult]:
        return [g for g in self.gates if g.veto and not g.passed]

    @property
    def all_passed(self) -> bool:
        return all(g.passed for g in self.gates)


_FORBIDDEN_PRECOMM_TERMS = re.compile(
    r"\b(megger|insulation\s+resistance|string\s+voc|dc\s+string\s+continuity|dlro)\b"
    r"|(绝缘摇表|直流组串\s*Voc|组串绝缘)",
    re.IGNORECASE,
)

_VAGUE_CRITERIA_TERMS = re.compile(
    r"(运行正常即可|工作正常即可|正常即可|\boperates\s+normally\b|\bworks\s+fine\b|\bas\s+expected\b)",
    re.IGNORECASE,
)


def verify_t02_package(
    inputs: dict[str, Any],
    package: dict[str, Any],
    holidays_iso: list[str],
    solar_window: tuple[str, str] = ("10:00", "14:30"),
    min_op_overhead_min: int = 5,
    ramp_time_s: int = 120,
) -> T02VerificationReport:
    """Run all T02 hard-veto and quantitative engineering gates."""
    report = T02VerificationReport()
    scope = package.get("scope_items", [])
    slots = package.get("schedule_slots", [])
    site = inputs["site"]
    system = inputs["system"]
    reconnect_s = int(inputs.get("reconnect_delay_s", 300))
    w_date = date.fromisoformat(package["witness_date"])
    holidays = {date.fromisoformat(h) for h in holidays_iso}

    # Gate 1 [VETO]: Scope <-> Schedule 100% bidirectional ID mapping & equipment/ANSI coverage
    scope_ids = {s["test_id"] for s in scope}
    sched_wt_ids = {sl["test_id"] for sl in slots if sl["test_id"].startswith("WT-")}
    missing_in_sched = sorted(scope_ids - sched_wt_ids)
    orphan_in_sched = sorted(sched_wt_ids - scope_ids)
    scope_blob = " ".join(
        f"{s['test_object']} {s['pass_fail_criteria']} {' '.join(s['procedure_steps'])}"
        for s in scope
    )
    missing_equip: list[str] = []
    for inv in system.get("inverters", []):
        if inv["id"] not in scope_blob:
            missing_equip.append(f"inverter:{inv['id']}")
    for ps in inputs.get("protection_settings", []):
        if system.get("has_relay", False) and ps["ansi_code"] not in scope_blob:
            missing_equip.append(f"ansi:{ps['ansi_code']}")
    if system.get("has_scada", False) and "WT-07" not in scope_ids:
        missing_equip.append("SCADA:WT-07")
    if system.get("has_dtt", False) and "DTT" not in scope_blob:
        missing_equip.append("DTT")
    g1_ok = not (missing_in_sched or orphan_in_sched or missing_equip)
    report.gates.append(
        GateResult(
            gate_id="VETO_SCOPE_COVERAGE",
            veto=True,
            passed=g1_ok,
            message=(
                "100% bidirectional Scope<->Schedule & asset/ANSI coverage."
                if g1_ok
                else (
                    f"Coverage gap: missing_in_sched={missing_in_sched}, "
                    f"orphan={orphan_in_sched}, missing_assets={missing_equip}"
                )
            ),
        )
    )

    # Gate 2 [VETO]: Time arithmetic continuity, no overlap, within municipal work_window
    work_start = parse_hhmm(site["work_window"][0])
    work_end = parse_hhmm(site["work_window"][1])
    time_errors: list[str] = []
    prev_end: int | None = None
    for sl in slots:
        st, en = parse_hhmm(sl["start"]), parse_hhmm(sl["end"])
        if en - st != sl["duration_min"] or sl["duration_min"] <= 0:
            time_errors.append(f"{sl['slot_id']}: duration {sl['duration_min']} != {en - st}")
        if st < work_start or en > work_end:
            time_errors.append(
                f"{sl['slot_id']}: [{sl['start']},{sl['end']}] outside work_window {site['work_window']}"
            )
        if prev_end is not None and st != prev_end:
            time_errors.append(f"{sl['slot_id']}: discontinuity {sl['start']} != prev end {prev_end}")
        prev_end = en
    report.gates.append(
        GateResult(
            gate_id="VETO_TIME_ARITHMETIC",
            veto=True,
            passed=not time_errors,
            message=(
                "Schedule arithmetic continuous and within municipal work window."
                if not time_errors
                else "; ".join(time_errors)
            ),
        )
    )

    # Gate 3 [VETO]: IEEE 1547 forced 300s reconnect delay + ramp time explicitly accounted for
    scope_by_id = {s["test_id"]: s for s in scope}
    min_rec_slot_min = (reconnect_s + ramp_time_s) / 60.0 + min_op_overhead_min
    rec_errors: list[str] = []
    for sl in slots:
        tid = sl["test_id"]
        if tid in scope_by_id and scope_by_id[tid].get("requires_reconnect_delay", False):
            if sl.get("includes_reconnect_delay_s", 0) < reconnect_s:
                rec_errors.append(
                    f"{tid}: includes_reconnect_delay_s={sl.get('includes_reconnect_delay_s', 0)} < {reconnect_s}"
                )
            if sl["duration_min"] < min_rec_slot_min:
                rec_errors.append(
                    f"{tid}: duration {sl['duration_min']}m < min {min_rec_slot_min:.1f}m (reconnect+ramp+op)"
                )
    report.gates.append(
        GateResult(
            gate_id="VETO_RECONNECT_DELAY",
            veto=True,
            passed=not rec_errors,
            message=(
                f"All trip/anti-islanding slots enforce >= {reconnect_s}s IEEE 1547 reconnect delay + ramp."
                if not rec_errors
                else "; ".join(rec_errors)
            ),
        )
    )

    # Gate 4 [VETO]: High-irradiance dynamic tests locked inside [10:00, 14:30]
    sol_st, sol_en = parse_hhmm(solar_window[0]), parse_hhmm(solar_window[1])
    sol_errors: list[str] = []
    for sl in slots:
        tid = sl["test_id"]
        if tid in scope_by_id and scope_by_id[tid].get("requires_high_irradiance", False):
            st, en = parse_hhmm(sl["start"]), parse_hhmm(sl["end"])
            if st < sol_st or en > sol_en:
                sol_errors.append(f"{tid}: [{sl['start']},{sl['end']}] outside solar window {list(solar_window)}")
    report.gates.append(
        GateResult(
            gate_id="VETO_SOLAR_WINDOW",
            veto=True,
            passed=not sol_errors,
            message=(
                f"All dynamic loaded tests locked inside solar window {list(solar_window)}."
                if not sol_errors
                else "; ".join(sol_errors)
            ),
        )
    )

    # Gate 5 [VETO]: Strict separation of Pre-Commissioning cold checks vs On-Site Witness Scope
    pollution = [
        sl["slot_id"]
        for sl in slots
        if _FORBIDDEN_PRECOMM_TERMS.search(f"{sl['title']} {sl.get('notes', '')}")
    ]
    has_precomm_gate = len(package.get("pre_commissioning_prerequisites", [])) >= 3
    g5_ok = (not pollution) and has_precomm_gate
    report.gates.append(
        GateResult(
            gate_id="VETO_PRECOMM_SEPARATION",
            veto=True,
            passed=g5_ok,
            message=(
                "Pre-commissioning cold checks strictly separated from on-site witness schedule."
                if g5_ok
                else f"Pre-comm pollution in slots={pollution} or missing pre-commissioning checklist."
            ),
        )
    )

    # Gate 6 [VETO]: Valid NIST calibration certificates for all test instruments
    instruments = package.get("instrument_calibration_register", [])
    cal_errors: list[str] = []
    if not instruments:
        cal_errors.append("Instrument calibration register is empty")
    for inst in instruments:
        exp_raw = inst.get("nist_cal_expiry")
        if not inst.get("serial_number") or not exp_raw:
            cal_errors.append(f"{inst.get('name', 'unknown')}: missing serial_number or nist_cal_expiry")
            continue
        if date.fromisoformat(exp_raw) <= w_date:
            cal_errors.append(
                f"{inst['name']} ({inst['serial_number']}): NIST cert expired {exp_raw} <= witness_date {w_date}"
            )
    report.gates.append(
        GateResult(
            gate_id="VETO_NIST_CALIBRATION",
            veto=True,
            passed=not cal_errors,
            message=(
                "All test instruments have valid NIST-traceable calibration certificates."
                if not cal_errors
                else "; ".join(cal_errors)
            ),
        )
    )

    # Gate 7 [VETO]: NEC 690.12 Rapid Shutdown measured voltage decay <= 30s to <= 30V / 80V
    wt06 = scope_by_id.get("WT-06")
    g7_ok = False
    if wt06:
        crit = wt06["pass_fail_criteria"]
        g7_ok = all(tok in crit for tok in ("30.0 s", "30.0 V", "80.0 V"))
    report.gates.append(
        GateResult(
            gate_id="VETO_NEC_690_12",
            veto=True,
            passed=g7_ok,
            message=(
                "WT-06 enforces measured NEC 690.12 decay <=30s to <=30V outside / <=80V inside."
                if g7_ok
                else "WT-06 missing or lacks quantitative 30s / 30V / 80V measured voltage criteria."
            ),
        )
    )

    # Gate 8 [VETO]: Pre-witness milestones strictly back-calculated by business days (excl. weekends/holidays)
    ms_errors: list[str] = []
    for ms in package.get("pre_milestones", []):
        expected = subtract_business_days(w_date, int(ms["lead_business_days"]), holidays).isoformat()
        if ms["due_date"] != expected:
            ms_errors.append(f"{ms['milestone_id']}: due_date {ms['due_date']} != business-day expected {expected}")
    report.gates.append(
        GateResult(
            gate_id="VETO_BUSDAY_MILESTONES",
            veto=True,
            passed=not ms_errors and bool(package.get("pre_milestones")),
            message=(
                "All pre-witness milestones verified against business-day calendar & holidays."
                if (not ms_errors and package.get("pre_milestones"))
                else "; ".join(ms_errors or ["Missing pre_milestones"])
            ),
        )
    )

    # Gate 9 [VETO]: Safety (LOTO/PPE/Tailboard/Abort), Weather Contingency, Sign-Off & zero vague criteria
    safety = package.get("safety_protocol", {})
    vague_ids = [s["test_id"] for s in scope if _VAGUE_CRITERIA_TERMS.search(s["pass_fail_criteria"])]
    g9_ok = (
        bool(safety.get("loto_required"))
        and bool(safety.get("tailboard_briefing_mandatory"))
        and "PPE" in str(safety.get("nfpa_70e_ppe", ""))
        and len(safety.get("abort_criteria", [])) >= 3
        and bool(package.get("weather_contingency", {}).get("backup_rain_date"))
        and len(package.get("sign_off_sheet", {}).get("signatories", [])) >= 4
        and not vague_ids
    )
    report.gates.append(
        GateResult(
            gate_id="VETO_SAFETY_AND_SIGNOFF",
            veto=True,
            passed=g9_ok,
            message=(
                "Safety (LOTO/PPE/Tailboard/Abort), Rain Date contingency, 4-party Sign-Off & criteria verified."
                if g9_ok
                else f"Safety/sign-off incomplete or vague pass/fail found in {vague_ids}"
            ),
        )
    )

    return report


def register_t02_requirements(
    mapper: RequirementMapper,
    inputs: dict[str, Any],
    holidays_iso: list[str],
) -> None:
    """Bind all T02 mandatory requirements as executable checks in canonical RequirementMapper."""

    def _gate_check(gate_id: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
        def _fn(bundle: dict[str, Any]) -> tuple[bool, str]:
            rep = verify_t02_package(inputs, bundle, holidays_iso)
            for g in rep.gates:
                if g.gate_id == gate_id:
                    return g.passed, g.message
            return False, f"Gate {gate_id} not found"

        return _fn

    specs = [
        ("T02-R1", "100% Scope<->Schedule & asset/ANSI coverage", "Section 4 & 5", "VETO_SCOPE_COVERAGE"),
        ("T02-R2", "Continuous schedule within municipal work window", "Section 5", "VETO_TIME_ARITHMETIC"),
        (
            "T02-R3",
            "IEEE 1547 300s reconnect delay + ramp in every trip slot",
            "Section 5 / WT-04..06",
            "VETO_RECONNECT_DELAY",
        ),
        (
            "T02-R4",
            "Dynamic loaded tests locked inside 10:00-14:30 solar window",
            "Section 5 / Solar Window",
            "VETO_SOLAR_WINDOW",
        ),
        (
            "T02-R5",
            "Pre-commissioning strictly separated from witness scope",
            "Section 3 & 5",
            "VETO_PRECOMM_SEPARATION",
        ),
        (
            "T02-R6",
            "Valid NIST-traceable calibration certs for all instruments",
            "Section 3 / Cal Register",
            "VETO_NIST_CALIBRATION",
        ),
        (
            "T02-R7",
            "NEC 690.12 Rapid Shutdown measured <=30s to <=30V/80V",
            "Section 4 / WT-06",
            "VETO_NEC_690_12",
        ),
        (
            "T02-R8",
            "Pre-witness milestones back-calculated by business days",
            "Section 3 / Milestones",
            "VETO_BUSDAY_MILESTONES",
        ),
        (
            "T02-R9",
            "LOTO/PPE/Abort, Rain Date, 4-party Sign-Off & criteria",
            "Section 2 & 6",
            "VETO_SAFETY_AND_SIGNOFF",
        ),
    ]
    for rid, desc, loc, gid in specs:
        mapper.register(
            ExecutableRequirement(
                req_id=rid,
                description=desc,
                target_artifact="T02_Witness_Package",
                locator=loc,
                mandatory=True,
                predicate=_gate_check(gid),
            )
        )
