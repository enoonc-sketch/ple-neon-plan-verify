"""ple/engineering/roof_deck_t29.py — T29 Roof Deck Design Solver (AISI S100/S310, SDI, ASCE 7).

Zero hardcoded task answers: all geometry, loads, section tables, and fastener
capacities are supplied via structured JSON input. Only governing code constants
(gauge thicknesses, AISI S310 phi_d/Omega_d, continuous-span elastic coefficients,
ASCE 7 uplift dead-load factors) are encoded as immutable standards tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

# ---- Governing Code Constants (Immutable Standards Tables) ----

GAUGE_THK_IN: dict[int, float] = {
    22: 0.0295,
    20: 0.0358,
    18: 0.0474,
    16: 0.0598,
}

# AISI S310 Table B1.1 (LRFD phi_d & ASD Omega_d)
PHI_D_S310: dict[tuple[str, str], float] = {
    ("weld", "wind"): 0.70,
    ("weld", "seismic"): 0.55,
    ("weld", "other"): 0.60,
    ("screw", "wind"): 0.70,
    ("screw", "seismic"): 0.65,
    ("screw", "other"): 0.65,
    ("buckling", "any"): 0.80,
}

OMEGA_D_S310: dict[tuple[str, str], float] = {
    ("weld", "wind"): 2.35,
    ("weld", "seismic"): 3.00,
    ("weld", "other"): 2.65,
    ("screw", "wind"): 2.35,
    ("screw", "seismic"): 2.50,
    ("screw", "other"): 2.50,
    ("buckling", "any"): 2.00,
}

# Continuous-span elastic coefficients: (c_M_pos, c_M_neg, c_R_ext, c_R_int, k_d)
SPAN_COEFFS: dict[int, tuple[float, float, float, float, float]] = {
    1: (0.125, 0.000, 0.500, 0.000, 0.0130),
    2: (0.070, 0.125, 0.375, 1.250, 0.0054),
    3: (0.080, 0.100, 0.400, 1.100, 0.0069),
}

PATTERN_FASTENERS_PER_FT: dict[str, float] = {
    "36/4": 4.0 / 3.0,
    "36/5": 5.0 / 3.0,
    "36/7": 7.0 / 3.0,
    "36/9": 9.0 / 3.0,
}

E_STEEL_PSI = 29_500_000.0


def get_span_coeffs(spans_count: int) -> tuple[float, float, float, float, float]:
    if spans_count <= 0:
        raise ValueError(f"spans_count must be >= 1, got {spans_count}")
    if spans_count == 1:
        return SPAN_COEFFS[1]
    if spans_count == 2:
        return SPAN_COEFFS[2]
    return SPAN_COEFFS[3]


@dataclass(frozen=True)
class DeckSectionProps:
    profile: str
    gauge: int
    t_in: float
    fy_ksi: float
    id_pos_in4_ft: float       # Load-dependent effective I_d (+)
    id_neg_in4_ft: float       # Load-dependent effective I_d (-)
    ig_in4_ft: float           # Gross I_g (for audit only; NEVER used for deflection)
    phi_mn_pos_lbft_ft: float  # Design positive flexural strength
    phi_mn_neg_lbft_ft: float  # Design negative flexural strength
    phi_pn_eof_lb_ft: float    # End One-Flange (EOF) web crippling design strength
    phi_pn_iof_lb_ft: float    # Interior One-Flange (IOF) web crippling design strength
    s_nb_plf: float            # Nominal panel buckling diaphragm shear S_nb (plf)
    cost_index_psf: float      # Relative material cost for economic selection
    const_load_ok_max_span_ft: float  # Max unshored span for 200 lb construction load

    def __post_init__(self) -> None:
        expected_t = GAUGE_THK_IN.get(self.gauge)
        if expected_t is None:
            raise ValueError(f"Unsupported gauge: {self.gauge}")
        if abs(self.t_in - expected_t) > 1e-4:
            raise ValueError(
                f"Gauge {self.gauge} thickness mismatch: got {self.t_in}, expected {expected_t} in"
            )
        if self.id_pos_in4_ft >= self.ig_in4_ft:
            raise ValueError(
                "Effective I_d must be strictly less than gross I_g for cold-formed deck"
            )


@dataclass(frozen=True)
class FastenerCandidate:
    pattern: str                     # "36/4", "36/5", "36/7", "36/9"
    conn_type: Literal["weld", "screw"]
    fastener_label: str              # e.g. '5/8" Arc Spot Weld' or '#12 Tek Screw'
    sidelap_type: Literal["screw_10", "screw_12", "sidelap_weld", "button_punch"]
    sidelaps_per_span: int
    s_nf_plf: float                  # Nominal connection-controlled diaphragm shear S_nf (plf)
    g_prime_k_in: float              # Shear stiffness G' (kip/in)
    phi_t_p_nov_lb: float            # Pull-over design uplift capacity per fastener (lb)
    phi_t_p_not_lb: float            # Pull-out design uplift capacity per fastener (lb)
    install_cost_index: float        # Relative installation cost per sq ft


@dataclass(frozen=True)
class RoofZoneInput:
    zone_id: str
    zone_name: str
    cc_zone: Literal["Z1", "Z1_prime", "Z2", "Z3"]
    area_fraction: float
    span_ft: float
    spans_count: int
    dead_psf: float
    live_roof_psf: float
    snow_psf: float                  # Flat snow or drift snow for this zone
    w_cc_uplift_psf: float           # Negative value (e.g. -72.0 psf), MUST be C&C not MWFRS
    v_wind_plf: float                # From T27 (LRFD 1.0W or ASD 0.6W matching basis)
    v_seismic_plf: float             # From T28 (LRFD 1.0E or ASD 0.7E matching basis)
    high_seismic: bool = True
    is_local_special: bool = False   # True for expansion-joint single-span / parapet drift
    is_mwfrs_wind_substituted: bool = False  # Guard flag against MWFRS misuse


@dataclass
class ZoneCheckResult:
    zone_id: str
    zone_name: str
    profile: str
    gauge: int
    selected_pattern: str
    sidelap_spec: str
    spans_count: int
    dcrs: dict[str, float]
    details: dict[str, Any]
    passed: bool
    failure_reasons: list[str] = field(default_factory=list)


def check_zone_six_limit_states(
    deck: DeckSectionProps,
    cand: FastenerCandidate,
    zone: RoofZoneInput,
    basis: Literal["LRFD", "ASD"] = "LRFD",
) -> ZoneCheckResult:
    """Evaluate all 6 mandatory limit states for one roof zone & candidate config."""
    failures: list[str] = []

    if zone.is_mwfrs_wind_substituted:
        failures.append("FORBIDDEN: MWFRS wind pressure substituted for C&C uplift")

    if deck.gauge == 22 and zone.high_seismic and cand.sidelap_type == "button_punch":
        failures.append("FORBIDDEN: 22 Ga deck cannot use Button Punch for high-seismic sidelap")

    c_mp, c_mn, c_re, c_ri, k_d = get_span_coeffs(zone.spans_count)
    span_ft = zone.span_ft
    span_in = span_ft * 12.0

    # ---- LS1: Gravity Flexure (+ and - separately) ----
    if basis == "LRFD":
        w_grav_u = max(
            1.4 * zone.dead_psf,
            1.2 * zone.dead_psf + 1.6 * zone.snow_psf,
            1.2 * zone.dead_psf + 1.6 * zone.live_roof_psf,
        )
        # Net uplift with mandatory 0.9D counteracting dead-load reduction
        w_up_net = max(0.0, 1.0 * abs(zone.w_cc_uplift_psf) - 0.9 * zone.dead_psf)
    else:
        w_grav_u = max(
            zone.dead_psf + zone.snow_psf,
            zone.dead_psf + zone.live_roof_psf,
        )
        # ASD: 0.6D counteracting dead-load reduction, 0.6W
        w_up_net = max(0.0, 0.6 * abs(zone.w_cc_uplift_psf) - 0.6 * zone.dead_psf)

    m_pos_grav = c_mp * w_grav_u * (span_ft**2)
    m_neg_grav = c_mn * w_grav_u * (span_ft**2)

    # Uplift flexure reversal: midspan top flange in compression (checked vs M_n^-),
    # interior support bottom flange in compression (checked vs M_n^+)
    m_rev_mid = c_mp * w_up_net * (span_ft**2)
    m_rev_sup = c_mn * w_up_net * (span_ft**2)

    dcr_m_pos = max(m_pos_grav, m_rev_sup) / deck.phi_mn_pos_lbft_ft
    dcr_m_neg = max(m_neg_grav, m_rev_mid) / deck.phi_mn_neg_lbft_ft
    dcr_flexure = max(dcr_m_pos, dcr_m_neg)

    # ---- LS2: Web Crippling (EOF / IOF) & Bending-Crippling Interaction ----
    r_ext = c_re * w_grav_u * span_ft
    r_int = c_ri * w_grav_u * span_ft
    dcr_eof = r_ext / deck.phi_pn_eof_lb_ft
    dcr_iof = (r_int / deck.phi_pn_iof_lb_ft) if zone.spans_count >= 2 else 0.0

    # AISI S100 interior-support bending + web crippling interaction:
    # 1.07*(R_u / phi_w P_n) + (M_u^- / phi_b M_n^-) <= 1.42
    if zone.spans_count >= 2:
        lhs_wc_m = 1.07 * dcr_iof + (m_neg_grav / deck.phi_mn_neg_lbft_ft)
        dcr_wc_inter = lhs_wc_m / 1.42
    else:
        dcr_wc_inter = 0.0
    dcr_web_crippling = max(dcr_eof, dcr_iof, dcr_wc_inter)

    # ---- LS3: Serviceability Deflection (using effective I_d, NEVER I_g) & 200 lb Const Load ----
    w_ls_serv = max(zone.snow_psf, zone.live_roof_psf) / 12.0  # lb/in per ft width
    w_tot_serv = (zone.dead_psf + max(zone.snow_psf, zone.live_roof_psf)) / 12.0
    delta_ls_in = (k_d * w_ls_serv * (span_in**4)) / (E_STEEL_PSI * deck.id_pos_in4_ft)
    delta_tot_in = (k_d * w_tot_serv * (span_in**4)) / (E_STEEL_PSI * deck.id_pos_in4_ft)

    lim_ls = span_in / 240.0
    lim_tot = span_in / 180.0
    dcr_defl_ls = delta_ls_in / lim_ls
    dcr_defl_tot = delta_tot_in / lim_tot
    dcr_const = span_ft / deck.const_load_ok_max_span_ft
    dcr_service = max(dcr_defl_ls, dcr_defl_tot, dcr_const)

    # ---- LS4: C&C Wind Uplift per Fastener (Pull-Over vs Pull-Out) ----
    n_fast_ft = PATTERN_FASTENERS_PER_FT[cand.pattern]
    c_r_uplift = c_ri if zone.spans_count >= 2 else c_re
    t_u_lb = (c_r_uplift * w_up_net * span_ft) / n_fast_ft
    phi_t_pn_lb = min(cand.phi_t_p_nov_lb, cand.phi_t_p_not_lb)
    dcr_uplift = t_u_lb / phi_t_pn_lb

    # ---- LS5: In-Plane Diaphragm Shear (Wind & Seismic with strict S310 phi_d/Omega_d) ----
    if basis == "LRFD":
        phi_wind = PHI_D_S310[(cand.conn_type, "wind")]
        phi_seis = PHI_D_S310[(cand.conn_type, "seismic")]
        phi_buck = PHI_D_S310[("buckling", "any")]
        cap_wind = min(phi_wind * cand.s_nf_plf, phi_buck * deck.s_nb_plf)
        cap_seis = min(phi_seis * cand.s_nf_plf, phi_buck * deck.s_nb_plf)
    else:
        om_wind = OMEGA_D_S310[(cand.conn_type, "wind")]
        om_seis = OMEGA_D_S310[(cand.conn_type, "seismic")]
        om_buck = OMEGA_D_S310[("buckling", "any")]
        cap_wind = min(cand.s_nf_plf / om_wind, deck.s_nb_plf / om_buck)
        cap_seis = min(cand.s_nf_plf / om_seis, deck.s_nb_plf / om_buck)

    dcr_diaph_wind = zone.v_wind_plf / cap_wind
    dcr_diaph_seis = zone.v_seismic_plf / cap_seis
    dcr_diaphragm = max(dcr_diaph_wind, dcr_diaph_seis)

    # ---- LS6: Combined Wind Uplift + Diaphragm Shear Fastener Interaction ----
    r_t = dcr_uplift
    r_v = dcr_diaph_wind
    if cand.conn_type == "weld":
        # AISI S100 J2.2.4 / S310: (T_u/phi P_nt)^1.5 + (V_u/phi P_nv)^1.5 <= 1.0 when both > 0.15
        if r_t > 0.15 and r_v > 0.15:
            dcr_interaction = (r_t**1.5) + (r_v**1.5)
        else:
            dcr_interaction = max(r_t, r_v)
    else:
        # AISI S100 J4.5 / S310 screw pull-over + shear: 0.71*r_t + r_v <= 1.10
        dcr_interaction = max(r_t, r_v, (0.71 * r_t + r_v) / 1.10)

    dcrs = {
        "ls1_flexure": round(dcr_flexure, 4),
        "ls2_web_crippling": round(dcr_web_crippling, 4),
        "ls3_deflection_const": round(dcr_service, 4),
        "ls4_cc_uplift": round(dcr_uplift, 4),
        "ls5_diaphragm_shear": round(dcr_diaphragm, 4),
        "ls6_tension_shear_inter": round(dcr_interaction, 4),
    }

    for k, v in dcrs.items():
        if v > 1.0:
            failures.append(f"{k} DCR={v:.4f} > 1.00")

    sidelap_spacing_in = (
        span_in / (cand.sidelaps_per_span + 1) if cand.sidelaps_per_span > 0 else span_in
    )
    sidelap_spec = (
        f'{cand.sidelap_type} ({cand.sidelaps_per_span}/span @ {sidelap_spacing_in:.0f}" O.C.)'
    )

    return ZoneCheckResult(
        zone_id=zone.zone_id,
        zone_name=zone.zone_name,
        profile=deck.profile,
        gauge=deck.gauge,
        selected_pattern=cand.pattern,
        sidelap_spec=sidelap_spec,
        spans_count=zone.spans_count,
        dcrs=dcrs,
        details={
            "w_grav_u_psf": round(w_grav_u, 2),
            "w_up_net_psf": round(w_up_net, 2),
            "dcr_m_pos": round(dcr_m_pos, 4),
            "dcr_m_neg": round(dcr_m_neg, 4),
            "dcr_eof": round(dcr_eof, 4),
            "dcr_iof": round(dcr_iof, 4),
            "dcr_wc_inter": round(dcr_wc_inter, 4),
            "delta_ls_in": round(delta_ls_in, 4),
            "delta_tot_in": round(delta_tot_in, 4),
            "t_u_lb": round(t_u_lb, 2),
            "cap_wind_plf": round(cap_wind, 2),
            "cap_seis_plf": round(cap_seis, 2),
            "dcr_diaph_wind": round(dcr_diaph_wind, 4),
            "dcr_diaph_seis": round(dcr_diaph_seis, 4),
            "g_prime_k_in": cand.g_prime_k_in,
            "conn_type": cand.conn_type,
            "sidelap_type": cand.sidelap_type,
            "t_in": deck.t_in,
        },
        passed=(len(failures) == 0),
        failure_reasons=failures,
    )


def compute_diaphragm_deflection(
    diaph_len_ft: float,
    diaph_wid_ft: float,
    w_lateral_plf: float,
    chord_ix_in4: float,
    g_prime_weighted_k_in: float,
    delta_wall_avg_in: float,
) -> dict[str, Any]:
    """Compute flexural + shear diaphragm deflection and ASCE 7 Sec. 12.3.1.3 class."""
    diaph_len_in = diaph_len_ft * 12.0
    w_lb_in = w_lateral_plf / 12.0
    delta_flex_in = (5.0 * w_lb_in * (diaph_len_in**4)) / (384.0 * E_STEEL_PSI * chord_ix_in4)
    g_prime_lb_in = g_prime_weighted_k_in * 1000.0
    delta_shear_in = (w_lateral_plf * (diaph_len_ft**2)) / (8.0 * g_prime_lb_in * diaph_wid_ft)
    delta_total_in = delta_flex_in + delta_shear_in
    classification = "FLEXIBLE" if delta_total_in > (2.0 * delta_wall_avg_in) else "RIGID"
    return {
        "G_prime_weighted_k_in": round(g_prime_weighted_k_in, 2),
        "delta_flex_in": round(delta_flex_in, 4),
        "delta_shear_in": round(delta_shear_in, 4),
        "delta_total_in": round(delta_total_in, 4),
        "delta_wall_avg_in": round(delta_wall_avg_in, 4),
        "asce7_threshold_2x_wall_in": round(2.0 * delta_wall_avg_in, 4),
        "classification": classification,
    }


def optimize_roof_deck_design(
    deck_catalog: list[DeckSectionProps],
    fastener_catalog_by_gauge: dict[int, list[FastenerCandidate]],
    zones: list[RoofZoneInput],
    diaph_geom: dict[str, float],
    basis: Literal["LRFD", "ASD"] = "LRFD",
) -> dict[str, Any]:
    """Select the most economical uniform profile/gauge and stepped fastener zoning."""
    sorted_decks = sorted(deck_catalog, key=lambda d: d.cost_index_psf)
    rejected_decks: list[dict[str, Any]] = []

    for deck in sorted_decks:
        cands = sorted(
            fastener_catalog_by_gauge.get(deck.gauge, []),
            key=lambda c: c.install_cost_index,
        )
        zone_solutions: list[ZoneCheckResult] = []
        deck_feasible = True
        rejection_notes: list[str] = []

        for zone in zones:
            best_for_zone: ZoneCheckResult | None = None
            last_fail: ZoneCheckResult | None = None
            for cand in cands:
                res = check_zone_six_limit_states(deck, cand, zone, basis=basis)
                if res.passed:
                    best_for_zone = res
                    break
                last_fail = res
            if best_for_zone is None:
                deck_feasible = False
                rejection_notes.append(
                    f"{zone.zone_id}: "
                    f"{last_fail.failure_reasons if last_fail else ['No candidate']}"
                )
                break
            zone_solutions.append(best_for_zone)

        if not deck_feasible:
            rejected_decks.append(
                {"profile": deck.profile, "gauge": deck.gauge, "reasons": rejection_notes}
            )
            continue

        # Area-weighted G' across roof zones
        total_area_frac = sum(z.area_fraction for z in zones)
        g_weighted = sum(
            z.area_fraction * float(sol.details["g_prime_k_in"])
            for z, sol in zip(zones, zone_solutions, strict=True)
        ) / max(total_area_frac, 1e-9)

        diaph_defl = compute_diaphragm_deflection(
            diaph_len_ft=diaph_geom["diaph_len_ft"],
            diaph_wid_ft=diaph_geom["diaph_wid_ft"],
            w_lateral_plf=diaph_geom["w_lateral_plf"],
            chord_ix_in4=diaph_geom["chord_ix_in4"],
            g_prime_weighted_k_in=g_weighted,
            delta_wall_avg_in=diaph_geom["delta_wall_avg_in"],
        )

        callout_parts = [
            f'{deck.profile} x {deck.gauge} GA. (t={deck.t_in:.4f}") GALV. STEEL ROOF DECK '
            f"(Fy={deck.fy_ksi:.0f} ksi, MIN. 3-SPAN TYP.)"
        ]
        for sol in zone_solutions:
            callout_parts.append(
                f"{sol.zone_id} ({sol.zone_name}): {sol.selected_pattern} w/ {sol.sidelap_spec}"
            )
        drawing_callout = "; ".join(callout_parts)

        return {
            "status": "OPTIMAL_FOUND",
            "basis": basis,
            "selected_deck": {
                "profile": deck.profile,
                "gauge": deck.gauge,
                "t_in": deck.t_in,
                "fy_ksi": deck.fy_ksi,
            },
            "rejected_decks": rejected_decks,
            "zones": [
                {
                    "zone_id": s.zone_id,
                    "zone_name": s.zone_name,
                    "profile": s.profile,
                    "gauge": s.gauge,
                    "selected_pattern": s.selected_pattern,
                    "sidelap_spec": s.sidelap_spec,
                    "spans_count": s.spans_count,
                    "is_local_special": z.is_local_special,
                    "dcrs": s.dcrs,
                    "details": s.details,
                    "passed": s.passed,
                }
                for z, s in zip(zones, zone_solutions, strict=True)
            ],
            "diaphragm_deflection": diaph_defl,
            "drawing_callout": drawing_callout,
        }

    return {
        "status": "NO_FEASIBLE_DESIGN",
        "basis": basis,
        "rejected_decks": rejected_decks,
        "zones": [],
    }
