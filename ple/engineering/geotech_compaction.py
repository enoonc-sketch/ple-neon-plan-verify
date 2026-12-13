from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

GAMMA_W_KN_M3 = 9.81
GAMMA_W_PCF = 62.428

COHESIVE_USCS = {"CL", "CH", "CL-ML", "ML", "MH", "OH", "OL", "SC", "GC"}
GRANULAR_USCS = {"SP", "SW", "SP-SM", "SW-SM", "SM", "GP", "GW", "GP-GM", "GW-GM", "GM"}

SOIL_KEYWORD_GROUPS: dict[str, set[str]] = {
    "clay": {"clay", "cl", "ch", "cohesive", "fat clay", "lean clay", "粘土", "黏土"},
    "silt": {"silt", "ml", "mh", "silty", "粉土"},
    "sand": {"sand", "sp", "sw", "sm", "sp-sm", "sw-sm", "砂", "砂土"},
    "gravel": {"gravel", "gp", "gw", "gm", "crushed", "stone", "aggregate", "砾", "碎石"},
}


@dataclass(frozen=True)
class CompactionSpec:
    proctor_std: str
    rc_min_pct: float
    mc_tol_minus: float
    mc_tol_plus: float
    max_lift_m: float
    area_per_test_m2: float
    total_pad_area_m2: float
    total_fill_thick_m: float
    unit_system: str = "SI"  # "SI" (kN/m3, m) | "US" (pcf, ft)
    retest_xy_tol_m: float = 1.50
    retest_elev_tol_m: float = 0.08
    covered_over_jump_m: float = 0.15
    zav_rc_alarm_pct: float = 103.5
    zone_areas_m2: dict[str, float] = field(default_factory=dict)
    trench_req_tests: int = 0


@dataclass(frozen=True)
class ProctorCurve:
    proctor_id: str
    std: str
    uscs: str
    desc: str
    mdd: float
    omc_pct: float
    gs: float = 2.65
    rock_corrected: bool = False
    oversize_pct: float = 0.0
    gsb_oversize: float = 2.68
    mc_oversize_pct: float = 1.5


@dataclass(frozen=True)
class FieldTestRecord:
    test_id: str
    test_date: str
    zone: str
    elev_m: float
    lift: int
    soil_desc: str
    proctor_id: str
    wet_dens: float
    mc_pct: float
    reported_dd: float | None
    reported_rc: float | None
    reported_status: str | None = None
    retest_of: str | None = None
    x_m: float | None = None
    y_m: float | None = None
    quadrant: str | None = None  # "N" | "S" | "E" | "W" | "NE" | "NW" | "SE" | "SW"
    method: str = "ASTM D6938"
    gauge_id: str | None = None
    gauge_cal_expiry: str | None = None
    oversize_pct_field: float = 0.0
    is_trench: bool = False


@dataclass(frozen=True)
class SiteControls:
    proof_rolling_passed: bool = True
    proof_rolling_notes: str = ""
    trench_tests_completed: int = 0
    gauge_calibrations: dict[str, str] = field(default_factory=dict)  # gauge_id -> YYYY-MM-DD


def _gamma_w(unit_system: str) -> float:
    return GAMMA_W_PCF if unit_system.upper() == "US" else GAMMA_W_KN_M3


def calc_dry_density(wet_dens: float, mc_pct: float) -> float:
    return wet_dens / (1.0 + mc_pct / 100.0)


def calc_zav_dry_density(mc_pct: float, gs: float, unit_system: str = "SI") -> float:
    gw = _gamma_w(unit_system)
    return (gs * gw) / (1.0 + gs * (mc_pct / 100.0))


def apply_astm_d4718_correction(
    mdd_fine: float,
    omc_fine_pct: float,
    pc_pct: float,
    gsb: float = 2.68,
    mc_coarse_pct: float = 1.5,
    unit_system: str = "SI",
) -> tuple[float, float]:
    """ASTM D4718 mass-weighted oversize rock correction when Pc >= 5%."""
    if pc_pct < 5.0:
        return mdd_fine, omc_fine_pct
    if pc_pct >= 100.0:
        raise ValueError("Oversize fraction Pc must be < 100%")
    pf = 100.0 - pc_pct
    gw = _gamma_w(unit_system)
    mdd_corr = 100.0 / ((pf / mdd_fine) + (pc_pct / (gsb * gw)))
    omc_corr = (omc_fine_pct * pf + mc_coarse_pct * pc_pct) / 100.0
    return mdd_corr, omc_corr


def _soil_family(text: str, uscs: str = "") -> set[str]:
    combined = f"{text} {uscs}".lower()
    families: set[str] = set()
    for fam, kws in SOIL_KEYWORD_GROUPS.items():
        if any(kw in combined for kw in kws):
            families.add(fam)
    return families


def _norm_std(std: str) -> str:
    s = std.upper().replace("-", " ").strip()
    if "1557" in s:
        return "ASTM D1557"
    if "698" in s:
        return "ASTM D698"
    return s


def _parse_date(val: str) -> date:
    return date.fromisoformat(val[:10])


def run_six_dimension_audit(
    spec: CompactionSpec,
    proctors: dict[str, ProctorCurve],
    tests: list[FieldTestRecord],
    controls: SiteControls | None = None,
) -> dict[str, Any]:
    """Execute full 6-dimension forensic geotechnical compaction audit."""
    ctrl = controls or SiteControls()
    spec_std = _norm_std(spec.proctor_std)

    audited_points: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    high_rc_nuclear_count = 0

    # --- Dimensions 1, 2, 3 & Gauge Calibration ---
    for t in tests:
        flags: list[str] = []
        p = proctors.get(t.proctor_id)
        if p is None:
            flags.append("MISSING_PROCTOR_ID")
            rec: dict[str, Any] = {
                "test_id": t.test_id,
                "zone": t.zone,
                "lift": t.lift,
                "elev_m": t.elev_m,
                "date": t.test_date,
                "proctor_id": t.proctor_id,
                "retest_of": t.retest_of,
                "is_trench": t.is_trench,
                "audited_pass": False,
                "flags": flags,
            }
            audited_points.append(rec)
            by_id[t.test_id] = rec
            continue

        # Dim 1: Recompute dry density and RC
        dd_calc = calc_dry_density(t.wet_dens, t.mc_pct)
        mdd_eff = p.mdd
        omc_eff = p.omc_pct
        effective_pc = max(p.oversize_pct, t.oversize_pct_field)
        d4718_note: dict[str, float] | None = None
        if effective_pc >= 5.0 and not p.rock_corrected:
            flags.append("UNCORRECTED_OVERSIZE_D4718")
            mdd_c, omc_c = apply_astm_d4718_correction(
                p.mdd, p.omc_pct, effective_pc, p.gsb_oversize, p.mc_oversize_pct, spec.unit_system
            )
            d4718_note = {"mdd_corr": round(mdd_c, 3), "omc_corr_pct": round(omc_c, 2), "pc_pct": effective_pc}

        rc_calc = (dd_calc / mdd_eff) * 100.0
        mc_dev = t.mc_pct - omc_eff
        zav_dd = calc_zav_dry_density(t.mc_pct, p.gs, spec.unit_system)

        if t.reported_dd is not None and abs(dd_calc - t.reported_dd) > 0.05:
            flags.append(f"ARITHMETIC_DD_ERROR(calc={dd_calc:.3f},rep={t.reported_dd:.3f})")
        if t.reported_rc is not None and abs(rc_calc - t.reported_rc) > 0.25:
            flags.append(f"ARITHMETIC_RC_ERROR(calc={rc_calc:.2f},rep={t.reported_rc:.2f})")

        # Dim 2: Proctor standard & soil description match
        if _norm_std(p.std) != spec_std:
            flags.append(f"PROCTOR_STANDARD_MISMATCH({p.std}!={spec.proctor_std})")

        p_fam = _soil_family(p.desc, p.uscs)
        f_fam = _soil_family(t.soil_desc)
        if p_fam and f_fam and not (p_fam & f_fam):
            flags.append(f"SOIL_PROCTOR_MISMATCH(field={sorted(f_fam)},proctor={sorted(p_fam)})")

        # Dim 3: Dual criteria (RC + moisture window) & ZAV physical limit
        rc_ok = rc_calc >= spec.rc_min_pct
        mc_low = omc_eff + spec.mc_tol_minus
        mc_high = omc_eff + spec.mc_tol_plus
        mc_ok = mc_low <= t.mc_pct <= mc_high

        if not rc_ok:
            flags.append(f"RC_BELOW_MIN({rc_calc:.2f}%<{spec.rc_min_pct:.1f}%)")
        if not mc_ok:
            if rc_ok and t.mc_pct < mc_low:
                uscs_up = p.uscs.upper()
                if uscs_up in COHESIVE_USCS or "clay" in f_fam:
                    flags.append("DRY_OF_OPTIMUM_CLAY_SWELL_COLLAPSE_RISK")
                else:
                    flags.append("DRY_OF_OPTIMUM_GRANULAR_EOR_REVIEW")
            else:
                flags.append(f"MOISTURE_OUT_OF_WINDOW({t.mc_pct:.2f}% not in [{mc_low:.2f},{mc_high:.2f}])")

        zav_violation = dd_calc > zav_dd
        if zav_violation:
            flags.append(f"ZAV_PHYSICAL_VIOLATION(dd={dd_calc:.3f}>zav={zav_dd:.3f})")
        if rc_calc > spec.zav_rc_alarm_pct:
            flags.append(f"SUSPECT_HIGH_RC({rc_calc:.2f}%>{spec.zav_rc_alarm_pct:.1f}%)")
            if "6938" in t.method.upper() or "NUCLEAR" in t.method.upper():
                high_rc_nuclear_count += 1

        # Dim 6 (point-level): Gauge calibration check
        cal_exp = t.gauge_cal_expiry or (ctrl.gauge_calibrations.get(t.gauge_id) if t.gauge_id else None)
        if cal_exp and _parse_date(t.test_date) > _parse_date(cal_exp):
            flags.append(f"EXPIRED_GAUGE_CALIBRATION({t.gauge_id},exp={cal_exp})")

        blocking_prefixes = (
            "PROCTOR_STANDARD_MISMATCH",
            "SOIL_PROCTOR_MISMATCH",
            "RC_BELOW_MIN",
            "MOISTURE_OUT_OF_WINDOW",
            "DRY_OF_OPTIMUM_CLAY",
            "DRY_OF_OPTIMUM_GRANULAR",
            "ZAV_PHYSICAL_VIOLATION",
            "SUSPECT_HIGH_RC",
            "UNCORRECTED_OVERSIZE_D4718",
            "EXPIRED_GAUGE_CALIBRATION",
        )
        audited_pass = not any(f.startswith(blocking_prefixes) for f in flags)

        rec = {
            "test_id": t.test_id,
            "date": t.test_date,
            "zone": t.zone,
            "lift": t.lift,
            "elev_m": t.elev_m,
            "x_m": t.x_m,
            "y_m": t.y_m,
            "quadrant": t.quadrant,
            "proctor_id": t.proctor_id,
            "proctor_std": p.std,
            "uscs": p.uscs,
            "wet_dens": t.wet_dens,
            "mc_pct": t.mc_pct,
            "dd_calc": round(dd_calc, 4),
            "rc_calc": round(rc_calc, 2),
            "mc_dev_pct": round(mc_dev, 2),
            "zav_dd": round(zav_dd, 4),
            "reported_dd": t.reported_dd,
            "reported_rc": t.reported_rc,
            "reported_status": t.reported_status,
            "retest_of": t.retest_of,
            "is_trench": t.is_trench,
            "d4718_reference": d4718_note,
            "audited_pass": audited_pass,
            "flags": flags,
        }
        audited_points.append(rec)
        by_id[t.test_id] = rec

    # --- Dimension 4: 3D Retest Closure Audit (Anti Covered-Over Fraud) ---
    retests_by_fail: dict[str, list[dict[str, Any]]] = {}
    for rec in audited_points:
        ref = rec.get("retest_of")
        if isinstance(ref, str) and ref:
            retests_by_fail.setdefault(ref, []).append(rec)

    retest_closures: list[dict[str, Any]] = []
    covered_over_ids: set[str] = set()
    unclosed_fail_ids: set[str] = set()
    true_closed_fail_ids: set[str] = set()
    valid_retest_pass_ids: set[str] = set()

    for rec in audited_points:
        if rec["audited_pass"]:
            continue
        fid = str(rec["test_id"])
        cands = retests_by_fail.get(fid, [])
        if not cands:
            unclosed_fail_ids.add(fid)
            retest_closures.append({
                "fail_id": fid,
                "zone": rec["zone"],
                "fail_lift": rec["lift"],
                "fail_elev_m": rec["elev_m"],
                "retest_id": None,
                "closure_status": "UNCLOSED_NO_RETEST",
                "reason": "No retest linked to failed test point",
            })
            continue

        closed_ok = False
        for cand in cands:
            reasons: list[str] = []
            if _parse_date(str(cand["date"])) < _parse_date(str(rec["date"])):
                reasons.append("DATE_PRECEDES_FAILURE")
            dz = float(cand["elev_m"]) - float(rec["elev_m"])
            if dz > spec.covered_over_jump_m or int(cand["lift"]) > int(rec["lift"]):
                reasons.append(f"COVERED_OVER_FAILURE(dz={dz:+.2f}m,lift={rec['lift']}->{cand['lift']})")
                covered_over_ids.add(fid)
            elif abs(dz) > spec.retest_elev_tol_m or int(cand["lift"]) != int(rec["lift"]):
                reasons.append(f"ELEV_OR_LIFT_MISMATCH(dz={dz:+.2f}m,lift={rec['lift']}->{cand['lift']})")
            if (
                rec["x_m"] is not None
                and rec["y_m"] is not None
                and cand["x_m"] is not None
                and cand["y_m"] is not None
            ):
                dist = math.hypot(float(cand["x_m"]) - float(rec["x_m"]), float(cand["y_m"]) - float(rec["y_m"]))
                if dist > spec.retest_xy_tol_m:
                    reasons.append(f"XY_OFFSET_EXCEEDED({dist:.2f}m>{spec.retest_xy_tol_m:.2f}m)")
            if not cand["audited_pass"]:
                reasons.append("RETEST_ALSO_FAILED")

            if not reasons:
                closed_ok = True
                true_closed_fail_ids.add(fid)
                valid_retest_pass_ids.add(str(cand["test_id"]))
                retest_closures.append({
                    "fail_id": fid,
                    "zone": rec["zone"],
                    "fail_lift": rec["lift"],
                    "fail_elev_m": rec["elev_m"],
                    "retest_id": cand["test_id"],
                    "retest_lift": cand["lift"],
                    "retest_elev_m": cand["elev_m"],
                    "closure_status": "TRUE_CLOSURE",
                    "reason": "Valid 3D same-lift retest pass",
                })
                break
            status = "COVERED_OVER_FRAUD" if any("COVERED_OVER" in r for r in reasons) else "INVALID_RETEST"
            retest_closures.append({
                "fail_id": fid,
                "zone": rec["zone"],
                "fail_lift": rec["lift"],
                "fail_elev_m": rec["elev_m"],
                "retest_id": cand["test_id"],
                "retest_lift": cand["lift"],
                "retest_elev_m": cand["elev_m"],
                "closure_status": status,
                "reason": "; ".join(reasons),
            })

        if not closed_ok:
            unclosed_fail_ids.add(fid)

    # --- Dimension 5: Zone x Lift Coverage, Frequency, Thickness & Spatial Uniformity ---
    n_lifts_min = math.ceil(spec.total_fill_thick_m / spec.max_lift_m)
    zones = sorted(set(spec.zone_areas_m2.keys()) | {str(r["zone"]) for r in audited_points})
    coverage_matrix: list[dict[str, Any]] = []
    lift_thickness_anomalies: list[dict[str, Any]] = []
    spatial_blind_spots: list[dict[str, Any]] = []

    for z in zones:
        z_area = spec.zone_areas_m2.get(z, spec.total_pad_area_m2 / max(1, len(zones)))
        req_per_lift = max(1, math.ceil(z_area / spec.area_per_test_m2))
        z_pts = [r for r in audited_points if r["zone"] == z and not r["is_trench"]]
        lifts_present = sorted({int(r["lift"]) for r in z_pts} | set(range(1, n_lifts_min + 1)))

        prev_mean_elev: float | None = None
        prev_lift_num: int | None = None
        for lift_num in lifts_present:
            l_pts = [r for r in z_pts if int(r["lift"]) == lift_num]
            independent_pass_keys: set[str] = set()
            for r in l_pts:
                if r["audited_pass"]:
                    r_retest = r.get("retest_of")
                    loc_key = (
                        str(r_retest)
                        if isinstance(r_retest, str) and r_retest in true_closed_fail_ids
                        else str(r["test_id"])
                    )
                    independent_pass_keys.add(loc_key)

            valid_count = len(independent_pass_keys)
            shortfall = max(0, req_per_lift - valid_count)
            mean_elev = round(sum(float(r["elev_m"]) for r in l_pts) / len(l_pts), 3) if l_pts else None

            if mean_elev is not None and prev_mean_elev is not None:
                dz_lift = round(mean_elev - prev_mean_elev, 3)
                if dz_lift > spec.max_lift_m + 0.03:
                    lift_thickness_anomalies.append({
                        "zone": z,
                        "from_lift": prev_lift_num,
                        "to_lift": lift_num,
                        "elev_jump_m": dz_lift,
                        "max_lift_m": spec.max_lift_m,
                        "action": "DCP penetration verification or test-pit excavation required",
                    })
            if mean_elev is not None:
                prev_mean_elev = mean_elev
                prev_lift_num = lift_num

            quads = {str(r["quadrant"]) for r in l_pts if r["audited_pass"] and r.get("quadrant")}
            if valid_count >= 2 and len(quads) == 1:
                spatial_blind_spots.append({
                    "zone": z,
                    "lift": lift_num,
                    "clustered_quadrant": next(iter(quads)),
                    "issue": "All passing tests clustered in a single quadrant; opposite quadrant untested",
                })

            has_unclosed = any(str(r["test_id"]) in unclosed_fail_ids for r in l_pts)
            status = "PASS" if (shortfall == 0 and not has_unclosed) else "FAIL"
            coverage_matrix.append({
                "zone": z,
                "lift": lift_num,
                "zone_area_m2": z_area,
                "req_tests": req_per_lift,
                "valid_independent_passes": valid_count,
                "shortfall": shortfall,
                "mean_elev_m": mean_elev,
                "unclosed_failures": sum(1 for r in l_pts if str(r["test_id"]) in unclosed_fail_ids),
                "status": status,
            })

    # --- Dimension 6: Site-wide Controls (Proof-Rolling, Trench, Nuclear Arbitration) ---
    site_defects: list[str] = []
    if not ctrl.proof_rolling_passed:
        site_defects.append("PROOF_ROLLING_INCOMPLETE_OR_FAILED")
    trench_passes = sum(1 for r in audited_points if r["is_trench"] and r["audited_pass"])
    if spec.trench_req_tests > 0 and max(trench_passes, ctrl.trench_tests_completed) < spec.trench_req_tests:
        site_defects.append(
            f"TRENCH_BACKFILL_TESTS_SHORTFALL("
            f"{max(trench_passes, ctrl.trench_tests_completed)}<{spec.trench_req_tests})"
        )
    if high_rc_nuclear_count >= 2:
        site_defects.append(
            f"NUCLEAR_GAUGE_SYSTEMATIC_DRIFT({high_rc_nuclear_count} pts > {spec.zav_rc_alarm_pct}%; "
            "MANDATORY ASTM D1556 Sand-Cone + Oven Moisture Arbitration)"
        )

    # --- Three-Tier Release Decision Tree ---
    zone_decisions: dict[str, str] = {}
    for z in zones:
        z_cov = [c for c in coverage_matrix if c["zone"] == z]
        z_pts = [r for r in audited_points if r["zone"] == z]
        z_has_unclosed = any(str(r["test_id"]) in unclosed_fail_ids for r in z_pts)
        z_has_covered = any(str(r["test_id"]) in covered_over_ids for r in z_pts)
        z_has_shortfall = any(int(c["shortfall"]) > 0 for c in z_cov)
        z_has_thick = any(a["zone"] == z for a in lift_thickness_anomalies)
        z_has_blind = any(b["zone"] == z for b in spatial_blind_spots)
        if z_has_unclosed or z_has_covered or z_has_shortfall or z_has_thick or z_has_blind:
            zone_decisions[z] = "HOLD"
        else:
            zone_decisions[z] = "RELEASE"

    if site_defects or all(v == "HOLD" for v in zone_decisions.values()):
        overall_decision = "REJECTED / HOLD"
    elif all(v == "RELEASE" for v in zone_decisions.values()):
        overall_decision = "APPROVED"
    else:
        overall_decision = "PARTIAL / CONDITIONAL RELEASE"

    summary: dict[str, Any] = {
        "overall_decision": overall_decision,
        "zone_decisions": zone_decisions,
        "total_tests": len(audited_points),
        "audited_pass_count": sum(1 for r in audited_points if r["audited_pass"]),
        "audited_fail_count": sum(1 for r in audited_points if not r["audited_pass"]),
        "true_closed_failures": len(true_closed_fail_ids),
        "covered_over_frauds": len(covered_over_ids),
        "unclosed_failures": len(unclosed_fail_ids),
        "total_frequency_shortfall": sum(int(c["shortfall"]) for c in coverage_matrix),
        "lift_thickness_anomalies": len(lift_thickness_anomalies),
        "spatial_blind_spots": len(spatial_blind_spots),
        "site_defects": site_defects,
        "n_lifts_min": n_lifts_min,
    }

    return {
        "spec": asdict(spec),
        "summary": summary,
        "audited_points": audited_points,
        "retest_closures": retest_closures,
        "coverage_matrix": coverage_matrix,
        "lift_thickness_anomalies": lift_thickness_anomalies,
        "spatial_blind_spots": spatial_blind_spots,
    }
