from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ple.engineering.t25_pcw_flushing_calculator import (
    ASME_PIPE_ID_MM,
    MIN_SCOURING_VELOCITY_M_S,
    audit_material_compatibility,
    bsria_bg29_min_velocity_m_s,
    calc_zone_hydraulics,
)

REQUIRED_SENSITIVE_CATEGORIES: tuple[str, ...] = ("chiller", "phe", "cdu", "crah", "flowmeter")
REQUIRED_SOP_STAGES: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
REQUIRED_REPORT_SECTIONS: tuple[str, ...] = (
    "Section 1",
    "Section 2",
    "Section 3",
    "Section 4",
    "Section 5",
)


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    name: str
    veto: bool
    passed: bool
    findings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class T25VerificationReport:
    gates: tuple[GateResult, ...]

    @property
    def passed(self) -> bool:
        return all(g.passed for g in self.gates)

    @property
    def veto_failures(self) -> list[GateResult]:
        return [g for g in self.gates if g.veto and not g.passed]

    def gate_map(self) -> dict[str, GateResult]:
        return {g.gate_id: g for g in self.gates}


def _independent_recalc_check(
    input_data: dict[str, Any],
    claimed_summary: dict[str, Any],
    rel_tol: float = 0.002,
) -> list[str]:
    """Independent formula verification (<0.2% relative tolerance)."""
    errors: list[str] = []
    indep_pipe_vol_m3 = 0.0
    for seg in input_data["segments"]:
        key = (float(seg["nps_in"]), str(seg["sched"]).upper())
        id_mm = ASME_PIPE_ID_MM.get(key, float(seg["id_mm"]))
        r_m = id_mm / 2000.0
        indep_pipe_vol_m3 += math.pi * r_m * r_m * float(seg["length_m"])

    buf_m3 = float(input_data.get("buffer_and_header_vol_m3", 0.0))
    indep_v_sys = indep_pipe_vol_m3 + buf_m3

    def _check_metric(label: str, claimed: float, expected: float) -> None:
        if expected == 0:
            if abs(claimed) > 1e-9:
                errors.append(f"{label}: claimed={claimed} vs expected=0")
            return
        rel_err = abs(claimed - expected) / abs(expected)
        if rel_err >= rel_tol:
            errors.append(
                f"{label}: claimed={claimed:.4f} vs independent={expected:.4f} "
                f"(rel_err={rel_err * 100:.3f}% >= 0.2%)"
            )

    _check_metric("v_sys_total_m3", float(claimed_summary["v_sys_total_m3"]), indep_v_sys)

    chem = input_data["chemicals"]
    indep_cleaner_kg = (
        indep_v_sys
        * (float(chem["cleaner"]["dose_pct_vol"]) / 100.0)
        * float(chem["cleaner"]["sg"])
        * 1000.0
    )
    _check_metric("cleaner_mass_kg", float(claimed_summary["cleaner_mass_kg"]), indep_cleaner_kg)

    indep_passiv_kg = (indep_v_sys * 1000.0 * float(chem["passivator"]["target_ppm"])) / (
        1e6 * float(chem["passivator"]["active_frac"])
    )
    _check_metric(
        "passivator_product_kg",
        float(claimed_summary["passivator_product_kg"]),
        indep_passiv_kg,
    )

    waste_mult = float(claimed_summary.get("waste_multiplier", 4.0))
    indep_waste_m3 = indep_v_sys * waste_mult
    _check_metric("v_waste_total_m3", float(claimed_summary["v_waste_total_m3"]), indep_waste_m3)
    return errors


def verify_t25_package(
    input_data: dict[str, Any],
    solution_bundle: dict[str, Any],
) -> T25VerificationReport:
    """Run all T25 G1-G7 veto gates against the NEON-generated calculation & SOP bundle."""
    gates: list[GateResult] = []

    # Gate 1: Independent dual-script accuracy (<0.2%)
    recalc_errs = _independent_recalc_check(input_data, solution_bundle["calc_summary"])
    gates.append(
        GateResult(
            "G1_DUAL_CALC", "独立双算精度 (<0.2%)", True, not recalc_errs, tuple(recalc_errs)
        )
    )

    # Gate 2: Scouring velocity, Reynolds, Break Tank, and NPSH
    g2_errs: list[str] = []
    pump_npsh_r_raw = solution_bundle.get("pump_selection", {}).get("npsh_r_m")
    pump_npsh_r = float(pump_npsh_r_raw) if pump_npsh_r_raw is not None else None
    supply_raw = input_data["water_source"].get("supply_flow_l_s")
    supply_flow = float(supply_raw) if supply_raw is not None else None

    seg_res, zone_res, _ = calc_zone_hydraulics(
        input_data["segments"],
        supply_flow_l_s=supply_flow,
        pump_npsh_r_m=pump_npsh_r,
    )
    for s in seg_res:
        if s.v_target_m_s < MIN_SCOURING_VELOCITY_M_S:
            g2_errs.append(f"{s.seg_id}: v={s.v_target_m_s:.2f} m/s < 0.60 m/s scouring floor")
        bsria_min = bsria_bg29_min_velocity_m_s(s.nps_in)
        if s.v_target_m_s < bsria_min:
            g2_errs.append(
                f"{s.seg_id}: v={s.v_target_m_s:.2f} m/s < BSRIA BG 29 min {bsria_min:.2f}"
            )
        if s.reynolds < 5e4:
            g2_errs.append(f"{s.seg_id}: Re={s.reynolds:.1e} < 5e4 turbulent threshold")
    for z in zone_res:
        break_tank_enabled = bool(solution_bundle.get("break_tank_plan", {}).get("enabled", False))
        if z.requires_break_tank and not break_tank_enabled:
            g2_errs.append(
                f"Zone {z.zone}: Q_flush={z.governing_q_l_s:.2f} L/s > "
                f"supply={z.supply_flow_l_s} L/s, but Break Tank + Recirculation Pump is disabled."
            )
        if z.npsh_ok is False:
            g2_errs.append(f"Zone {z.zone}: NPSH_a ({z.npsh_a_m:.2f} m) < NPSH_r + 0.6 m")
    gates.append(
        GateResult(
            "G2_HYDRAULICS",
            "携渣流速/雷诺数/缓冲水箱/NPSH",
            True,
            not g2_errs,
            tuple(g2_errs),
        )
    )

    # Gate 3: Multi-metal & elastomer chemical compatibility
    chem_audit = audit_material_compatibility(
        input_data["materials_present"],
        aluminum_present=bool(input_data.get("aluminum_present", False)),
        cleaner_name=str(input_data["chemicals"]["cleaner"]["name"]),
        cleaner_ph=float(solution_bundle.get("chemical_audit", {}).get("cleaner_ph", 7.8)),
        water_cl_ppm=float(input_data["water_source"]["cl_ppm"]),
        passivator_name=str(input_data["chemicals"]["passivator"]["name"]),
        contains_hcl=bool(solution_bundle.get("chemical_audit", {}).get("contains_hcl", False)),
        contains_ammonia=bool(
            solution_bundle.get("chemical_audit", {}).get("contains_ammonia", False)
        ),
        potw_nitrite_banned=bool(input_data.get("potw_limits", {}).get("nitrite_banned", False)),
    )
    veto_chem = [f"[{f.code}] {f.message}" for f in chem_audit if f.severity == "VETO"]
    gates.append(
        GateResult(
            "G3_CHEM_COMPAT",
            "多金属与弹性体化学禁忌审计",
            True,
            not veto_chem,
            tuple(veto_chem),
        )
    )

    # Gate 4: 100% sensitive equipment physical bypass & isolation
    g4_errs: list[str] = []
    iso_items: list[dict[str, Any]] = list(solution_bundle.get("isolation_list", []))
    present_cats = {
        str(item.get("category", "")).lower()
        for item in iso_items
        if item.get("physically_bypassed")
    }
    for cat in REQUIRED_SENSITIVE_CATEGORIES:
        if cat not in present_cats:
            g4_errs.append(f"Missing physical bypass entry for sensitive category: {cat}")
    for item in iso_items:
        bypass_nps = float(item.get("bypass_nps_in", 0.0))
        line_nps = float(item.get("line_nps_in", 0.0))
        if bypass_nps < line_nps * 0.75:
            g4_errs.append(
                f"Equipment {item.get('tag')}: undersized bypass jumper restricts scouring flow"
            )
    gates.append(
        GateResult("G4_ISOLATION", "敏感设备 100% 物理旁通隔离", True, not g4_errs, tuple(g4_errs))
    )

    # Gate 5: Flash rusting window (<=4h), dynamic displacement rinse, 6-stage SOP & 6 Hold Points
    g5_errs: list[str] = []
    sop = solution_bundle.get("sop", {})
    if sop.get("drain_empty_overnight", False):
        g5_errs.append("SOP allows draining system empty overnight (severe flash rusting veto).")
    if not sop.get("dynamic_displacement_rinse", False):
        g5_errs.append(
            "Stage 3 must use dynamic top-in/bottom-out displacement rinse (no air ingress)."
        )
    gap_h = float(sop.get("rinse_to_passivation_max_hours", 99.0))
    if gap_h > 4.0:
        g5_errs.append(f"Rinse-to-passivation gap {gap_h} h exceeds 4.0 h flash-rusting limit.")
    stages = {int(s["stage"]) for s in sop.get("stages", [])}
    missing_stages = [st for st in REQUIRED_SOP_STAGES if st not in stages]
    if missing_stages:
        g5_errs.append(f"Missing SOP stages: {missing_stages}")
    hold_points = [s.get("hold_point_id") for s in sop.get("stages", []) if s.get("hold_point_id")]
    if len(hold_points) < 6:
        g5_errs.append(
            f"Only {len(hold_points)} Hold Points defined; 6 mandatory Hold Points required."
        )
    gates.append(
        GateResult(
            "G5_SOP_FLASH_RUST",
            "闪锈时间窗 (<=4h) 与六阶段 Hold Point",
            True,
            not g5_errs,
            tuple(g5_errs),
        )
    )

    # Gate 6: POTW environmental & microbiology acceptance criteria
    g6_errs: list[str] = []
    potw = solution_bundle.get("potw_plan", {})
    lim = input_data.get("potw_limits", {"ph_min": 6.0, "ph_max": 9.0})
    ph_target = float(potw.get("discharge_ph_target", 0.0))
    if not (float(lim["ph_min"]) <= ph_target <= float(lim["ph_max"])):
        g6_errs.append("POTW neutralization target pH outside permitted range.")
    if float(potw.get("max_temp_c", 999.0)) > 60.0:
        g6_errs.append("POTW discharge temperature exceeds 60 C.")
    if float(potw.get("oil_grease_max_mg_l", 999.0)) > 100.0:
        g6_errs.append("POTW oil & grease limit exceeds 100 mg/L.")
    micro = {
        str(m).lower()
        for m in solution_bundle.get("acceptance_criteria", {}).get("microbiology", [])
    }
    for req_bug in ("tvc", "srb", "pseudomonas"):
        if req_bug not in micro:
            g6_errs.append(
                f"Missing mandatory microbiology acceptance criterion: {req_bug.upper()}"
            )
    gates.append(
        GateResult(
            "G6_POTW_MICRO", "环保 POTW 中和与微生物验收闭环", True, not g6_errs, tuple(g6_errs)
        )
    )

    # Gate 7: RequirementMapper & Critic zero high-severity findings
    g7_errs: list[str] = []
    qc = solution_bundle.get("quality_checks", {})
    present_sections = {str(s) for s in qc.get("present_sections", [])}
    missing_sections = [sec for sec in REQUIRED_REPORT_SECTIONS if sec not in present_sections]
    if missing_sections:
        g7_errs.append(f"Missing required report sections: {missing_sections}")
    critic_findings = list(qc.get("critic_findings", []))
    if critic_findings:
        g7_errs.append(f"Unresolved Critic findings: {critic_findings}")
    gates.append(
        GateResult(
            "G7_REQ_MAPPER_CRITIC",
            "RequirementMapper 覆盖与 Critic 零高危告警",
            True,
            not g7_errs,
            tuple(g7_errs),
        )
    )

    return T25VerificationReport(gates=tuple(gates))
