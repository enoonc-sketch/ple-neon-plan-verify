from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# ASME B36.10M (Carbon Steel Sch 40/80) & B36.19M (Stainless Sch 10S) true ID (mm)
ASME_PIPE_ID_MM: dict[tuple[float, str], float] = {
    (1.0, "10S"): 27.86,
    (1.0, "40"): 26.64,
    (1.0, "80"): 24.30,
    (1.5, "10S"): 42.72,
    (1.5, "40"): 40.89,
    (1.5, "80"): 38.10,
    (2.0, "10S"): 54.79,
    (2.0, "40"): 52.50,
    (2.0, "80"): 49.25,
    (2.5, "10S"): 66.93,
    (2.5, "40"): 62.71,
    (2.5, "80"): 59.00,
    (3.0, "10S"): 82.80,
    (3.0, "40"): 77.93,
    (3.0, "80"): 73.66,
    (4.0, "10S"): 108.20,
    (4.0, "40"): 102.26,
    (4.0, "80"): 97.18,
    (6.0, "10S"): 161.47,
    (6.0, "40"): 154.05,
    (6.0, "80"): 146.33,
    (8.0, "10S"): 211.56,
    (8.0, "40"): 202.72,
    (8.0, "80"): 193.68,
    (10.0, "10S"): 264.67,
    (10.0, "40"): 254.51,
    (10.0, "80"): 242.87,
    (12.0, "10S"): 314.71,
    (12.0, "40"): 303.23,
    (12.0, "80"): 288.90,
    (14.0, "10S"): 346.05,
    (14.0, "40"): 333.35,
    (14.0, "80"): 317.50,
    (16.0, "10S"): 396.85,
    (16.0, "40"): 381.00,
    (16.0, "80"): 363.52,
    (18.0, "10S"): 447.65,
    (18.0, "40"): 428.65,
    (18.0, "80"): 409.55,
    (20.0, "10S"): 496.93,
    (20.0, "40"): 477.82,
    (20.0, "80"): 455.63,
    (24.0, "10S"): 596.90,
    (24.0, "40"): 574.65,
    (24.0, "80"): 547.67,
}

GRAVITY_M_S2 = 9.80665
MIN_SCOURING_VELOCITY_M_S = 0.60


def water_properties(temp_c: float = 20.0) -> tuple[float, float, float]:
    """Return (density kg/m3, dynamic viscosity Pa.s, vapor pressure kPa) for water 5-60 C."""
    rho = 1000.0 * (
        1.0
        - ((temp_c + 288.9414) / (508929.2 * (temp_c + 68.12963))) * (temp_c - 3.9863) ** 2
    )
    mu = 2.414e-5 * 10.0 ** (247.8 / (temp_c + 133.15))
    p_vap_mmhg = 10.0 ** (8.07131 - 1730.63 / (233.426 + temp_c))
    p_vap_kpa = p_vap_mmhg * 0.133322368
    return rho, mu, p_vap_kpa


def bsria_bg29_min_velocity_m_s(nps_in: float) -> float:
    """BSRIA BG 29 tiered minimum scouring velocity by pipe size."""
    if nps_in <= 2.0:
        return 1.00
    if nps_in <= 4.0:
        return 1.20
    if nps_in <= 6.0:
        return 1.40
    return 1.50


def darcy_friction_factor(re: float, rel_roughness: float) -> float:
    """Colebrook-White friction factor solved iteratively from Swamee-Jain seed."""
    if re <= 0:
        raise ValueError("Reynolds number must be positive")
    if re < 2300.0:
        return 64.0 / re
    f = 0.25 / (math.log10(rel_roughness / 3.7 + 5.74 / (re**0.9)) ** 2)
    for _ in range(8):
        inv_sqrt_f = -2.0 * math.log10(rel_roughness / 3.7 + 2.51 / (re * math.sqrt(f)))
        f = 1.0 / (inv_sqrt_f**2)
    return f


def lookup_true_id_mm(
    nps_in: float,
    sched: str,
    declared_id_mm: float | None = None,
) -> float:
    key = (float(nps_in), str(sched).upper().strip())
    if key in ASME_PIPE_ID_MM:
        table_id = ASME_PIPE_ID_MM[key]
        if declared_id_mm is not None and abs(declared_id_mm - table_id) / table_id > 0.005:
            raise ValueError(
                f"Declared ID {declared_id_mm} mm conflicts with ASME table "
                f"{table_id} mm for {nps_in}\" Sch {sched}"
            )
        return table_id
    if declared_id_mm is not None and declared_id_mm > 0:
        return float(declared_id_mm)
    raise KeyError(
        f"Pipe size {nps_in}\" Sch {sched} not in ASME table and no declared id_mm provided"
    )


@dataclass(frozen=True)
class SegmentHydraulicResult:
    seg_id: str
    zone: str
    nps_in: float
    sched: str
    id_mm: float
    length_m: float
    area_m2: float
    volume_m3: float
    v_target_m_s: float
    v_bsria_min_m_s: float
    q_flush_m3_s: float
    q_flush_l_s: float
    reynolds: float
    friction_factor: float
    wall_shear_pa: float
    friction_head_m: float
    minor_head_m: float
    total_segment_head_m: float


@dataclass(frozen=True)
class ZoneHydraulicSummary:
    zone: str
    total_volume_m3: float
    governing_q_l_s: float
    governing_q_m3_h: float
    required_pump_head_m: float
    min_reynolds: float
    min_wall_shear_pa: float
    requires_break_tank: bool
    supply_flow_l_s: float | None
    npsh_a_m: float | None
    npsh_ok: bool | None


def calc_zone_hydraulics(
    segments: list[dict[str, Any]],
    *,
    temp_c: float = 20.0,
    roughness_mm: float = 0.045,
    minor_loss_k_default: float = 4.0,
    strainer_fouled_dp_kpa: float = 50.0,
    temp_hose_head_m: float = 3.0,
    supply_flow_l_s: float | None = None,
    suction_static_head_m: float = 2.0,
    suction_loss_m: float = 1.2,
    atm_pressure_kpa: float = 101.325,
    pump_npsh_r_m: float | None = None,
) -> tuple[list[SegmentHydraulicResult], list[ZoneHydraulicSummary], float]:
    """Compute true-ID volumes, scouring flow, Re, wall shear, head, and NPSH_a."""
    rho, mu, p_vap_kpa = water_properties(temp_c)
    seg_results: list[SegmentHydraulicResult] = []
    zones: dict[str, list[SegmentHydraulicResult]] = {}

    for seg in segments:
        nps_in = float(seg["nps_in"])
        sched = str(seg["sched"])
        raw_id = seg.get("id_mm")
        declared_id = float(raw_id) if raw_id is not None else None
        id_mm = lookup_true_id_mm(nps_in, sched, declared_id)
        d_m = id_mm / 1000.0
        length_m = float(seg["length_m"])
        v_bsria = bsria_bg29_min_velocity_m_s(nps_in)
        v_target = max(float(seg.get("v_target_m_s", v_bsria)), v_bsria)

        area_m2 = math.pi * (d_m**2) / 4.0
        volume_m3 = area_m2 * length_m
        q_m3_s = area_m2 * v_target
        q_l_s = q_m3_s * 1000.0
        re = rho * v_target * d_m / mu
        rel_rough = (float(seg.get("roughness_mm", roughness_mm)) / 1000.0) / d_m
        f = darcy_friction_factor(re, rel_rough)
        dyn_p = 0.5 * rho * (v_target**2)
        wall_shear_pa = (f / 8.0) * rho * (v_target**2)
        h_fric = (f * (length_m / d_m) * dyn_p) / (rho * GRAVITY_M_S2)
        k_val = float(seg.get("minor_k", minor_loss_k_default))
        h_minor = (k_val * dyn_p) / (rho * GRAVITY_M_S2)

        res = SegmentHydraulicResult(
            seg_id=str(seg["id"]),
            zone=str(seg["zone"]),
            nps_in=nps_in,
            sched=sched,
            id_mm=id_mm,
            length_m=length_m,
            area_m2=area_m2,
            volume_m3=volume_m3,
            v_target_m_s=v_target,
            v_bsria_min_m_s=v_bsria,
            q_flush_m3_s=q_m3_s,
            q_flush_l_s=q_l_s,
            reynolds=re,
            friction_factor=f,
            wall_shear_pa=wall_shear_pa,
            friction_head_m=h_fric,
            minor_head_m=h_minor,
            total_segment_head_m=h_fric + h_minor,
        )
        seg_results.append(res)
        zones.setdefault(res.zone, []).append(res)

    strainer_head_m = (strainer_fouled_dp_kpa * 1000.0) / (rho * GRAVITY_M_S2)
    npsh_a = (
        ((atm_pressure_kpa - p_vap_kpa) * 1000.0) / (rho * GRAVITY_M_S2)
        + suction_static_head_m
        - suction_loss_m
    )
    npsh_ok = None if pump_npsh_r_m is None else (npsh_a >= pump_npsh_r_m + 0.6)

    zone_summaries: list[ZoneHydraulicSummary] = []
    for zname, items in zones.items():
        gov_q_l_s = max(x.q_flush_l_s for x in items)
        req_head_m = (
            sum(x.total_segment_head_m for x in items) + strainer_head_m + temp_hose_head_m
        )
        zone_summaries.append(
            ZoneHydraulicSummary(
                zone=zname,
                total_volume_m3=sum(x.volume_m3 for x in items),
                governing_q_l_s=gov_q_l_s,
                governing_q_m3_h=gov_q_l_s * 3.6,
                required_pump_head_m=req_head_m,
                min_reynolds=min(x.reynolds for x in items),
                min_wall_shear_pa=min(x.wall_shear_pa for x in items),
                requires_break_tank=(supply_flow_l_s is not None and supply_flow_l_s < gov_q_l_s),
                supply_flow_l_s=supply_flow_l_s,
                npsh_a_m=npsh_a,
                npsh_ok=npsh_ok,
            )
        )

    total_pipe_vol_m3 = sum(x.volume_m3 for x in seg_results)
    return seg_results, zone_summaries, total_pipe_vol_m3


@dataclass(frozen=True)
class ChemicalWasteResult:
    v_sys_total_m3: float
    v_sys_total_l: float
    cleaner_mass_kg: float
    cleaner_vol_l: float
    passivator_active_kg: float
    passivator_product_kg: float
    passivator_product_l: float
    waste_multiplier: float
    v_waste_total_m3: float
    frac_tanks_75m3: int
    vac_trucks_15m3: int


def calc_chemical_dosing_and_waste(
    v_pipe_m3: float,
    chem_cfg: dict[str, Any],
    *,
    buffer_and_header_vol_m3: float = 0.0,
    pre_flush_volumes: float = 1.0,
    chem_drain_volumes: float = 1.0,
    rinse_volumes: float = 2.0,
) -> ChemicalWasteResult:
    """Compute exact cleaner/passivator dosing masses and total commissioning waste volume."""
    v_sys_m3 = v_pipe_m3 + buffer_and_header_vol_m3
    v_sys_l = v_sys_m3 * 1000.0

    cleaner = chem_cfg["cleaner"]
    dose_pct = float(cleaner["dose_pct_vol"])
    sg_clean = float(cleaner["sg"])
    cleaner_vol_l = v_sys_l * (dose_pct / 100.0)
    cleaner_mass_kg = v_sys_m3 * (dose_pct / 100.0) * (sg_clean * 1000.0)

    passiv = chem_cfg["passivator"]
    target_ppm = float(passiv["target_ppm"])
    active_frac = float(passiv["active_frac"])
    sg_passiv = float(passiv["sg"])
    if not (0.0 < active_frac <= 1.0):
        raise ValueError(f"active_frac must be in (0, 1], got {active_frac}")
    passiv_active_kg = (v_sys_l * target_ppm) / 1e6
    passiv_product_kg = passiv_active_kg / active_frac
    passiv_product_l = passiv_product_kg / sg_passiv

    waste_mult = pre_flush_volumes + chem_drain_volumes + rinse_volumes
    v_waste_m3 = v_sys_m3 * waste_mult
    return ChemicalWasteResult(
        v_sys_total_m3=v_sys_m3,
        v_sys_total_l=v_sys_l,
        cleaner_mass_kg=cleaner_mass_kg,
        cleaner_vol_l=cleaner_vol_l,
        passivator_active_kg=passiv_active_kg,
        passivator_product_kg=passiv_product_kg,
        passivator_product_l=passiv_product_l,
        waste_multiplier=waste_mult,
        v_waste_total_m3=v_waste_m3,
        frac_tanks_75m3=max(1, math.ceil(v_waste_m3 / 75.7)),
        vac_trucks_15m3=max(1, math.ceil(v_waste_m3 / 15.0)),
    )


@dataclass(frozen=True)
class CompatibilityFinding:
    severity: str  # "VETO" | "WARN"
    code: str
    message: str


def audit_material_compatibility(
    materials: list[str],
    *,
    aluminum_present: bool,
    cleaner_name: str,
    cleaner_ph: float,
    water_cl_ppm: float,
    passivator_name: str,
    contains_hcl: bool = False,
    contains_ammonia: bool = False,
    potw_nitrite_banned: bool = False,
) -> list[CompatibilityFinding]:
    """Enforce multi-metal and elastomer chemical compatibility red lines."""
    mats_lower = " ".join(materials).lower()
    cleaner_lower = cleaner_name.lower()
    passiv_lower = passivator_name.lower()
    findings: list[CompatibilityFinding] = []

    has_al = aluminum_present or ("aluminum" in mats_lower) or ("al_" in mats_lower)
    has_ss = any(k in mats_lower for k in ("ss304", "ss316", "stainless", "304", "316"))
    has_cu = any(k in mats_lower for k in ("copper", "cu_", "brass", "brazed"))
    has_epdm = "epdm" in mats_lower

    if has_al and cleaner_ph > 8.5:
        findings.append(
            CompatibilityFinding(
                "VETO",
                "CHEM_AL_HIGH_PH",
                f"Aluminum present with cleaner pH={cleaner_ph:.1f} (>8.5): "
                "severe H2-evolution corrosion risk.",
            )
        )

    if has_ss and (contains_hcl or "hcl" in cleaner_lower or "hydrochloric" in cleaner_lower):
        findings.append(
            CompatibilityFinding(
                "VETO",
                "CHEM_SS_HCL",
                "Austenitic stainless steel exposed to HCl: severe pitting & chloride SCC risk.",
            )
        )

    if has_ss and water_cl_ppm > 50.0:
        findings.append(
            CompatibilityFinding(
                "VETO",
                "CHEM_SS_HIGH_CL",
                f"Stainless steel exposed to high-chloride water ({water_cl_ppm} ppm > 50 ppm): "
                "SCC/pitting risk.",
            )
        )

    if has_cu and (contains_ammonia or "ammonia" in cleaner_lower or "nitric" in cleaner_lower):
        findings.append(
            CompatibilityFinding(
                "VETO",
                "CHEM_CU_AMMONIA_OXIDIZER",
                "Copper/brazed components exposed to ammonia or strong oxidizing acid: "
                "copper dissolution & galvanic pitting.",
            )
        )

    has_azole = any(k in passiv_lower for k in ("azole", "tolyltriazole", "benzotriazole"))
    if has_cu and not has_azole:
        findings.append(
            CompatibilityFinding(
                "WARN",
                "CHEM_CU_MISSING_AZOLE",
                "Copper present but passivator does not explicitly specify an azole inhibitor.",
            )
        )

    if has_epdm and any(
        k in cleaner_lower for k in ("hydrocarbon", "petroleum", "mineral_oil", "solvent")
    ):
        findings.append(
            CompatibilityFinding(
                "VETO",
                "CHEM_EPDM_SOLVENT",
                "EPDM elastomers incompatible with hydrocarbon/petroleum-based degreasers.",
            )
        )

    if potw_nitrite_banned and "nitrite" in passiv_lower:
        findings.append(
            CompatibilityFinding(
                "VETO",
                "POTW_NITRITE_BANNED",
                "Local POTW prohibits nitrite discharge; switch to molybdate/organic inhibitor.",
            )
        )

    return findings
