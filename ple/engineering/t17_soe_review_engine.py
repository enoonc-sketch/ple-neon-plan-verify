# ple/engineering/t17_soe_review_engine.py
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

GAMMA_W = 9.81  # kN/m^3


@dataclass
class SoilLayer:
    z_top: float
    z_bot: float
    gamma: float
    gamma_sat: float
    c_eff: float
    phi_eff_deg: float
    su_kpa: float | None = None
    delta_deg: float = 0.0
    ks_kpa_per_m: float = 12000.0  # Winkler subgrade modulus for Method B cross-check


@dataclass
class StrutSpec:
    elev_m: float  # negative below ground surface, e.g., -3.5
    h_spacing_m: float
    section: str
    area_mm2: float
    rx_mm: float
    unbraced_len_m: float
    fy_mpa: float = 345.0
    k_factor: float = 1.0
    delta_t_c: float = 20.0  # thermal rise allowance
    e_mpa: float = 200000.0
    stiffness_kn_per_m_per_mwall: float = 65000.0


@dataclass
class AnchorSpec:
    elev_m: float
    h_spacing_m: float
    inclination_deg: float
    free_len_m: float
    bond_len_m: float
    bond_dia_m: float
    tau_ult_kpa: float
    design_load_kn: float


@dataclass
class WallSection:
    name: str
    pile_spacing_m: float
    zx_mm3: float
    ix_mm4: float
    aw_mm2: float
    fy_mpa: float = 345.0
    e_mpa: float = 200000.0
    lagging_thickness_mm: float = 75.0
    lagging_fb_mpa: float = 10.0


@dataclass
class StageSpec:
    stage: int
    name: str
    excav_to_m: float
    active_struts: list[StrutSpec] = field(default_factory=list)
    active_anchors: list[AnchorSpec] = field(default_factory=list)
    apply_overexcav_margin: bool = True  # T17 §7: +0.5 m over-excavation before strut install
    overexcav_margin_m: float = 0.5


def rankine_ka(phi_deg: float) -> float:
    return math.tan(math.radians(45.0 - phi_deg / 2.0)) ** 2


def rankine_kp(phi_deg: float) -> float:
    return math.tan(math.radians(45.0 + phi_deg / 2.0)) ** 2


def coulomb_kp_planar(phi_deg: float, delta_deg: float) -> float:
    """Planar Coulomb Kp — used ONLY to audit if submitted design inflated Kp."""
    phi = math.radians(phi_deg)
    delta = math.radians(delta_deg)
    num = math.cos(phi) ** 2
    denom_inner = 1.0 - math.sqrt(
        (math.sin(phi + delta) * math.sin(phi)) / max(math.cos(delta), 1e-9)
    )
    if denom_inner <= 0.05:
        return 1e6
    return num / (math.cos(delta) * (denom_inner ** 2))


def caquot_kerisel_kp(phi_deg: float, delta_deg: float) -> tuple[float, bool]:
    """
    Log-spiral passive coefficient (Caquot-Kerisel conservative approximation)
    capping effective delta <= phi/2 per T17 §4 & §8.
    Returns (Kp_eff, delta_was_capped).
    """
    capped = delta_deg > (0.5 * phi_deg + 1e-9)
    delta_eff = min(max(delta_deg, 0.0), 0.5 * phi_deg)
    kp_planar = coulomb_kp_planar(phi_deg, delta_eff)
    ratio = delta_eff / max(phi_deg, 1e-6)
    reduction = max(0.70, 1.0 - 0.18 * (ratio ** 1.5))
    kp_ls = max(rankine_kp(phi_deg), kp_planar * reduction)
    return kp_ls, capped


def boussinesq_strip_lateral_kpa(
    z: float, q_kpa: float, dist_m: float, width_m: float, depth_m: float, rigid_wall: bool = True
) -> float:
    """T17 §4: Elastic Boussinesq strip load lateral pressure (2x envelope for rigid wall)."""
    dz = z - depth_m
    if dz <= 1e-6 or q_kpa <= 0.0:
        return 0.0
    a1 = math.atan2(dist_m, dz)
    a2 = math.atan2(dist_m + width_m, dz)
    beta = a2 - a1
    alpha = a1 + 0.5 * beta
    sigma_h = (2.0 * q_kpa / math.pi) * (beta - math.sin(beta) * math.cos(2.0 * alpha))
    factor = 2.0 if rigid_wall else 1.0
    return max(0.0, factor * sigma_h)


def layer_at_depth(layers: list[SoilLayer], z: float) -> SoilLayer:
    for layer in layers:
        if layer.z_top - 1e-9 <= z <= layer.z_bot + 1e-9:
            return layer
    return layers[-1]


def compute_seepage(
    h_excav: float, wall_len: float, gwt_out: float, gwt_in: float, seepage_mode: str = "linear_head_drop"
) -> dict[str, float]:
    """T17 §4: 2D linear head drop around sheet pile / cutoff wall."""
    embed = max(wall_len - h_excav, 0.01)
    delta_h = max(0.0, gwt_in - gwt_out)
    if seepage_mode == "impermeable_cutoff" or delta_h <= 1e-6:
        return {
            "delta_h_m": delta_h,
            "l_seep_m": float("inf"),
            "i_avg": 0.0,
            "i_exit": 0.0,
        }
    l_seep = 2.0 * embed + max(0.0, h_excav - gwt_out)
    i_avg = delta_h / max(l_seep, 1e-6)
    i_exit = 1.25 * i_avg
    return {
        "delta_h_m": delta_h,
        "l_seep_m": l_seep,
        "i_avg": i_avg,
        "i_exit": i_exit,
    }


def earth_and_water_pressures(
    z_grid: np.ndarray,
    h_excav: float,
    wall_len: float,
    layers: list[SoilLayer],
    water: dict[str, Any],
    surcharges: list[dict[str, Any]],
    mode: str = "long_term",
) -> dict[str, Any]:
    """Integrate active/passive earth pressures, seepage-adjusted effective unit weight, water & surcharges."""
    gwt_out = float(water["gwt_outside_m"])
    gwt_in = float(water.get("gwt_inside_m", h_excav))
    seep = compute_seepage(h_excav, wall_len, gwt_out, gwt_in, water.get("seepage_mode", "linear_head_drop"))
    i_avg = seep["i_avg"]

    dz = float(z_grid[1] - z_grid[0])
    n = len(z_grid)
    pa = np.zeros(n)
    pp = np.zeros(n)
    u_net = np.zeros(n)
    p_surcharge = np.zeros(n)

    sigma_v_eff_a = 0.0
    sigma_v_tot_a = 0.0
    sigma_v_eff_p = 0.0
    sigma_v_tot_p = 0.0

    uniform_q = sum(float(s["q_kpa"]) for s in surcharges if s.get("type") == "uniform")
    strip_loads = [s for s in surcharges if s.get("type") == "strip_bldg"]

    kp_caps: list[str] = []
    min_gamma_p_eff = float("inf")

    for idx, z in enumerate(z_grid):
        lay = layer_at_depth(layers, float(z))
        if idx > 0:
            if z <= gwt_out:
                g_a = lay.gamma
                sigma_v_tot_a += lay.gamma * dz
            else:
                g_sub = lay.gamma_sat - GAMMA_W
                g_a = g_sub + i_avg * GAMMA_W
                sigma_v_tot_a += lay.gamma_sat * dz
            sigma_v_eff_a += g_a * dz

            if z > h_excav:
                if z <= gwt_in:
                    g_p = lay.gamma
                    sigma_v_tot_p += lay.gamma * dz
                else:
                    g_sub = lay.gamma_sat - GAMMA_W
                    g_p = g_sub - i_avg * GAMMA_W
                    min_gamma_p_eff = min(min_gamma_p_eff, g_p)
                    sigma_v_tot_p += lay.gamma_sat * dz
                sigma_v_eff_p += max(0.0, g_p) * dz

        u_out = max(0.0, (z - gwt_out) * GAMMA_W)
        if seep["i_avg"] > 0.0 and z > gwt_out:
            u_out = max(0.0, u_out - i_avg * GAMMA_W * (z - gwt_out))
        u_in = max(0.0, (z - gwt_in) * GAMMA_W) if z > h_excav else 0.0
        if seep["i_avg"] > 0.0 and z > max(h_excav, gwt_in):
            u_in += i_avg * GAMMA_W * (z - max(h_excav, gwt_in))
        u_net[idx] = max(0.0, u_out - u_in)

        if mode == "short_term" and lay.su_kpa is not None:
            su = float(lay.su_kpa)
            pa_raw = (sigma_v_tot_a + uniform_q) - 2.0 * su
            z_crack = 2.0 * su / max(lay.gamma, 1e-6)
            crack_water = z * GAMMA_W if z <= z_crack else 0.0
            pa[idx] = max(pa_raw, 0.25 * (sigma_v_tot_a + uniform_q), crack_water)
            if z > h_excav:
                pp[idx] = sigma_v_tot_p + 2.0 * su
        else:
            ka = rankine_ka(lay.phi_eff_deg)
            kp, capped = caquot_kerisel_kp(lay.phi_eff_deg, lay.delta_deg)
            if capped:
                kp_caps.append(f"z={z:.1f}m: delta={lay.delta_deg} > phi/2={lay.phi_eff_deg/2:.1f}")
            pa_soil = ka * (sigma_v_eff_a + uniform_q) - 2.0 * lay.c_eff * math.sqrt(ka)
            pa[idx] = max(pa_soil, 0.25 * ka * (sigma_v_eff_a + uniform_q))
            if z > h_excav:
                pp[idx] = kp * sigma_v_eff_p + 2.0 * lay.c_eff * math.sqrt(kp)

        for st in strip_loads:
            p_surcharge[idx] += boussinesq_strip_lateral_kpa(
                z=float(z),
                q_kpa=float(st["q_kpa"]),
                dist_m=float(st["dist_m"]),
                width_m=float(st["width_m"]),
                depth_m=float(st.get("depth_m", 0.0)),
                rigid_wall=bool(st.get("rigid_wall", True)),
            )

    p_driving = pa + u_net + p_surcharge
    return {
        "z": z_grid,
        "pa": pa,
        "pp": pp,
        "u_net": u_net,
        "p_surcharge": p_surcharge,
        "p_driving": p_driving,
        "seepage": seep,
        "min_gamma_p_eff": min_gamma_p_eff,
        "kp_capped_warnings": sorted(set(kp_caps)),
    }


def solve_wall_method_a_free_earth(
    z: np.ndarray, p_driving: np.ndarray, pp: np.ndarray, h_excav: float, struts: list[StrutSpec]
) -> dict[str, Any]:
    """Method A: Free-earth / statically determinate equilibrium (cantilever or single/multi-strut)."""
    dz = float(z[1] - z[0])
    net_p = p_driving - pp

    if not struts:
        v = np.cumsum(net_p) * dz
        m = np.cumsum(v) * dz
        m_drive = float(np.sum(p_driving * (z[-1] - z)) * dz)
        m_resist = float(np.sum(pp * (z[-1] - z)) * dz)
        fs_p = m_resist / max(m_drive, 1e-9)
        return {
            "method": "A_free_earth",
            "m_max_knm_per_m": float(np.max(np.abs(m))),
            "v_max_kn_per_m": float(np.max(np.abs(v))),
            "strut_reactions_kn_per_m": [],
            "fs_passive_toe": fs_p,
            "equilibrium_residual": 0.0,
        }

    z_struts = sorted(abs(s.elev_m) for s in struts)
    z_ref = z_struts[-1]
    arm = z - z_ref
    mask_below = z >= z_ref
    m_drive = float(np.sum(p_driving[mask_below] * arm[mask_below]) * dz)
    m_resist = float(np.sum(pp[mask_below] * arm[mask_below]) * dz)
    fs_p = m_resist / max(m_drive, 1e-9)

    p_total_drive = float(np.sum(p_driving) * dz)
    p_mobilized_pass = float(np.sum(pp) * dz) / max(fs_p, 1.0)
    r_total = max(0.0, p_total_drive - p_mobilized_pass)
    r_list = [r_total / len(z_struts) for _ in z_struts]

    v = np.zeros_like(z)
    m = np.zeros_like(z)
    p_eff = p_driving - pp / max(fs_p, 1.0)
    for idx in range(1, len(z)):
        v[idx] = v[idx - 1] + 0.5 * (p_eff[idx - 1] + p_eff[idx]) * dz
        for zs, r_val in zip(z_struts, r_list, strict=True):
            if z[idx - 1] < zs <= z[idx]:
                v[idx] -= r_val
        m[idx] = m[idx - 1] + 0.5 * (v[idx - 1] + v[idx]) * dz

    residual = abs(float(np.sum(p_eff) * dz) - sum(r_list)) / max(p_total_drive, 1e-9)
    return {
        "method": "A_free_earth",
        "m_max_knm_per_m": float(np.max(np.abs(m))),
        "v_max_kn_per_m": float(np.max(np.abs(v))),
        "strut_reactions_kn_per_m": r_list,
        "fs_passive_toe": fs_p,
        "equilibrium_residual": residual,
    }


def solve_wall_method_b_winkler(
    z: np.ndarray,
    p_driving: np.ndarray,
    pp: np.ndarray,
    h_excav: float,
    struts: list[StrutSpec],
    layers: list[SoilLayer],
    wall: WallSection,
) -> dict[str, Any]:
    """Method B: 1D Finite-Difference Beam on Elastic Foundation (Winkler p-y springs)."""
    n = len(z)
    dz = float(z[1] - z[0])
    ei_per_m = (wall.e_mpa * 1e3) * (wall.ix_mm4 * 1e-12) / wall.pile_spacing_m

    k_mat = np.zeros((n, n), dtype=float)
    f_vec = p_driving * dz

    c_beam = ei_per_m / (dz ** 3)
    for i in range(n):
        if i >= 2:
            k_mat[i, i - 2] += c_beam
        if i >= 1:
            k_mat[i, i - 1] += -4.0 * c_beam
        k_mat[i, i] += 6.0 * c_beam
        if i <= n - 2:
            k_mat[i, i + 1] += -4.0 * c_beam
        if i <= n - 3:
            k_mat[i, i + 2] += c_beam

        if i in (0, n - 1):
            k_mat[i, :] *= 0.25
        elif i in (1, n - 2):
            k_mat[i, :] *= 0.5

        if z[i] > h_excav:
            lay = layer_at_depth(layers, float(z[i]))
            k_mat[i, i] += lay.ks_kpa_per_m * dz

    strut_indices: list[int] = []
    for st in struts:
        idx = int(np.argmin(np.abs(z - abs(st.elev_m))))
        strut_indices.append(idx)
        k_mat[idx, idx] += st.stiffness_kn_per_m_per_mwall

    k_mat += np.eye(n) * 1e-3
    y = np.linalg.solve(k_mat, f_vec)

    r_soil = np.zeros(n)
    for i in range(n):
        if z[i] > h_excav:
            lay = layer_at_depth(layers, float(z[i]))
            r_soil[i] = min(max(0.0, lay.ks_kpa_per_m * y[i]), pp[i])

    d2y = np.gradient(np.gradient(y, dz), dz)
    m = -ei_per_m * d2y
    v = np.gradient(m, dz)
    r_struts = [
        max(0.0, st.stiffness_kn_per_m_per_mwall * float(y[idx]))
        for st, idx in zip(struts, strut_indices, strict=True)
    ]

    net_force = float(np.sum(p_driving - r_soil) * dz) - sum(r_struts)
    residual = abs(net_force) / max(float(np.sum(p_driving) * dz), 1e-9)

    return {
        "method": "B_winkler_fd",
        "max_defl_mm": float(np.max(np.abs(y)) * 1000.0),
        "m_max_knm_per_m": float(np.max(np.abs(m))),
        "v_max_kn_per_m": float(np.max(np.abs(v))),
        "strut_reactions_kn_per_m": r_struts,
        "equilibrium_residual": residual,
    }


def check_aisc_wall_and_struts(
    m_per_m: float,
    v_per_m: float,
    strut_reactions: list[float],
    wall: WallSection,
    struts: list[StrutSpec],
    p_max_kpa: float,
) -> dict[str, Any]:
    """AISC 360 LRFD check for soldier pile / sheet pile, struts (with thermal), and timber lagging."""
    m_pile_knm = m_per_m * wall.pile_spacing_m
    v_pile_kn = v_per_m * wall.pile_spacing_m
    phi_mn_knm = 0.90 * wall.fy_mpa * wall.zx_mm3 * 1e-6
    phi_vn_kn = 1.00 * 0.60 * wall.fy_mpa * wall.aw_mm2 * 1e-3
    dcr_wall_m = m_pile_knm / max(phi_mn_knm, 1e-9)
    dcr_wall_v = v_pile_kn / max(phi_vn_kn, 1e-9)

    s_clear = max(wall.pile_spacing_m - 0.25, 0.5)
    m_lag_knm_per_m = 0.6 * p_max_kpa * (s_clear ** 2) / 8.0
    s_lag_m3_per_m = (1.0 * ((wall.lagging_thickness_mm / 1000.0) ** 2)) / 6.0
    cap_lag_knm_per_m = (wall.lagging_fb_mpa * 1e3) * s_lag_m3_per_m
    dcr_lagging = m_lag_knm_per_m / max(cap_lag_knm_per_m, 1e-9)

    strut_dcrs: list[dict[str, Any]] = []
    for st, r_per_m in zip(struts, strut_reactions, strict=True):
        p_earth_kn = r_per_m * st.h_spacing_m
        alpha_steel = 1.17e-5
        p_thermal_kn = 0.50 * alpha_steel * st.delta_t_c * st.e_mpa * st.area_mm2 * 1e-3
        p_u_kn = p_earth_kn + p_thermal_kn
        kl_r = (st.k_factor * st.unbraced_len_m * 1000.0) / max(st.rx_mm, 1e-6)
        fe_mpa = (math.pi ** 2 * st.e_mpa) / max(kl_r ** 2, 1e-6)
        slender_lim = 4.71 * math.sqrt(st.e_mpa / st.fy_mpa)
        fcr_mpa = (
            (0.658 ** (st.fy_mpa / fe_mpa)) * st.fy_mpa
            if kl_r <= slender_lim
            else 0.877 * fe_mpa
        )
        phi_pn_kn = 0.90 * fcr_mpa * st.area_mm2 * 1e-3
        strut_dcrs.append({
            "elev_m": st.elev_m,
            "section": st.section,
            "p_earth_kn": round(p_earth_kn, 1),
            "p_thermal_kn": round(p_thermal_kn, 1),
            "phi_pn_kn": round(phi_pn_kn, 1),
            "dcr": round(p_u_kn / max(phi_pn_kn, 1e-9), 3),
        })

    return {
        "wall_m_pile_knm": round(m_pile_knm, 1),
        "wall_phi_mn_knm": round(phi_mn_knm, 1),
        "dcr_wall_bending": round(dcr_wall_m, 3),
        "dcr_wall_shear": round(dcr_wall_v, 3),
        "dcr_wall_max": round(max(dcr_wall_m, dcr_wall_v), 3),
        "dcr_lagging": round(dcr_lagging, 3),
        "struts": strut_dcrs,
        "dcr_strut_max": max((s["dcr"] for s in strut_dcrs), default=0.0),
    }


def check_anchors(
    anchors: list[AnchorSpec], h_excav: float, phi_eff_deg: float
) -> list[dict[str, Any]]:
    """T17 §4 & §8: Anchor failure-plane (45 + phi/2) penetration >= 1.5 m and FS_bond >= 2.0."""
    theta_rad = math.radians(45.0 + phi_eff_deg / 2.0)
    results: list[dict[str, Any]] = []
    for anc in anchors:
        z_head = abs(anc.elev_m)
        inc_rad = math.radians(anc.inclination_deg)
        x_bond_start = anc.free_len_m * math.cos(inc_rad)
        z_bond_start = z_head + anc.free_len_m * math.sin(inc_rad)
        x_failure = max(0.0, (h_excav - z_bond_start) / math.tan(theta_rad))
        penetration_margin_m = x_bond_start - x_failure
        t_ult_kn = math.pi * anc.bond_dia_m * anc.bond_len_m * anc.tau_ult_kpa
        fs_bond = t_ult_kn / max(anc.design_load_kn, 1e-9)
        results.append({
            "elev_m": anc.elev_m,
            "penetration_margin_m": round(penetration_margin_m, 2),
            "penetration_ok": penetration_margin_m >= 1.5,
            "fs_bond": round(fs_bond, 2),
            "bond_ok": fs_bond >= 2.0,
        })
    return results


def check_heave_piping_uplift_global(
    h_excav: float,
    wall_len: float,
    layers: list[SoilLayer],
    water: dict[str, Any],
    seepage: dict[str, float],
    uniform_q: float,
) -> dict[str, Any]:
    """T17 §4: Basal heave (Terzaghi/Bjerrum-Eide), piping, artesian uplift, and simplified global stability."""
    base_layer = layer_at_depth(layers, h_excav + 0.5)
    if base_layer.su_kpa is not None:
        nc = 5.7
        fs_heave = (nc * base_layer.su_kpa) / max(base_layer.gamma * h_excav + uniform_q, 1e-6)
    else:
        fs_heave = None

    gamma_sub = base_layer.gamma_sat - GAMMA_W
    i_cr = gamma_sub / GAMMA_W
    i_exit = seepage["i_exit"]
    fs_piping = (i_cr / i_exit) if i_exit > 1e-6 else float("inf")

    if "artesian_plug_m" in water and "artesian_head_above_base_m" in water:
        t_plug = float(water["artesian_plug_m"])
        h_p = float(water["artesian_head_above_base_m"])
        fs_uplift = (base_layer.gamma_sat * t_plug) / max(GAMMA_W * h_p, 1e-6)
    else:
        fs_uplift = None

    embed = max(wall_len - h_excav, 0.1)
    tan_phi = math.tan(math.radians(base_layer.phi_eff_deg))
    c_term = (base_layer.su_kpa if base_layer.su_kpa is not None else base_layer.c_eff)
    r_arc = math.hypot(h_excav * 0.75, embed + h_excav * 0.5)
    l_arc = 1.65 * r_arc
    driving_moment = 0.5 * base_layer.gamma * (h_excav ** 2) * (0.5 * h_excav) + uniform_q * h_excav * (0.5 * h_excav)
    resisting_moment = (c_term * l_arc + 0.55 * base_layer.gamma * h_excav * embed * tan_phi * 2.0) * r_arc
    fs_global = resisting_moment / max(driving_moment, 1e-6)

    return {
        "fs_heave": None if fs_heave is None else round(fs_heave, 2),
        "fs_piping": round(fs_piping, 2) if math.isfinite(fs_piping) else 99.0,
        "fs_uplift": None if fs_uplift is None else round(fs_uplift, 2),
        "fs_global": round(fs_global, 2),
    }


def evaluate_all_stages(
    config: dict[str, Any],
    wall: WallSection,
    stages: list[StageSpec],
    layers: list[SoilLayer],
) -> dict[str, Any]:
    """Run full stage traversal x clay dual-mode x dual structural methods + forensic decision."""
    wall_len = float(config["geometry"]["wall_total_len_m"])
    water = config["water"]
    surcharges = config["surcharges"]
    has_clay = any(lay.su_kpa is not None for lay in layers)
    modes = ["short_term", "long_term"] if has_clay else ["long_term"]
    uniform_q = sum(float(s["q_kpa"]) for s in surcharges if s.get("type") == "uniform")

    stage_results: list[dict[str, Any]] = []
    fatal_flaws: list[str] = []
    conditional_items: list[str] = []

    for stg in stages:
        h_eff = stg.excav_to_m + (stg.overexcav_margin_m if stg.apply_overexcav_margin else 0.0)
        z_grid = np.linspace(0.0, wall_len, 281)

        for mode in modes:
            press = earth_and_water_pressures(z_grid, h_eff, wall_len, layers, water, surcharges, mode=mode)
            res_a = solve_wall_method_a_free_earth(z_grid, press["p_driving"], press["pp"], h_eff, stg.active_struts)
            res_b = solve_wall_method_b_winkler(
                z_grid, press["p_driving"], press["pp"], h_eff, stg.active_struts, layers, wall
            )
            m_gov = max(res_a["m_max_knm_per_m"], res_b["m_max_knm_per_m"])
            v_gov = max(res_a["v_max_kn_per_m"], res_b["v_max_kn_per_m"])
            r_gov = (
                [
                    max(a, b)
                    for a, b in zip(
                        res_a["strut_reactions_kn_per_m"],
                        res_b["strut_reactions_kn_per_m"],
                        strict=True,
                    )
                ]
                if stg.active_struts
                else []
            )

            struct = check_aisc_wall_and_struts(
                m_gov, v_gov, r_gov, wall, stg.active_struts, float(np.max(press["p_driving"]))
            )
            geo = check_heave_piping_uplift_global(h_eff, wall_len, layers, water, press["seepage"], uniform_q)
            base_phi = layer_at_depth(layers, h_eff).phi_eff_deg
            anchors = check_anchors(stg.active_anchors, h_eff, base_phi)

            row_flags: list[str] = []
            if res_a["fs_passive_toe"] < 1.5:
                row_flags.append(f"FS_p={res_a['fs_passive_toe']:.2f} < 1.50")
            if geo["fs_heave"] is not None and geo["fs_heave"] < 1.5:
                row_flags.append(f"FS_heave={geo['fs_heave']:.2f} < 1.50")
            if geo["fs_piping"] < 1.5:
                row_flags.append(f"FS_piping={geo['fs_piping']:.2f} < 1.50")
            if geo["fs_uplift"] is not None and geo["fs_uplift"] < 1.2:
                row_flags.append(f"FS_uplift={geo['fs_uplift']:.2f} < 1.20")
            if geo["fs_global"] < 1.3:
                row_flags.append(f"FS_global={geo['fs_global']:.2f} < 1.30")
            if struct["dcr_wall_max"] > 1.0:
                row_flags.append(f"Wall DCR={struct['dcr_wall_max']:.3f} > 1.00")
            if struct["dcr_strut_max"] > 1.0:
                row_flags.append(f"Strut DCR={struct['dcr_strut_max']:.3f} > 1.00")
            if struct["dcr_lagging"] > 1.0:
                conditional_items.append(
                    f"Stage {stg.stage} ({mode}): Timber lagging DCR={struct['dcr_lagging']:.2f}"
                )
            for anc in anchors:
                if not anc["penetration_ok"] or not anc["bond_ok"]:
                    row_flags.append(
                        f"Anchor@{anc['elev_m']}m margin={anc['penetration_margin_m']}m FS_bond={anc['fs_bond']}"
                    )

            if row_flags:
                flaw_prefix = f"Stage {stg.stage} [{stg.name}] ({mode}, H_eff={h_eff:.2f}m): "
                fatal_flaws.append(flaw_prefix + "; ".join(row_flags))

            stage_results.append({
                "stage": stg.stage,
                "name": stg.name,
                "h_eff_m": round(h_eff, 2),
                "mode": mode,
                "fs_p": round(res_a["fs_passive_toe"], 2),
                "fs_heave": geo["fs_heave"],
                "fs_piping": geo["fs_piping"],
                "fs_uplift": geo["fs_uplift"],
                "fs_global": geo["fs_global"],
                "m_max_a": round(res_a["m_max_knm_per_m"], 1),
                "m_max_b": round(res_b["m_max_knm_per_m"], 1),
                "dcr_wall": struct["dcr_wall_max"],
                "dcr_strut": struct["dcr_strut_max"],
                "dcr_lagging": struct["dcr_lagging"],
                "anchors": anchors,
                "eq_res_a": res_a["equilibrium_residual"],
                "eq_res_b": res_b["equilibrium_residual"],
                "kp_capped_warnings": press["kp_capped_warnings"],
                "status": "FAIL" if row_flags else "PASS",
            })

    if fatal_flaws:
        decision = "HOLD"
    elif conditional_items:
        decision = "CONDITIONAL"
    else:
        decision = "APPROVED FOR EXCAVATION"

    return {
        "release_decision": decision,
        "fatal_flaws": fatal_flaws,
        "conditional_items": conditional_items,
        "stage_results": stage_results,
    }
