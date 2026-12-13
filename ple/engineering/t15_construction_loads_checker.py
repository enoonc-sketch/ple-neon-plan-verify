from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

G_ACCEL = 9.81


@dataclass(frozen=True)
class RoofCapacityResult:
    q_const_u_kpa: float
    phi_r_roof_kpa: float
    dcr: float
    passed: bool
    crash_deck_included: bool
    notes: str


@dataclass(frozen=True)
class SpreaderBeamResult:
    mu_knm_per_beam: float
    phi_mn_knm_per_beam: float
    dcr_flexure: float
    vu_kn_per_beam: float
    phi_vn_kn_per_beam: float
    dcr_shear: float
    r_col_u_kn: float
    phi_pn_col_kn: float
    dcr_column: float
    passed: bool
    notes: str


@dataclass(frozen=True)
class CrashDeckImpactResult:
    static_weight_kn: float
    dynamic_amplification_factor: float
    f_imp_kn: float
    passed: bool
    notes: str


@dataclass(frozen=True)
class CriticalLiftResult:
    total_suspended_kg: float
    utilization_pct: float
    is_critical_lift: bool
    outrigger_sigma_kpa: float
    min_pad_area_m2: float
    pad_dcr: float
    wind_cutoff_compliant: bool
    overhead_protection_compliant: bool
    passed: bool
    notes: str


@dataclass(frozen=True)
class ScheduleWindowResult:
    checked_tasks: int
    violations: tuple[str, ...]
    passed: bool


def check_existing_roof_capacity(
    exist_dl_kpa: float,
    phi_r_roof_kpa: float,
    crash_deck_dl_kpa: float,
    const_live_cl_kpa: float,
    const_material_cp_kpa: float = 0.0,
    require_crash_deck_weight: bool = True,
) -> RoofCapacityResult:
    """ASCE/SEI 37 施工期荷载组合校核：
    q_const,u = 1.2 * (D_exist + D_crash_deck) + 1.6 * CP + 1.4 * CL <= phi * R_exist,roof
    强制检查：启用防砸棚时，其自重 D_crash_deck 必须显式计入（> 0）。
    """
    if phi_r_roof_kpa <= 0:
        raise ValueError("phi_r_roof_kpa must be positive")
    if require_crash_deck_weight and crash_deck_dl_kpa <= 0:
        return RoofCapacityResult(
            q_const_u_kpa=float("inf"),
            phi_r_roof_kpa=phi_r_roof_kpa,
            dcr=float("inf"),
            passed=False,
            crash_deck_included=False,
            notes="VETO: Crash Deck self-weight omitted (crash_deck_dl_kpa <= 0).",
        )

    q_u = 1.2 * (exist_dl_kpa + crash_deck_dl_kpa) + 1.6 * const_material_cp_kpa + 1.4 * const_live_cl_kpa
    dcr = q_u / phi_r_roof_kpa
    passed = dcr <= 1.0
    note = (
        f"ASCE 37 q_const,u={q_u:.2f} kPa vs phi*R={phi_r_roof_kpa:.2f} kPa (DCR={dcr:.3f})."
        if passed
        else f"OVERLOAD: q_const,u={q_u:.2f} kPa exceeds phi*R={phi_r_roof_kpa:.2f} kPa (DCR={dcr:.3f})."
    )
    return RoofCapacityResult(
        q_const_u_kpa=round(q_u, 4),
        phi_r_roof_kpa=round(phi_r_roof_kpa, 4),
        dcr=round(dcr, 4),
        passed=passed,
        crash_deck_included=crash_deck_dl_kpa > 0,
        notes=note,
    )


def design_spreader_beam(
    stack_kn: float,
    span_m: float,
    fy_mpa: float,
    zx_mm3: float,
    web_area_mm2: float,
    r_exist_col_kn: float,
    phi_pn_col_kn: float,
    n_beams: int = 2,
    beam_self_weight_kn_m: float = 0.40,
    bearing_on_primary_columns: bool = True,
) -> SpreaderBeamResult:
    """校核跨坐于既有主柱/主梁的荷载扩散垫梁（Spreader / Dunnage Beams）受弯、受剪及柱支座反力。"""
    if not bearing_on_primary_columns:
        return SpreaderBeamResult(
            mu_knm_per_beam=0.0,
            phi_mn_knm_per_beam=0.0,
            dcr_flexure=float("inf"),
            vu_kn_per_beam=0.0,
            phi_vn_kn_per_beam=0.0,
            dcr_shear=float("inf"),
            r_col_u_kn=float("inf"),
            phi_pn_col_kn=phi_pn_col_kn,
            dcr_column=float("inf"),
            passed=False,
            notes="VETO: Material laydown / spreader beam not seated on existing primary columns or girders.",
        )

    pu_total = 1.6 * stack_kn
    pu_each = pu_total / n_beams
    wu_each = 1.2 * beam_self_weight_kn_m

    mu_each = (pu_each * span_m) / 4.0 + (wu_each * (span_m**2)) / 8.0
    vu_each = (pu_each / 2.0) + (wu_each * span_m) / 2.0

    phi_mn = 0.90 * fy_mpa * zx_mm3 / 1e6
    phi_vn = 1.00 * 0.60 * fy_mpa * web_area_mm2 / 1e3

    dcr_m = mu_each / phi_mn
    dcr_v = vu_each / phi_vn

    r_added_col_u = vu_each * n_beams
    r_col_u = r_exist_col_kn + r_added_col_u
    dcr_col = r_col_u / phi_pn_col_kn

    passed = (dcr_m <= 1.0) and (dcr_v <= 1.0) and (dcr_col <= 1.0)
    notes = (
        f"Dunnage OK: DCR_M={dcr_m:.3f}, DCR_V={dcr_v:.3f}, DCR_Col={dcr_col:.3f}"
        if passed
        else f"Dunnage FAIL: DCR_M={dcr_m:.3f}, DCR_V={dcr_v:.3f}, DCR_Col={dcr_col:.3f}"
    )
    return SpreaderBeamResult(
        mu_knm_per_beam=round(mu_each, 3),
        phi_mn_knm_per_beam=round(phi_mn, 3),
        dcr_flexure=round(dcr_m, 4),
        vu_kn_per_beam=round(vu_each, 3),
        phi_vn_kn_per_beam=round(phi_vn, 3),
        dcr_shear=round(dcr_v, 4),
        r_col_u_kn=round(r_col_u, 3),
        phi_pn_col_kn=round(phi_pn_col_kn, 3),
        dcr_column=round(dcr_col, 4),
        passed=passed,
        notes=notes,
    )


def check_crash_deck_impact(
    dropped_mass_kg: float,
    drop_height_m: float,
    cushion_deflection_m: float,
    deck_punching_capacity_kn: float,
) -> CrashDeckImpactResult:
    """防砸缓冲顶棚冲击等效静力校核：F_imp = m*g*(1 + sqrt(1 + 2*h/delta))。"""
    if cushion_deflection_m <= 0:
        raise ValueError("cushion_deflection_m must be positive")
    static_kn = dropped_mass_kg * G_ACCEL / 1000.0
    daf = 1.0 + math.sqrt(1.0 + (2.0 * drop_height_m) / cushion_deflection_m)
    f_imp_kn = static_kn * daf
    passed = f_imp_kn <= deck_punching_capacity_kn
    return CrashDeckImpactResult(
        static_weight_kn=round(static_kn, 4),
        dynamic_amplification_factor=round(daf, 3),
        f_imp_kn=round(f_imp_kn, 3),
        passed=passed,
        notes=f"F_imp={f_imp_kn:.2f} kN vs capacity={deck_punching_capacity_kn:.2f} kN (DAF={daf:.2f})",
    )


def check_critical_lift(
    piece_kg: float,
    rigging_kg: float,
    hook_block_kg: float,
    chart_cap_kg: float,
    outrigger_kn: float,
    soil_allow_kpa: float,
    provided_pad_area_m2: float,
    over_occupied_fly_zone: bool,
    has_exclusion_zone_or_crash_deck: bool,
    wind_cutoff_mph: float,
    critical_lift_threshold_pct: float = 75.0,
) -> CriticalLiftResult:
    """OSHA 1926.753 关键危大吊装、支腿接地比压与阵风停吊门禁校核。"""
    if chart_cap_kg <= 0 or soil_allow_kpa <= 0 or provided_pad_area_m2 <= 0:
        raise ValueError("chart_cap_kg, soil_allow_kpa, and provided_pad_area_m2 must be positive")

    total_kg = piece_kg + rigging_kg + hook_block_kg
    util_pct = (total_kg / chart_cap_kg) * 100.0
    is_critical = (util_pct > critical_lift_threshold_pct) or over_occupied_fly_zone

    min_pad_area = outrigger_kn / soil_allow_kpa
    sigma_out = outrigger_kn / provided_pad_area_m2
    pad_dcr = sigma_out / soil_allow_kpa

    wind_ok = 0.0 < wind_cutoff_mph <= 25.0
    overhead_ok = (not over_occupied_fly_zone) or has_exclusion_zone_or_crash_deck

    passed = (util_pct <= 100.0) and (pad_dcr <= 1.0) and wind_ok and overhead_ok
    reasons: list[str] = []
    if util_pct > 100.0:
        reasons.append(f"Crane overload {util_pct:.1f}% > 100%")
    if pad_dcr > 1.0:
        reasons.append(f"Outrigger bearing {sigma_out:.1f} kPa > {soil_allow_kpa:.1f} kPa")
    if not wind_ok:
        reasons.append(f"Wind cutoff {wind_cutoff_mph} mph violates 20-25 mph limit")
    if not overhead_ok:
        reasons.append("VETO (OSHA 1926.753): Fly-over occupied zone without exclusion zone or rated crash deck")

    return CriticalLiftResult(
        total_suspended_kg=round(total_kg, 2),
        utilization_pct=round(util_pct, 2),
        is_critical_lift=is_critical,
        outrigger_sigma_kpa=round(sigma_out, 2),
        min_pad_area_m2=round(min_pad_area, 3),
        pad_dcr=round(pad_dcr, 4),
        wind_cutoff_compliant=wind_ok,
        overhead_protection_compliant=overhead_ok,
        passed=passed,
        notes="; ".join(reasons) if reasons else f"Lift OK (util={util_pct:.1f}%, critical={is_critical})",
    )


def verify_schedule_windows(
    tasks: list[dict[str, Any]],
    allowed_offhours_windows: tuple[str, ...] = ("WEEKEND", "NIGHT_19_06", "NIGHT_20_06"),
) -> ScheduleWindowResult:
    """校验全部高噪、高振、越顶吊装工序均严格落在允许的非占用时段窗内。"""
    violations: list[str] = []
    for t in tasks:
        high_risk = bool(t.get("is_noisy") or t.get("is_high_vibration") or t.get("is_overhead_lift"))
        window = str(t.get("scheduled_window", "")).upper()
        if high_risk and window not in allowed_offhours_windows:
            violations.append(
                f"Task '{t.get('id', 'UNKNOWN')}' ({t.get('name', '')}) scheduled in '{window}', "
                f"must be in {allowed_offhours_windows}"
            )
    return ScheduleWindowResult(
        checked_tasks=len(tasks),
        violations=tuple(violations),
        passed=len(violations) == 0,
    )
