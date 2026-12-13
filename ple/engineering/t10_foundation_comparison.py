from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

GAMMA_WATER = 9.81  # kN/m^3


@dataclass
class DesignCriteria:
    fs_bearing_min: float = 3.0
    fs_bulging_min: float = 2.0
    max_total_sett_mm: float = 25.4
    max_diff_sett_mm: float = 12.7
    frost_depth_m: float = 1.0
    max_economical_b_m: float = 5.0
    max_overex_depth_m: float = 3.0
    rap_max_stress_ratio: float = 5.0
    rap_pier_modulus_kpa: float = 120_000.0
    rap_phi_deg: float = 45.0
    rap_bulging_kb: float = 4.5
    soft_clay_bulging_su_kpa: float = 15.0
    liquefaction_n160_threshold: float = 15.0


@dataclass
class SoilLayer:
    top_elev_m: float
    bot_elev_m: float
    soil: str
    gamma_kn_m3: float
    su_kpa: float | None = None
    c_prime_kpa: float = 0.0
    phi_deg: float = 0.0
    es_kpa: float = 15_000.0
    e0: float | None = None
    cc: float | None = None
    cr: float | None = None
    ocr: float = 1.0
    n160: float | None = None
    is_undocumented_fill: bool = False
    is_organic: bool = False

    @property
    def thickness_m(self) -> float:
        return max(0.0, self.top_elev_m - self.bot_elev_m)

    @property
    def is_cohesive(self) -> bool:
        return self.su_kpa is not None and self.phi_deg <= 5.0


@dataclass
class UnitCosts:
    concrete_per_m3: float = 450.0
    overex_replace_per_m3: float = 85.0
    rap_per_lin_m: float = 115.0
    rap_mob_per_bldg: float = 45_000.0
    deep_pile_per_lin_m: float = 260.0
    spread_days_per_bldg: float = 28.0
    overex_extra_days_per_m: float = 6.0
    rap_days_per_bldg: float = 18.0
    deep_pile_days_per_bldg: float = 42.0


@dataclass
class BuildingInput:
    bldg_id: str
    borings: list[str]
    existing_elev_m: float
    ffe_elev_m: float
    footing_depth_m: float
    col_dead_kn: float
    col_live_kn: float
    slab_load_kpa: float
    governing_strata: list[SoilLayer]
    gwt_elev_m: float
    num_columns: int = 48
    footprint_area_m2: float = 4000.0
    fill_gamma_kn_m3: float = 19.5
    fill_es_kpa: float = 35_000.0
    fill_phi_deg: float = 32.0
    stiffest_strata: list[SoilLayer] | None = None  # For cut-fill transition differential check

    @property
    def bof_elev_m(self) -> float:
        return self.ffe_elev_m - self.footing_depth_m

    @property
    def net_cut_fill_m(self) -> float:
        """Positive = net fill, Negative = net cut."""
        return self.ffe_elev_m - self.existing_elev_m


@dataclass
class AlignedProfile:
    bldg_id: str
    existing_elev_m: float
    ffe_elev_m: float
    bof_elev_m: float
    gwt_elev_m: float
    net_cut_fill_m: float
    areal_fill_surcharge_kpa: float
    strata_below_bof: list[SoilLayer]
    overex_required_m: float
    max_boring_depth_below_bof_m: float
    has_undocumented_fill_at_bof: bool
    has_soft_organic_clay: bool
    min_su_kpa: float | None
    liquefaction_risk: bool
    flags: list[str] = field(default_factory=list)


@dataclass
class SpreadFootingResult:
    bldg_id: str
    feasible: bool
    footing_width_b_m: float
    q_applied_kpa: float
    q_ult_kpa: float
    q_all_net_kpa: float
    fs_bearing: float
    s_elastic_mm: float
    s_consolidation_mm: float
    s_fill_mm: float
    s_total_mm: float
    slab_sett_mm: float
    overex_depth_m: float
    estimated_cost_usd: float
    estimated_days: float
    failure_reasons: list[str] = field(default_factory=list)


@dataclass
class AggregatePierResult:
    bldg_id: str
    feasible: bool
    footing_width_b_m: float
    q_applied_kpa: float
    q_all_target_kpa: float
    pier_length_m: float
    pier_diameter_m: float
    area_replacement_ratio: float
    stress_concentration_ns: float
    e_comp_kpa: float
    q_pier_top_kpa: float
    q_ult_bulging_kpa: float
    fs_bulging: float
    s_upper_mm: float
    s_lower_mm: float
    s_fill_lower_mm: float
    s_total_mm: float
    slab_sett_mm: float
    num_piers_per_footing: int
    total_pier_lin_m: float
    estimated_cost_usd: float
    estimated_days: float
    liquefaction_mitigated: bool
    failure_reasons: list[str] = field(default_factory=list)


@dataclass
class BuildingRecommendation:
    bldg_id: str
    borings: list[str]
    aligned_profile: AlignedProfile
    spread: SpreadFootingResult
    rap: AggregatePierResult
    diff_settlement_mm: float
    cost_delta_rap_minus_spread_usd: float
    recommended_system: str
    design_bearing_kpa: float
    rationale: str
    qa_qc_notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 1. Elevation Alignment & Cut/Fill Normalization
# ---------------------------------------------------------------------------

def align_elevations(bldg: BuildingInput, criteria: DesignCriteria) -> AlignedProfile:
    """Converts boring strata to absolute elevations, clips cut layers above BOF, and adds fill surcharge."""
    bof = bldg.bof_elev_m
    net_cf = bldg.net_cut_fill_m
    areal_fill_q = max(0.0, net_cf) * bldg.fill_gamma_kn_m3
    flags: list[str] = []

    if bldg.footing_depth_m < criteria.frost_depth_m:
        flags.append(f"FROST_DEPTH_VIOLATION: Df={bldg.footing_depth_m:.2f}m < {criteria.frost_depth_m:.2f}m")

    # Build strata strictly below BOF
    aligned: list[SoilLayer] = []

    # If BOF sits inside newly placed engineered fill (above existing grade)
    if bof > bldg.existing_elev_m:
        aligned.append(
            SoilLayer(
                top_elev_m=bof,
                bot_elev_m=bldg.existing_elev_m,
                soil="Engineered Compacted Fill (SP-SM)",
                gamma_kn_m3=bldg.fill_gamma_kn_m3,
                c_prime_kpa=0.0,
                phi_deg=bldg.fill_phi_deg,
                es_kpa=bldg.fill_es_kpa,
                n160=25.0,
            )
        )

    sorted_raw = sorted(bldg.governing_strata, key=lambda s: s.top_elev_m, reverse=True)
    for layer in sorted_raw:
        if layer.bot_elev_m >= bof:
            continue  # Completely excavated away
        clipped_top = min(layer.top_elev_m, bof)
        if clipped_top <= layer.bot_elev_m:
            continue
        aligned.append(
            SoilLayer(
                top_elev_m=clipped_top,
                bot_elev_m=layer.bot_elev_m,
                soil=layer.soil,
                gamma_kn_m3=layer.gamma_kn_m3,
                su_kpa=layer.su_kpa,
                c_prime_kpa=layer.c_prime_kpa,
                phi_deg=layer.phi_deg,
                es_kpa=layer.es_kpa,
                e0=layer.e0,
                cc=layer.cc,
                cr=layer.cr,
                ocr=layer.ocr,
                n160=layer.n160,
                is_undocumented_fill=layer.is_undocumented_fill,
                is_organic=layer.is_organic,
            )
        )

    if not aligned:
        raise ValueError(f"{bldg.bldg_id}: No soil strata found below BOF={bof:.2f}m")

    # Detect undocumented fill / organic soil / liquefaction risk
    has_undoc = False
    overex_m = 0.0
    for lyr in aligned:
        if lyr.is_undocumented_fill or lyr.is_organic:
            if abs(lyr.top_elev_m - bof) < 1e-6 or overex_m > 0:
                has_undoc = has_undoc or lyr.is_undocumented_fill
                overex_m += lyr.thickness_m
        else:
            break

    cohesive_su = [lyr.su_kpa for lyr in aligned if lyr.su_kpa is not None]
    min_su = min(cohesive_su) if cohesive_su else None
    has_soft_org = any(
        lyr.is_organic or (lyr.su_kpa is not None and lyr.su_kpa < criteria.soft_clay_bulging_su_kpa)
        for lyr in aligned
    )
    if has_soft_org:
        flags.append(f"SOFT_ORGANIC_OR_LOW_SU: min_su={min_su} kPa < {criteria.soft_clay_bulging_su_kpa} kPa")

    liq_risk = False
    for lyr in aligned:
        if not lyr.is_cohesive and lyr.n160 is not None:
            below_gwt = lyr.bot_elev_m < bldg.gwt_elev_m
            if below_gwt and lyr.n160 < criteria.liquefaction_n160_threshold:
                liq_risk = True
                flags.append(f"LIQUEFACTION_RISK: {lyr.soil} N160={lyr.n160:.1f} below GWT={bldg.gwt_elev_m:.2f}m")

    max_depth = bof - min(lyr.bot_elev_m for lyr in aligned)
    if net_cf > 0.01:
        flags.append(f"AREAL_FILL_SURCHARGE: +{net_cf:.2f}m -> {areal_fill_q:.1f} kPa")

    return AlignedProfile(
        bldg_id=bldg.bldg_id,
        existing_elev_m=bldg.existing_elev_m,
        ffe_elev_m=bldg.ffe_elev_m,
        bof_elev_m=bof,
        gwt_elev_m=bldg.gwt_elev_m,
        net_cut_fill_m=net_cf,
        areal_fill_surcharge_kpa=areal_fill_q,
        strata_below_bof=aligned,
        overex_required_m=overex_m,
        max_boring_depth_below_bof_m=max_depth,
        has_undocumented_fill_at_bof=has_undoc,
        has_soft_organic_clay=has_soft_org,
        min_su_kpa=min_su,
        liquefaction_risk=liq_risk,
        flags=flags,
    )


# ---------------------------------------------------------------------------
# Helpers: Vesic Bearing Factors & Vertical Effective Stress / Settlement
# ---------------------------------------------------------------------------

def vesic_factors(phi_deg: float) -> tuple[float, float, float]:
    """Returns (Nc, Nq, Ngamma) per Vesic (1973) / FHWA-NHI-06-088."""
    if phi_deg <= 0.0:
        return 5.14, 1.0, 0.0
    phi = math.radians(phi_deg)
    nq = math.exp(math.pi * math.tan(phi)) * (math.tan(math.radians(45.0 + phi_deg / 2.0)) ** 2)
    nc = (nq - 1.0) / math.tan(phi)
    ng = 2.0 * (nq + 1.0) * math.tan(phi)
    return nc, nq, ng


def _effective_unit_weight(layer: SoilLayer, elev_mid: float, gwt_elev_m: float) -> float:
    return max(1.0, layer.gamma_kn_m3 - GAMMA_WATER) if elev_mid < gwt_elev_m else layer.gamma_kn_m3


def _boussinesq_square_influence(z: float, b: float) -> float:
    """Vertical stress influence factor I_z beneath center of square footing B x B at depth z."""
    if z <= 1e-6:
        return 1.0
    m = (b / 2.0) / z
    m2 = m * m
    term1 = (2.0 * m2 * math.sqrt(2.0 * m2 + 1.0)) / (2.0 * m2 + 1.0 + m2 * m2)
    term2 = (2.0 * m2 + 2.0) / (2.0 * m2 + 1.0)
    denom = 1.0 + 2.0 * m2 - m2 * m2
    if denom > 0:
        ang = math.atan((2.0 * m2 * math.sqrt(2.0 * m2 + 1.0)) / denom)
    else:
        ang = math.pi + math.atan((2.0 * m2 * math.sqrt(2.0 * m2 + 1.0)) / denom)
    i_corner = (1.0 / (4.0 * math.pi)) * (term1 * term2 + ang)
    return min(1.0, max(0.0, 4.0 * i_corner))


def _consolidation_strain(s0: float, ds: float, e0: float, cc: float, cr: float, pc: float) -> float:
    """Pure 1D consolidation strain helper (recompression + virgin compression)."""
    if ds <= 0.0:
        return 0.0
    s1 = s0 + ds
    if s1 <= pc:
        return (cr / (1.0 + e0)) * math.log10(s1 / s0)
    if s0 < pc:
        return (
            (cr / (1.0 + e0)) * math.log10(pc / s0)
            + (cc / (1.0 + e0)) * math.log10(s1 / pc)
        )
    return (cc / (1.0 + e0)) * math.log10(s1 / s0)


def _compute_layered_settlement(
    strata: list[SoilLayer],
    ref_elev_m: float,
    gwt_elev_m: float,
    q_footing_net_kpa: float,
    b_m: float,
    areal_fill_kpa: float,
    initial_overburden_kpa: float,
    sublayers_per_m: int = 2,
) -> tuple[float, float, float]:
    """
    Integrates layered elastic (S_e), footing-induced consolidation (S_c),
    and wide-area fill-induced settlement (S_fill) in mm.
    Wide-area fill surcharge does NOT attenuate with depth (I_fill = 1.0).
    """
    s_e_m = 0.0
    s_c_footing_m = 0.0
    s_fill_m = 0.0
    sigma_v0 = initial_overburden_kpa

    for lyr in strata:
        if lyr.bot_elev_m >= ref_elev_m:
            continue
        top = min(lyr.top_elev_m, ref_elev_m)
        thick = top - lyr.bot_elev_m
        if thick <= 1e-6:
            continue
        n_sub = max(1, math.ceil(thick * sublayers_per_m))
        dz = thick / n_sub

        for i in range(n_sub):
            z_top = (ref_elev_m - top) + i * dz
            z_mid = z_top + 0.5 * dz
            elev_mid = ref_elev_m - z_mid
            gamma_eff = _effective_unit_weight(lyr, elev_mid, gwt_elev_m)
            sigma_mid = max(5.0, sigma_v0 + 0.5 * gamma_eff * dz)

            iz = _boussinesq_square_influence(z_mid, b_m) if b_m > 0 else 0.0
            dq_ftg = q_footing_net_kpa * iz
            dq_fill = areal_fill_kpa  # Unattenuated wide-area fill load

            if lyr.is_cohesive and lyr.e0 is not None and lyr.cc is not None:
                e0 = lyr.e0
                cc = lyr.cc
                cr = lyr.cr if lyr.cr is not None else 0.2 * cc
                pc = sigma_mid * max(1.0, lyr.ocr)

                eps_fill = _consolidation_strain(sigma_mid, dq_fill, e0, cc, cr, pc)
                eps_total = _consolidation_strain(sigma_mid, dq_fill + dq_ftg, e0, cc, cr, pc)
                s_fill_m += eps_fill * dz
                s_c_footing_m += max(0.0, eps_total - eps_fill) * dz
            else:
                s_e_m += (dq_ftg / max(1000.0, lyr.es_kpa)) * dz
                s_fill_m += (dq_fill / max(1000.0, lyr.es_kpa)) * dz

            sigma_v0 += gamma_eff * dz

    return s_e_m * 1000.0, s_c_footing_m * 1000.0, s_fill_m * 1000.0


# ---------------------------------------------------------------------------
# 2. Option A: Conventional Spread Footing Analysis
# ---------------------------------------------------------------------------

def analyze_spread_footing(
    bldg: BuildingInput,
    profile: AlignedProfile,
    criteria: DesignCriteria,
    costs: UnitCosts,
) -> SpreadFootingResult:
    p_service_kn = bldg.col_dead_kn + bldg.col_live_kn
    p_sustained_kn = bldg.col_dead_kn + 0.5 * bldg.col_live_kn
    bearing_layer = profile.strata_below_bof[0]

    gamma_above = bldg.fill_gamma_kn_m3 if profile.net_cut_fill_m > 0 else bearing_layer.gamma_kn_m3
    q_overburden = gamma_above * bldg.footing_depth_m
    if profile.gwt_elev_m > profile.bof_elev_m:
        submerged_h = min(bldg.footing_depth_m, profile.gwt_elev_m - profile.bof_elev_m)
        q_overburden -= submerged_h * GAMMA_WATER

    best: SpreadFootingResult | None = None
    failure_reasons: list[str] = []

    if profile.has_undocumented_fill_at_bof and profile.overex_required_m > criteria.max_overex_depth_m:
        failure_reasons.append(
            f"Over-excavation {profile.overex_required_m:.2f}m exceeds economical limit "
            f"{criteria.max_overex_depth_m:.2f}m"
        )
    if profile.liquefaction_risk:
        failure_reasons.append("Spread footing cannot mitigate saturated loose sand liquefaction risk")

    eff_strata = list(profile.strata_below_bof)
    overex_m = profile.overex_required_m
    if 0.0 < overex_m <= criteria.max_overex_depth_m:
        bof = profile.bof_elev_m
        cut_elev = bof - overex_m
        replaced = [
            SoilLayer(
                top_elev_m=bof,
                bot_elev_m=cut_elev,
                soil="Engineered Replacement Fill",
                gamma_kn_m3=bldg.fill_gamma_kn_m3,
                phi_deg=bldg.fill_phi_deg,
                es_kpa=bldg.fill_es_kpa,
            )
        ]
        for lyr in eff_strata:
            if lyr.bot_elev_m >= cut_elev:
                continue
            replaced.append(
                SoilLayer(
                    top_elev_m=min(lyr.top_elev_m, cut_elev),
                    bot_elev_m=lyr.bot_elev_m,
                    soil=lyr.soil,
                    gamma_kn_m3=lyr.gamma_kn_m3,
                    su_kpa=lyr.su_kpa,
                    c_prime_kpa=lyr.c_prime_kpa,
                    phi_deg=lyr.phi_deg,
                    es_kpa=lyr.es_kpa,
                    e0=lyr.e0,
                    cc=lyr.cc,
                    cr=lyr.cr,
                    ocr=lyr.ocr,
                    n160=lyr.n160,
                )
            )
        eff_strata = replaced
        bearing_layer = eff_strata[0]

    for step in range(15, 81):
        b = step * 0.1
        q_app = p_service_kn / (b * b)
        q_sust = p_sustained_kn / (b * b)

        df_b = min(1.0, bldg.footing_depth_m / b)
        if bearing_layer.is_cohesive and bearing_layer.su_kpa is not None:
            sc = 1.2
            dc = 1.0 + 0.4 * df_b
            q_ult = 5.14 * bearing_layer.su_kpa * sc * dc + q_overburden
        else:
            nc, nq, ng = vesic_factors(bearing_layer.phi_deg)
            phi_rad = math.radians(bearing_layer.phi_deg)
            sc = 1.0 + (nq / nc) if nc > 0 else 1.0
            sq = 1.0 + math.tan(phi_rad)
            sg = 0.6
            dc = 1.0 + 0.4 * df_b
            dq = 1.0 + 2.0 * math.tan(phi_rad) * ((1.0 - math.sin(phi_rad)) ** 2) * df_b
            dg = 1.0
            gamma_eff = _effective_unit_weight(bearing_layer, profile.bof_elev_m - 0.5 * b, profile.gwt_elev_m)
            q_ult = (
                bearing_layer.c_prime_kpa * nc * sc * dc
                + q_overburden * nq * sq * dq
                + 0.5 * gamma_eff * b * ng * sg * dg
            )

        q_all_net = max(0.0, (q_ult - q_overburden) / criteria.fs_bearing_min)
        fs_actual = (q_ult - q_overburden) / max(1e-6, q_app)

        s_e, s_c, s_fill = _compute_layered_settlement(
            strata=eff_strata,
            ref_elev_m=profile.bof_elev_m,
            gwt_elev_m=profile.gwt_elev_m,
            q_footing_net_kpa=q_sust,
            b_m=b,
            areal_fill_kpa=profile.areal_fill_surcharge_kpa,
            initial_overburden_kpa=q_overburden,
        )
        s_tot = s_e + s_c + s_fill

        sl_e, sl_c, sl_f = _compute_layered_settlement(
            strata=eff_strata,
            ref_elev_m=profile.bof_elev_m,
            gwt_elev_m=profile.gwt_elev_m,
            q_footing_net_kpa=0.0,
            b_m=0.0,
            areal_fill_kpa=profile.areal_fill_surcharge_kpa + bldg.slab_load_kpa,
            initial_overburden_kpa=q_overburden,
        )
        slab_sett = sl_e + sl_c + sl_f

        ftg_thickness = max(0.6, 0.22 * b)
        conc_vol = bldg.num_columns * (b * b * ftg_thickness)
        overex_vol = bldg.footprint_area_m2 * overex_m if overex_m > 0 else 0.0
        cost = conc_vol * costs.concrete_per_m3 + overex_vol * costs.overex_replace_per_m3
        days = costs.spread_days_per_bldg + overex_m * costs.overex_extra_days_per_m

        cur_reasons = list(failure_reasons)
        if fs_actual < criteria.fs_bearing_min:
            cur_reasons.append(f"FS={fs_actual:.2f} < {criteria.fs_bearing_min:.2f}")
        if s_tot > criteria.max_total_sett_mm:
            cur_reasons.append(f"S_total={s_tot:.1f}mm > {criteria.max_total_sett_mm:.1f}mm")
        if slab_sett > criteria.max_total_sett_mm * 1.25:
            cur_reasons.append(f"Slab settlement={slab_sett:.1f}mm exceeds data-hall tolerance")
        if b > criteria.max_economical_b_m:
            cur_reasons.append(f"Footing B={b:.1f}m > economical limit {criteria.max_economical_b_m:.1f}m")
        if bldg.footing_depth_m < criteria.frost_depth_m:
            cur_reasons.append("Frost depth not satisfied")

        feasible = len(cur_reasons) == 0
        cand = SpreadFootingResult(
            bldg_id=bldg.bldg_id,
            feasible=feasible,
            footing_width_b_m=round(b, 2),
            q_applied_kpa=round(q_app, 2),
            q_ult_kpa=round(q_ult, 2),
            q_all_net_kpa=round(q_all_net, 2),
            fs_bearing=round(fs_actual, 2),
            s_elastic_mm=round(s_e, 2),
            s_consolidation_mm=round(s_c, 2),
            s_fill_mm=round(s_fill, 2),
            s_total_mm=round(s_tot, 2),
            slab_sett_mm=round(slab_sett, 2),
            overex_depth_m=round(overex_m, 2),
            estimated_cost_usd=round(cost, 2),
            estimated_days=round(days, 1),
            failure_reasons=cur_reasons,
        )
        if feasible:
            return cand
        best = cand

    assert best is not None
    return best


# ---------------------------------------------------------------------------
# 3. Option B: Rammed Aggregate Pier (RAP) / Stone Column Analysis
# ---------------------------------------------------------------------------

def analyze_aggregate_pier(
    bldg: BuildingInput,
    profile: AlignedProfile,
    criteria: DesignCriteria,
    costs: UnitCosts,
    pier_len_m: float = 5.0,
    pier_diameter_m: float = 0.76,
    area_ratio: float = 0.25,
    q_target_kpa: float = 260.0,
) -> AggregatePierResult:
    """Computes RAP bulging capacity, composite modulus S_upper, unreinforced S_lower, and cost."""
    p_service_kn = bldg.col_dead_kn + bldg.col_live_kn
    p_sustained_kn = bldg.col_dead_kn + 0.5 * bldg.col_live_kn
    b = max(1.8, round(math.sqrt(p_service_kn / q_target_kpa), 2))
    q_app = p_service_kn / (b * b)
    q_sust = p_sustained_kn / (b * b)

    bof = profile.bof_elev_m
    pier_tip_elev = bof - pier_len_m

    uz_thick = 0.0
    es_weighted_inv = 0.0
    min_su_uz: float | None = None
    sigma_v_bulge = 0.0
    bulge_depth_elev = bof - min(2.0 * pier_diameter_m, 0.5 * pier_len_m)

    gamma_above = bldg.fill_gamma_kn_m3 if profile.net_cut_fill_m > 0 else profile.strata_below_bof[0].gamma_kn_m3
    q_overburden = gamma_above * bldg.footing_depth_m
    if profile.gwt_elev_m > bof:
        q_overburden -= min(bldg.footing_depth_m, profile.gwt_elev_m - bof) * GAMMA_WATER

    sigma_running = q_overburden
    bulge_layer = profile.strata_below_bof[0]

    for lyr in profile.strata_below_bof:
        if lyr.top_elev_m <= pier_tip_elev:
            break
        top = min(lyr.top_elev_m, bof)
        bot = max(lyr.bot_elev_m, pier_tip_elev)
        dh = max(0.0, top - bot)
        if dh <= 0:
            continue
        uz_thick += dh
        es_weighted_inv += dh / max(1500.0, lyr.es_kpa)
        if lyr.su_kpa is not None:
            min_su_uz = lyr.su_kpa if min_su_uz is None else min(min_su_uz, lyr.su_kpa)

        elev_mid = 0.5 * (top + bot)
        g_eff = _effective_unit_weight(lyr, elev_mid, profile.gwt_elev_m)
        if top >= bulge_depth_elev >= bot:
            bulge_layer = lyr
            sigma_v_bulge = sigma_running + g_eff * (top - bulge_depth_elev)
        sigma_running += g_eff * dh

    e_s_eff = (uz_thick / es_weighted_inv) if es_weighted_inv > 0 else 10_000.0
    n_s = min(criteria.rap_max_stress_ratio, max(2.0, criteria.rap_pier_modulus_kpa / e_s_eff))
    e_comp = area_ratio * criteria.rap_pier_modulus_kpa + (1.0 - area_ratio) * e_s_eff

    q_pier_top = q_app * n_s / (1.0 + (n_s - 1.0) * area_ratio)
    kp_pier = math.tan(math.radians(45.0 + criteria.rap_phi_deg / 2.0)) ** 2

    if bulge_layer.is_cohesive and bulge_layer.su_kpa is not None:
        sigma_r0 = 0.65 * max(10.0, sigma_v_bulge)
        q_ult_bulge = (sigma_r0 + criteria.rap_bulging_kb * bulge_layer.su_kpa) * kp_pier
    else:
        phi_soil = max(25.0, bulge_layer.phi_deg)
        k0 = 1.0 - math.sin(math.radians(phi_soil))
        sigma_r0 = k0 * max(10.0, sigma_v_bulge)
        q_ult_bulge = (4.0 * sigma_r0) * kp_pier

    fs_bulging = q_ult_bulge / max(1e-6, q_pier_top)

    s_upper_mm = ((q_sust + profile.areal_fill_surcharge_kpa) * pier_len_m / e_comp) * 1000.0

    lower_strata = [
        SoilLayer(
            top_elev_m=min(lyr.top_elev_m, pier_tip_elev),
            bot_elev_m=lyr.bot_elev_m,
            soil=lyr.soil,
            gamma_kn_m3=lyr.gamma_kn_m3,
            su_kpa=lyr.su_kpa,
            c_prime_kpa=lyr.c_prime_kpa,
            phi_deg=lyr.phi_deg,
            es_kpa=lyr.es_kpa,
            e0=lyr.e0,
            cc=lyr.cc,
            cr=lyr.cr,
            ocr=lyr.ocr,
            n160=lyr.n160,
        )
        for lyr in profile.strata_below_bof
        if lyr.bot_elev_m < pier_tip_elev
    ]

    b_tip = b + 0.5 * pier_len_m
    q_tip_footing = q_sust * (b / b_tip) ** 2

    if lower_strata:
        le, lc, lf = _compute_layered_settlement(
            strata=lower_strata,
            ref_elev_m=pier_tip_elev,
            gwt_elev_m=profile.gwt_elev_m,
            q_footing_net_kpa=q_tip_footing,
            b_m=b_tip,
            areal_fill_kpa=profile.areal_fill_surcharge_kpa,
            initial_overburden_kpa=sigma_running,
        )
        s_lower_footing_mm = le + lc
        s_fill_lower_mm = lf
    else:
        s_lower_footing_mm = 0.0
        s_fill_lower_mm = 0.0

    s_lower_total_mm = s_lower_footing_mm + s_fill_lower_mm
    s_total_mm = s_upper_mm + s_lower_total_mm

    a_s_slab = 0.12
    e_comp_slab = a_s_slab * criteria.rap_pier_modulus_kpa + (1.0 - a_s_slab) * e_s_eff
    slab_upper = ((bldg.slab_load_kpa + profile.areal_fill_surcharge_kpa) * pier_len_m / e_comp_slab) * 1000.0
    if lower_strata:
        sle, slc, slf = _compute_layered_settlement(
            strata=lower_strata,
            ref_elev_m=pier_tip_elev,
            gwt_elev_m=profile.gwt_elev_m,
            q_footing_net_kpa=0.0,
            b_m=0.0,
            areal_fill_kpa=profile.areal_fill_surcharge_kpa + bldg.slab_load_kpa,
            initial_overburden_kpa=sigma_running,
        )
        slab_lower = sle + slc + slf
    else:
        slab_lower = 0.0
    slab_sett_mm = slab_upper + slab_lower

    pier_area = math.pi * (pier_diameter_m / 2.0) ** 2
    n_piers_ftg = max(4, math.ceil((area_ratio * b * b) / pier_area))
    need_slab_piers = (
        profile.areal_fill_surcharge_kpa > 15.0
        or profile.liquefaction_risk
        or (min_su_uz is not None and min_su_uz < 50.0)
    )
    n_slab_piers = math.ceil((a_s_slab * bldg.footprint_area_m2) / pier_area) if need_slab_piers else 0
    total_lin_m = (bldg.num_columns * n_piers_ftg + n_slab_piers) * pier_len_m

    ftg_thickness = max(0.6, 0.22 * b)
    conc_cost = bldg.num_columns * (b * b * ftg_thickness) * costs.concrete_per_m3
    rap_cost = total_lin_m * costs.rap_per_lin_m + costs.rap_mob_per_bldg + conc_cost
    days = costs.rap_days_per_bldg + (4.0 if need_slab_piers else 0.0)

    reasons: list[str] = []
    if min_su_uz is not None and min_su_uz < criteria.soft_clay_bulging_su_kpa:
        reasons.append(
            f"Conventional RAP prohibited: upper-zone s_u={min_su_uz:.1f}kPa < "
            f"{criteria.soft_clay_bulging_su_kpa:.1f}kPa (bulging risk)"
        )
    if fs_bulging < criteria.fs_bulging_min:
        reasons.append(f"FS_bulging={fs_bulging:.2f} < {criteria.fs_bulging_min:.2f}")
    if s_total_mm > criteria.max_total_sett_mm:
        reasons.append(
            f"S_total={s_total_mm:.1f}mm (S_upper={s_upper_mm:.1f} + S_lower={s_lower_total_mm:.1f}) > "
            f"{criteria.max_total_sett_mm:.1f}mm"
        )
    if slab_sett_mm > criteria.max_total_sett_mm * 1.25:
        reasons.append(f"Slab settlement={slab_sett_mm:.1f}mm exceeds tolerance")

    return AggregatePierResult(
        bldg_id=bldg.bldg_id,
        feasible=len(reasons) == 0,
        footing_width_b_m=round(b, 2),
        q_applied_kpa=round(q_app, 2),
        q_all_target_kpa=round(q_target_kpa, 2),
        pier_length_m=round(pier_len_m, 2),
        pier_diameter_m=round(pier_diameter_m, 2),
        area_replacement_ratio=round(area_ratio, 3),
        stress_concentration_ns=round(n_s, 2),
        e_comp_kpa=round(e_comp, 1),
        q_pier_top_kpa=round(q_pier_top, 2),
        q_ult_bulging_kpa=round(q_ult_bulge, 2),
        fs_bulging=round(fs_bulging, 2),
        s_upper_mm=round(s_upper_mm, 2),
        s_lower_mm=round(s_lower_total_mm, 2),
        s_fill_lower_mm=round(s_fill_lower_mm, 2),
        s_total_mm=round(s_total_mm, 2),
        slab_sett_mm=round(slab_sett_mm, 2),
        num_piers_per_footing=n_piers_ftg,
        total_pier_lin_m=round(total_lin_m, 1),
        estimated_cost_usd=round(rap_cost, 2),
        estimated_days=round(days, 1),
        liquefaction_mitigated=profile.liquefaction_risk,
        failure_reasons=reasons,
    )


# ---------------------------------------------------------------------------
# 4. Differential Settlement, Cost Comparison & Recommendation
# ---------------------------------------------------------------------------

def evaluate_differential_settlement(
    bldg: BuildingInput,
    profile_soft: AlignedProfile,
    spread_soft: SpreadFootingResult,
    criteria: DesignCriteria,
    costs: UnitCosts,
) -> float:
    """Computes differential settlement across softest vs stiffest boring (or 0.5 * S_total default)."""
    if bldg.stiffest_strata:
        stiff_bldg = BuildingInput(
            bldg_id=f"{bldg.bldg_id}-stiff",
            borings=bldg.borings,
            existing_elev_m=bldg.ffe_elev_m,
            ffe_elev_m=bldg.ffe_elev_m,
            footing_depth_m=bldg.footing_depth_m,
            col_dead_kn=bldg.col_dead_kn,
            col_live_kn=bldg.col_live_kn,
            slab_load_kpa=bldg.slab_load_kpa,
            governing_strata=bldg.stiffest_strata,
            gwt_elev_m=bldg.gwt_elev_m,
        )
        stiff_prof = align_elevations(stiff_bldg, criteria)
        stiff_res = analyze_spread_footing(stiff_bldg, stiff_prof, criteria, costs)
        return round(abs(spread_soft.s_total_mm - stiff_res.s_total_mm), 2)
    return round(0.5 * spread_soft.s_total_mm, 2)


def compare_cost_and_recommend(
    bldg: BuildingInput,
    profile: AlignedProfile,
    res_a: SpreadFootingResult,
    res_b: AggregatePierResult,
    diff_sett_mm: float,
    criteria: DesignCriteria,
) -> BuildingRecommendation:
    delta_cost = round(res_b.estimated_cost_usd - res_a.estimated_cost_usd, 2)
    qa_notes: list[str] = []

    if profile.max_boring_depth_below_bof_m < 2.0 * max(res_a.footing_width_b_m, res_b.footing_width_b_m):
        qa_notes.append(
            f"SHALLOW_BORING_WARNING: Boring ends at {profile.max_boring_depth_below_bof_m:.1f}m below BOF (< 2B); "
            "perform supplemental deep boring prior to construction."
        )

    diff_exceeded = diff_sett_mm > criteria.max_diff_sett_mm

    if (
        res_a.feasible
        and not diff_exceeded
        and (not res_b.feasible or res_a.estimated_cost_usd <= res_b.estimated_cost_usd)
    ):
        rec = "SPREAD_FOOTING"
        q_des = res_a.q_all_net_kpa
        rationale = (
            f"Spread footing satisfies FS={res_a.fs_bearing:.2f}, S_total={res_a.s_total_mm:.1f}mm, "
            f"diff={diff_sett_mm:.1f}mm at lower cost "
            f"(${res_a.estimated_cost_usd:,.0f} vs ${res_b.estimated_cost_usd:,.0f})."
        )
        qa_notes.append(
            "Perform full-time geotechnical subgrade observation and proof-rolling prior to concrete placement."
        )
    elif res_b.feasible:
        rec = "HYBRID_RAP_TRANSITION" if (bldg.stiffest_strata and diff_exceeded) else "AGGREGATE_PIER"
        q_des = res_b.q_all_target_kpa
        reason_bits = []
        if not res_a.feasible:
            reason_bits.append(f"Spread footing infeasible ({'; '.join(res_a.failure_reasons)})")
        if diff_exceeded:
            reason_bits.append(
                f"Cut-fill differential settlement {diff_sett_mm:.1f}mm > {criteria.max_diff_sett_mm:.1f}mm"
            )
        if profile.liquefaction_risk:
            reason_bits.append("Vibro stone columns provide densification + drainage liquefaction mitigation")
        if res_a.feasible and res_b.estimated_cost_usd < res_a.estimated_cost_usd:
            reason_bits.append(f"RAP saves ${-delta_cost:,.0f} vs spread footing")
        rationale = (
            "; ".join(reason_bits)
            + f". RAP achieves S_total={res_b.s_total_mm:.1f}mm (FS_bulge={res_b.fs_bulging:.2f})."
        )
        qa_notes.append(
            "Perform minimum 1 Modulus Load Test per building (ASTM D1143) to verify pier stiffness and settlement."
        )
    else:
        rec = "DEEP_FOUNDATION_OR_RIGID_INCLUSIONS"
        q_des = 0.0
        rationale = (
            f"Both conventional spread footing ({'; '.join(res_a.failure_reasons)}) and conventional RAP "
            f"({'; '.join(res_b.failure_reasons)}) fail criteria. Escalate to Rigid Inclusions, Geosynthetic-Encased "
            "Stone Columns, or Driven/Drilled Deep Piles bearing below the soft compressible layer."
        )
        qa_notes.append(
            "Conduct supplemental deep borings to competent bearing stratum and run pile load testing program."
        )

    return BuildingRecommendation(
        bldg_id=bldg.bldg_id,
        borings=bldg.borings,
        aligned_profile=profile,
        spread=res_a,
        rap=res_b,
        diff_settlement_mm=diff_sett_mm,
        cost_delta_rap_minus_spread_usd=delta_cost,
        recommended_system=rec,
        design_bearing_kpa=q_des,
        rationale=rationale,
        qa_qc_notes=qa_notes,
    )


# ---------------------------------------------------------------------------
# 5. Campus Runner & Completeness Assertions
# ---------------------------------------------------------------------------

def solve_campus(
    buildings: list[BuildingInput],
    criteria: DesignCriteria,
    costs: UnitCosts,
    rap_pier_len_m: float = 5.0,
) -> list[BuildingRecommendation]:
    results: list[BuildingRecommendation] = []
    for bldg in buildings:
        prof = align_elevations(bldg, criteria)
        res_a = analyze_spread_footing(bldg, prof, criteria, costs)
        target_len = rap_pier_len_m
        res_b = analyze_aggregate_pier(bldg, prof, criteria, costs, pier_len_m=target_len)
        if not res_b.feasible and res_b.s_lower_mm > 5.0 and not prof.has_soft_organic_clay:
            res_b_ext = analyze_aggregate_pier(bldg, prof, criteria, costs, pier_len_m=7.5)
            if res_b_ext.feasible or res_b_ext.s_total_mm < res_b.s_total_mm:
                res_b = res_b_ext
        diff_mm = evaluate_differential_settlement(bldg, prof, res_a, criteria, costs)
        results.append(compare_cost_and_recommend(bldg, prof, res_a, res_b, diff_mm, criteria))

    verify_six_buildings_complete(results)
    return results


def verify_six_buildings_complete(results: list[BuildingRecommendation]) -> None:
    assert len(results) == 6, f"Expected 6 buildings, got {len(results)}"
    seen_ids = {r.bldg_id for r in results}
    assert len(seen_ids) == 6, "Duplicate building IDs detected"
    for r in results:
        assert r.borings, f"{r.bldg_id}: missing boring mapping"
        assert math.isfinite(r.aligned_profile.bof_elev_m), f"{r.bldg_id}: invalid BOF elevation"
        assert abs(r.rap.s_total_mm - (r.rap.s_upper_mm + r.rap.s_lower_mm)) <= 0.05, (
            f"{r.bldg_id}: RAP two-zone settlement mismatch "
            f"({r.rap.s_total_mm} != {r.rap.s_upper_mm}+{r.rap.s_lower_mm})"
        )
        assert r.rap.fs_bulging > 0.0, f"{r.bldg_id}: bulging FS missing"
        if r.aligned_profile.net_cut_fill_m > 0.01:
            assert r.aligned_profile.areal_fill_surcharge_kpa > 0.0, f"{r.bldg_id}: missing areal fill surcharge"


def load_campus_json(path: str | Path) -> tuple[DesignCriteria, list[BuildingInput]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    crit = DesignCriteria(**{k: v for k, v in raw.get("criteria", {}).items() if hasattr(DesignCriteria, k)})
    bldgs: list[BuildingInput] = []
    for b in raw["buildings"]:
        strata = [SoilLayer(**s) for s in b["governing_strata"]]
        stiff = [SoilLayer(**s) for s in b["stiffest_strata"]] if b.get("stiffest_strata") else None
        b_copy = {k: v for k, v in b.items() if k not in ("governing_strata", "stiffest_strata")}
        bldgs.append(BuildingInput(**b_copy, governing_strata=strata, stiffest_strata=stiff))
    return crit, bldgs


def export_results_json(results: list[BuildingRecommendation], out_path: str | Path) -> None:
    Path(out_path).write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")
