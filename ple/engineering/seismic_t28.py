from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

# Hard-locked ASCE 7 constants (never confuse with wind 0.6W)
ASD_SEISMIC_FACTOR: float = 0.7
LRFD_SEISMIC_FACTOR: float = 1.0
SNOW_THRESHOLD_PSF: float = 30.0
KPA_TO_PSF: float = 20.885434233150127
SNOW_EFFECTIVE_FRACTION: float = 0.20
FPX_LOWER_COEFF: float = 0.20
FPX_UPPER_COEFF: float = 0.40
ACCIDENTAL_ECC_RATIO: float = 0.05
TORSION_IRREG_THRESHOLD: float = 1.20
AX_MIN: float = 1.0
AX_MAX: float = 3.0
EQUILIBRIUM_REL_TOL: float = 1e-6

# ASCE 7-16 Table 11.4-1 (Fa) & Table 11.4-2 (Fv) lookup breakpoints
_FA_SS_GRID = (0.25, 0.50, 0.75, 1.00, 1.25, 1.50)
_FA_TABLE: dict[str, tuple[float, ...]] = {
    "A": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "B": (0.9, 0.9, 0.9, 0.9, 0.9, 0.9),
    "C": (1.3, 1.3, 1.2, 1.2, 1.2, 1.2),
    "D": (1.6, 1.4, 1.2, 1.1, 1.0, 1.0),
    "E": (2.4, 1.7, 1.3, 1.1, 0.9, 0.8),  # Note: Ss>=1.0 requires site-specific per 11.4.8
}

_FV_S1_GRID = (0.10, 0.20, 0.30, 0.40, 0.50, 0.60)
_FV_TABLE: dict[str, tuple[float, ...]] = {
    "A": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "B": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "C": (1.5, 1.5, 1.5, 1.5, 1.5, 1.4),
    "D": (2.4, 2.2, 2.0, 1.9, 1.8, 1.7),  # Note: S1>=0.2 requires Sec. 11.4.8 check
    "E": (4.2, 3.3, 2.8, 2.4, 2.2, 2.0),  # Note: S1>=0.2 requires Sec. 11.4.8 check
}

_SDC_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "F": 5}


def _interp_clamped(x: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(len(xs) - 1):
        if xs[i] <= x <= xs[i + 1]:
            t = (x - xs[i]) / (xs[i + 1] - xs[i])
            return ys[i] + t * (ys[i + 1] - ys[i])
    return ys[-1]


def _sdc_from_sds(sds: float, risk_cat: str) -> str:
    is_iv = risk_cat.upper() == "IV"
    if sds < 0.167:
        return "A"
    if sds < 0.33:
        return "C" if is_iv else "B"
    if sds < 0.50:
        return "D" if is_iv else "C"
    return "D"


def _sdc_from_sd1(sd1: float, risk_cat: str) -> str:
    is_iv = risk_cat.upper() == "IV"
    if sd1 < 0.067:
        return "A"
    if sd1 < 0.133:
        return "C" if is_iv else "B"
    if sd1 < 0.20:
        return "D" if is_iv else "C"
    return "D"


def is_light_frame_collector_exempt(system_name: str) -> bool:
    """ASCE 7 Sec. 12.10.2.1 exception: light-frame wood / cold-formed steel shear walls."""
    s = system_name.lower()
    return any(
        k in s
        for k in (
            "light-frame",
            "light frame",
            "wood structural panel",
            "cold-formed steel",
            "cold formed steel",
            "轻木",
            "轻钢",
        )
    )


def calc_seismic_params_and_cs(
    code_cfg: dict[str, Any],
    sys_cfg: dict[str, Any],
    h_n_m: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute Fa, Fv, SDS, SD1, SDC, Sec. 11.4.8 exception status, Ta, and full Cs envelope."""
    site_class = str(code_cfg["site_class"]).upper()
    risk_cat = str(code_cfg.get("risk_cat", "II")).upper()
    ie = float(code_cfg.get("ie", 1.0))
    ss = float(code_cfg["ss"])
    s1 = float(code_cfg["s1"])
    tl_s = float(code_cfg.get("tl_s", 8.0))
    edition = str(code_cfg.get("asce7_edition", "7-16"))

    if "sds" in code_cfg and "sd1" in code_cfg:
        fa = float(code_cfg.get("fa", 1.0))
        fv = float(code_cfg.get("fv", 1.0))
        sds = float(code_cfg["sds"])
        sd1 = float(code_cfg["sd1"])
        sms = 1.5 * sds
        sm1 = 1.5 * sd1
    else:
        if site_class == "F":
            raise ValueError("Site Class F requires site-specific ground motion analysis.")
        fa = _interp_clamped(ss, _FA_SS_GRID, _FA_TABLE[site_class])
        fv = _interp_clamped(s1, _FV_S1_GRID, _FV_TABLE[site_class])
        sms = fa * ss
        sm1 = fv * s1
        sds = (2.0 / 3.0) * sms
        sd1 = (2.0 / 3.0) * sm1

    # SDC determination (ASCE 7 Tables 11.6-1, 11.6-2 & Sec. 11.6 S1 >= 0.75g rule)
    if s1 >= 0.75:
        sdc = "F" if risk_cat == "IV" else "E"
    else:
        sdc_s = _sdc_from_sds(sds, risk_cat)
        sdc_1 = _sdc_from_sd1(sd1, risk_cat)
        sdc = sdc_s if _SDC_ORDER[sdc_s] >= _SDC_ORDER[sdc_1] else sdc_1

    # Period Ta
    ct_si = float(sys_cfg["ct_si"])
    x_exp = float(sys_cfg["x_exp"])
    t_a: float = ct_si * (h_n_m**x_exp)
    t_design = float(sys_cfg.get("t_override_s", t_a))
    t_s = sd1 / sds if sds > 0 else 0.0

    # ASCE 7-16/22 Sec. 11.4.8 exception check for Site Class D/E with S1 >= 0.2
    sec_11_4_8_triggered = site_class in ("D", "E") and s1 >= 0.20
    sec_11_4_8_cs_multiplier = 1.0
    sec_11_4_8_note = "Not triggered."
    if sec_11_4_8_triggered:
        if site_class == "D" and t_design <= 1.5 * t_s:
            sec_11_4_8_cs_multiplier = 1.0
            sec_11_4_8_note = (
                f"Sec. 11.4.8 triggered (Site Class D, S1={s1:.3f}>=0.20), "
                f"Exception 2 satisfied (T={t_design:.4f}s <= 1.5*Ts={1.5 * t_s:.4f}s): "
                "ELF Eq. 12.8-2 allowed without 1.5x Cs amplification."
            )
        else:
            sec_11_4_8_cs_multiplier = 1.5
            sec_11_4_8_note = (
                f"Sec. 11.4.8 triggered (Site Class {site_class}, S1={s1:.3f}>=0.20, "
                f"T={t_design:.4f}s vs 1.5*Ts={1.5 * t_s:.4f}s): "
                "Site-specific analysis required or Exception 2 1.5x Cs upper-bound adjustment applied."
            )

    # Full Cs derivation (ASCE 7 Sec. 12.8.1.1)
    r_factor = float(sys_cfg["R"])
    r_over_ie = r_factor / ie
    cs_base = sds / r_over_ie
    if t_design <= tl_s:
        cs_max = (sd1 / (t_design * r_over_ie)) * sec_11_4_8_cs_multiplier
        cs_max_eq = "Eq. 12.8-3 (T <= TL)"
    else:
        cs_max = ((sd1 * tl_s) / ((t_design**2) * r_over_ie)) * sec_11_4_8_cs_multiplier
        cs_max_eq = "Eq. 12.8-4 (T > TL)"

    cs_min_1 = max(0.044 * sds * ie, 0.01)
    cs_min_2 = (0.5 * s1 / r_over_ie) if s1 >= 0.60 else 0.0
    cs_min = max(cs_min_1, cs_min_2)

    cs_upper_bounded = min(cs_base, cs_max)
    cs_governing = max(cs_upper_bounded, cs_min)

    if abs(cs_governing - cs_min_2) < 1e-12 and cs_min_2 > 0.0:
        governing_eq = "Eq. 12.8-6 (S1 >= 0.6g lower bound)"
    elif abs(cs_governing - cs_min_1) < 1e-12 and cs_min_1 >= cs_upper_bounded:
        governing_eq = "Eq. 12.8-5 (0.044*SDS*Ie >= 0.01 lower bound)"
    elif cs_max < cs_base:
        governing_eq = cs_max_eq
    else:
        governing_eq = "Eq. 12.8-2 (Cs_base = SDS / (R/Ie))"

    site_and_sdc: dict[str, Any] = {
        "asce7_edition": edition,
        "risk_cat": risk_cat,
        "ie": ie,
        "site_class": site_class,
        "ss": ss,
        "s1": s1,
        "tl_s": tl_s,
        "fa": fa,
        "fv": fv,
        "sms": sms,
        "sm1": sm1,
        "sds": sds,
        "sd1": sd1,
        "ts_s": t_s,
        "sdc": sdc,
        "sec_11_4_8_checked": True,
        "sec_11_4_8_triggered": sec_11_4_8_triggered,
        "sec_11_4_8_cs_multiplier": sec_11_4_8_cs_multiplier,
        "sec_11_4_8_note": sec_11_4_8_note,
    }
    cs_derivation: dict[str, Any] = {
        "ta_s": t_a,
        "t_design_s": t_design,
        "R": r_factor,
        "omega_0": float(sys_cfg["omega_0"]),
        "cd": float(sys_cfg["cd"]),
        "rho": float(sys_cfg.get("rho", 1.0)),
        "cs_base": cs_base,
        "cs_max": cs_max,
        "cs_max_eq": cs_max_eq,
        "cs_min_1": cs_min_1,
        "cs_min_2": cs_min_2,
        "cs_min": cs_min,
        "cs_governing": cs_governing,
        "governing_eq": governing_eq,
    }
    return site_and_sdc, cs_derivation


def build_seismic_weights(
    geom: dict[str, Any],
    masses: dict[str, Any],
    walls: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Compute exact W, w_px_X, w_px_Y, snow trigger, and exact Center of Mass (X_cm, Y_cm)."""
    len_x = float(geom["len_x_m"])
    wid_y = float(geom["wid_y_m"])
    h_n = float(geom["h_n_m"])
    h_parapet = float(geom.get("parapet_h_m", 0.0))
    area = len_x * wid_y

    w_roof_dl = float(masses["roof_dl_kpa"]) * area
    snow_pf_kpa = float(masses.get("snow_pf_kpa", 0.0))
    snow_pf_psf = snow_pf_kpa * KPA_TO_PSF
    snow_triggered = snow_pf_psf > SNOW_THRESHOLD_PSF
    w_snow_eff = (SNOW_EFFECTIVE_FRACTION * snow_pf_kpa * area) if snow_triggered else 0.0

    storage_ll_kpa = float(masses.get("storage_ll_kpa", 0.0))
    w_storage_eff = 0.25 * storage_ll_kpa * area

    partition_kpa = float(masses.get("partition_kpa", 0.0))
    w_partition = partition_kpa * area

    point_equip = list(masses.get("point_equip", []))
    w_equip = sum(float(eq["wt_kn"]) for eq in point_equip)

    # Upper-half wall + full parapet weights partitioned by wall orientation
    ext_wall_kpa = float(masses.get("ext_wall_wt_kpa", 0.0))
    h_upper = 0.5 * h_n + h_parapet

    wall_weights_x_parallel: list[tuple[str, float, float, float]] = []
    wall_weights_y_parallel: list[tuple[str, float, float, float]] = []
    for w in walls:
        wdir = str(w["dir"]).upper()
        if "upper_wt_kn" in w:
            wt = float(w["upper_wt_kn"])
        else:
            facade_len = float(w.get("trib_facade_len_m", w["len_m"]))
            wt = ext_wall_kpa * h_upper * facade_len
        wx = float(w.get("x_m", len_x / 2.0))
        wy = float(w.get("y_m", wid_y / 2.0))
        if wdir == "X":
            wall_weights_x_parallel.append((str(w["id"]), wt, wx, wy))
        elif wdir == "Y":
            wall_weights_y_parallel.append((str(w["id"]), wt, wx, wy))
        else:
            raise ValueError(f"Invalid wall dir '{wdir}' for wall '{w['id']}'")

    w_walls_x_inplane = sum(t[1] for t in wall_weights_x_parallel)
    w_walls_y_inplane = sum(t[1] for t in wall_weights_y_parallel)

    w_roof_plane = w_roof_dl + w_snow_eff + w_storage_eff + w_partition + w_equip
    w_total = w_roof_plane + w_walls_x_inplane + w_walls_y_inplane

    # Exact wall-mass partitioning
    w_px_x = w_roof_plane + w_walls_y_inplane
    w_px_y = w_roof_plane + w_walls_x_inplane

    # Exact Center of Mass including point equipment at exact (x, y)
    unif_roof_wt = w_roof_dl + w_snow_eff + w_storage_eff + w_partition
    mx = unif_roof_wt * (len_x / 2.0)
    my = unif_roof_wt * (wid_y / 2.0)
    for eq in point_equip:
        mx += float(eq["wt_kn"]) * float(eq["x_m"])
        my += float(eq["wt_kn"]) * float(eq["y_m"])
    for _, wt, wx, wy in (*wall_weights_x_parallel, *wall_weights_y_parallel):
        mx += wt * wx
        my += wt * wy

    x_cm = mx / w_total
    y_cm = my / w_total

    return {
        "area_m2": area,
        "h_upper_m": h_upper,
        "w_roof_dl_kn": w_roof_dl,
        "snow_pf_kpa": snow_pf_kpa,
        "snow_pf_psf": snow_pf_psf,
        "snow_20pct_triggered": snow_triggered,
        "w_snow_eff_kn": w_snow_eff,
        "w_storage_eff_kn": w_storage_eff,
        "w_partition_kn": w_partition,
        "w_equip_kn": w_equip,
        "w_walls_x_parallel_kn": w_walls_x_inplane,
        "w_walls_y_parallel_kn": w_walls_y_inplane,
        "W_total_kn": w_total,
        "w_px_x_kn": w_px_x,
        "w_px_y_kn": w_px_y,
        "x_cm_m": x_cm,
        "y_cm_m": y_cm,
        "wall_upper_weights_kn": {
            wid: wt for wid, wt, _, _ in (*wall_weights_x_parallel, *wall_weights_y_parallel)
        },
    }


def calc_diaphragm_fpx(
    cs: float,
    w_px: float,
    sds: float,
    ie: float,
    *,
    multi_story_ratio: float | None = None,
) -> dict[str, Any]:
    """ASCE 7 Sec. 12.10.1.1 diaphragm design force Fpx with mandatory [0.2, 0.4]*SDS*Ie*w_px bounds."""
    ratio = cs if multi_story_ratio is None else float(multi_story_ratio)
    fpx_raw = ratio * w_px
    fpx_min = FPX_LOWER_COEFF * sds * ie * w_px
    fpx_max = FPX_UPPER_COEFF * sds * ie * w_px

    if fpx_raw < fpx_min:
        fpx_design = fpx_min
        governed_by = "lower_bound_0.2*SDS*Ie*w_px"
    elif fpx_raw > fpx_max:
        fpx_design = fpx_max
        governed_by = "upper_bound_0.4*SDS*Ie*w_px"
    else:
        fpx_design = fpx_raw
        governed_by = "raw_formula"

    return {
        "w_px_kn": w_px,
        "fpx_raw_kn": fpx_raw,
        "fpx_min_kn": fpx_min,
        "fpx_max_kn": fpx_max,
        "fpx_design_kn": fpx_design,
        "fpx_coeff_eff": fpx_design / w_px if w_px > 0 else 0.0,
        "governed_by": governed_by,
    }


def _solve_simple_beam_diaphragm(
    span_m: float,
    depth_m: float,
    unif_force_kn: float,
    point_forces: Sequence[tuple[float, float]],
) -> dict[str, float]:
    """Exact simply-supported diaphragm shear, unit shear, and chord force with point loads."""
    r_left = 0.5 * unif_force_kn
    r_right = 0.5 * unif_force_kn
    for pos, p in point_forces:
        r_left += p * (span_m - pos) / span_m
        r_right += p * pos / span_m

    q = unif_force_kn / span_m
    stations = sorted({0.0, span_m, *(pos for pos, _ in point_forces)})
    candidates = list(stations)
    for pos_a, pos_b in zip(stations[:-1], stations[1:], strict=True):
        v_just_right = r_left - q * pos_a - sum(p for pos, p in point_forces if pos <= pos_a + 1e-12)
        if q > 1e-12:
            x_zero = pos_a + v_just_right / q
            if pos_a < x_zero < pos_b:
                candidates.append(x_zero)

    m_max = 0.0
    for x in candidates:
        m_x = r_left * x - 0.5 * q * (x**2) - sum(p * (x - pos) for pos, p in point_forces if pos < x)
        if m_x > m_max:
            m_max = m_x

    v_max = max(r_left, r_right)
    return {
        "r_left_kn": r_left,
        "r_right_kn": r_right,
        "v_max_kn": v_max,
        "unit_shear_max_kn_m": v_max / depth_m,
        "moment_max_kn_m": m_max,
        "chord_force_kn": m_max / depth_m,
    }


def _solve_rigid_torsion_dir(
    direction: Literal["X", "Y"],
    f_roof_kn: float,
    cm_perp_m: float,
    l_perp_m: float,
    all_walls: Sequence[dict[str, Any]],
    sdc: str,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Rigid diaphragm distribution with inherent + +-5% accidental eccentricity and Ax check."""
    dir_walls = [w for w in all_walls if str(w["dir"]).upper() == direction]
    ortho_walls = [w for w in all_walls if str(w["dir"]).upper() != direction]

    perp_key = "x_m" if direction == "Y" else "y_m"
    ortho_key = "y_m" if direction == "Y" else "x_m"

    sum_k = sum(float(w["rel_k"]) for w in dir_walls)
    cr_perp = sum(float(w["rel_k"]) * float(w[perp_key]) for w in dir_walls) / sum_k

    sum_k_ortho = sum(float(w["rel_k"]) for w in ortho_walls)
    cr_ortho = (
        sum(float(w["rel_k"]) * float(w[ortho_key]) for w in ortho_walls) / sum_k_ortho
        if sum_k_ortho > 0
        else 0.0
    )

    j_torsion = sum(float(w["rel_k"]) * ((float(w[perp_key]) - cr_perp) ** 2) for w in dir_walls)
    j_torsion += sum(float(w["rel_k"]) * ((float(w[ortho_key]) - cr_ortho) ** 2) for w in ortho_walls)

    e_inherent = cm_perp_m - cr_perp
    e_acc = ACCIDENTAL_ECC_RATIO * l_perp_m

    min_coord = min(float(w[perp_key]) for w in dir_walls)
    max_coord = max(float(w[perp_key]) for w in dir_walls)

    max_ratio = 1.0
    for sign in (-1.0, 1.0):
        mt = f_roof_kn * (e_inherent + sign * e_acc)
        theta = mt / j_torsion if j_torsion > 1e-12 else 0.0
        delta_direct = f_roof_kn / sum_k
        d_left = abs(delta_direct + theta * (min_coord - cr_perp))
        d_right = abs(delta_direct + theta * (max_coord - cr_perp))
        d_avg = 0.5 * (d_left + d_right)
        d_max = max(d_left, d_right)
        ratio = d_max / d_avg if d_avg > 1e-12 else 1.0
        max_ratio = max(max_ratio, ratio)

    torsional_irregular = max_ratio > TORSION_IRREG_THRESHOLD
    sdc_requires_ax = _SDC_ORDER[sdc] >= _SDC_ORDER["C"]
    if torsional_irregular and sdc_requires_ax:
        ax = min(AX_MAX, max(AX_MIN, (max_ratio / TORSION_IRREG_THRESHOLD) ** 2))
    else:
        ax = 1.0

    wall_roof_shares: dict[str, float] = {}
    for w in dir_walls:
        k_i = float(w["rel_k"])
        r_i = float(w[perp_key]) - cr_perp
        v_direct = f_roof_kn * (k_i / sum_k)
        v_best = v_direct
        for sign in (-1.0, 1.0):
            mt = f_roof_kn * (e_inherent + sign * ax * e_acc)
            v_tors = (mt * k_i * r_i / j_torsion) if j_torsion > 1e-12 else 0.0
            v_cand = v_direct + max(0.0, v_tors)  # No negative-torsion reduction
            if v_cand > v_best:
                v_best = v_cand
        wall_roof_shares[str(w["id"])] = v_best

    meta: dict[str, Any] = {
        "cr_perp_m": cr_perp,
        "e_inherent_m": e_inherent,
        "e_acc_m": e_acc,
        "delta_max_over_avg": max_ratio,
        "torsional_irregular": torsional_irregular,
        "ax": ax,
    }
    return wall_roof_shares, meta


def solve_t28_seismic(data: dict[str, Any]) -> dict[str, Any]:
    """End-to-end ASCE 7 seismic diaphragm & shear wall solver (zero hardcoded task values)."""
    code_cfg = data["code"]
    sys_cfg = data["system"]
    geom = data["geometry"]
    masses = data["masses"]
    walls = data["shear_walls"]

    site_and_sdc, cs_derivation = calc_seismic_params_and_cs(code_cfg, sys_cfg, float(geom["h_n_m"]))
    weights = build_seismic_weights(geom, masses, walls)

    cs = float(cs_derivation["cs_governing"])
    sds = float(site_and_sdc["sds"])
    ie = float(site_and_sdc["ie"])
    sdc = str(site_and_sdc["sdc"])
    rho = float(cs_derivation["rho"])
    omega_0 = float(cs_derivation["omega_0"])

    v_base_total = cs * float(weights["W_total_kn"])

    # Diaphragm design force Fpx (ASCE 7 Sec. 12.10.1.1) — isolated from ELF V
    fpx_x = calc_diaphragm_fpx(cs, float(weights["w_px_x_kn"]), sds, ie)
    fpx_y = calc_diaphragm_fpx(cs, float(weights["w_px_y_kn"]), sds, ie)

    point_equip = masses.get("point_equip", [])
    unif_wt_y = float(weights["w_px_y_kn"]) - float(weights["w_equip_kn"])
    unif_wt_x = float(weights["w_px_x_kn"]) - float(weights["w_equip_kn"])

    diaph_y_beam = _solve_simple_beam_diaphragm(
        span_m=float(geom["len_x_m"]),
        depth_m=float(geom["wid_y_m"]),
        unif_force_kn=float(fpx_y["fpx_coeff_eff"]) * unif_wt_y,
        point_forces=[(float(e["x_m"]), float(fpx_y["fpx_coeff_eff"]) * float(e["wt_kn"])) for e in point_equip],
    )
    diaph_x_beam = _solve_simple_beam_diaphragm(
        span_m=float(geom["wid_y_m"]),
        depth_m=float(geom["len_x_m"]),
        unif_force_kn=float(fpx_x["fpx_coeff_eff"]) * unif_wt_x,
        point_forces=[(float(e["y_m"]), float(fpx_x["fpx_coeff_eff"]) * float(e["wt_kn"])) for e in point_equip],
    )

    # Main LFRS (ELF) roof-level force delivered to shear walls (uses Cs * w_px, NOT clipped Fpx)
    f_roof_elf_y = cs * float(weights["w_px_y_kn"])
    f_roof_elf_x = cs * float(weights["w_px_x_kn"])

    diaph_type = str(geom.get("diaphragm_type", "Flexible")).strip().lower()
    torsion_summary: dict[str, Any] = {
        "diaphragm_type": geom.get("diaphragm_type", "Flexible"),
        "checked": True,
        "ax_x": 1.0,
        "ax_y": 1.0,
        "details": {},
    }

    roof_shares_elf: dict[str, float] = {}
    if diaph_type == "flexible":
        y_walls = sorted([w for w in walls if str(w["dir"]).upper() == "Y"], key=lambda w: float(w["x_m"]))
        x_walls = sorted([w for w in walls if str(w["dir"]).upper() == "X"], key=lambda w: float(w["y_m"]))

        elf_y_beam = _solve_simple_beam_diaphragm(
            span_m=float(geom["len_x_m"]),
            depth_m=float(geom["wid_y_m"]),
            unif_force_kn=cs * unif_wt_y,
            point_forces=[(float(e["x_m"]), cs * float(e["wt_kn"])) for e in point_equip],
        )
        elf_x_beam = _solve_simple_beam_diaphragm(
            span_m=float(geom["wid_y_m"]),
            depth_m=float(geom["len_x_m"]),
            unif_force_kn=cs * unif_wt_x,
            point_forces=[(float(e["y_m"]), cs * float(e["wt_kn"])) for e in point_equip],
        )
        roof_shares_elf[str(y_walls[0]["id"])] = elf_y_beam["r_left_kn"]
        roof_shares_elf[str(y_walls[-1]["id"])] = elf_y_beam["r_right_kn"]
        roof_shares_elf[str(x_walls[0]["id"])] = elf_x_beam["r_left_kn"]
        roof_shares_elf[str(x_walls[-1]["id"])] = elf_x_beam["r_right_kn"]
    else:
        shares_y, meta_y = _solve_rigid_torsion_dir(
            "Y", f_roof_elf_y, float(weights["x_cm_m"]), float(geom["len_x_m"]), walls, sdc
        )
        shares_x, meta_x = _solve_rigid_torsion_dir(
            "X", f_roof_elf_x, float(weights["y_cm_m"]), float(geom["wid_y_m"]), walls, sdc
        )
        roof_shares_elf.update(shares_y)
        roof_shares_elf.update(shares_x)
        torsion_summary["ax_x"] = meta_x["ax"]
        torsion_summary["ax_y"] = meta_y["ax"]
        torsion_summary["details"] = {"X": meta_x, "Y": meta_y}

    wall_results: list[dict[str, Any]] = []
    h_n = float(geom["h_n_m"])
    for w in walls:
        wid = str(w["id"])
        wdir = str(w["dir"]).upper()
        w_self_upper = float(weights["wall_upper_weights_kn"][wid])
        v_roof = roof_shares_elf[wid]
        v_self = cs * w_self_upper
        q_e = v_roof + v_self
        v_lrfd = LRFD_SEISMIC_FACTOR * rho * q_e
        v_asd = ASD_SEISMIC_FACTOR * rho * q_e
        m_ot_qe = v_roof * h_n + v_self * (0.75 * h_n)

        line_len = float(geom["wid_y_m"]) if wdir == "Y" else float(geom["len_x_m"])
        wall_len = float(w["len_m"])
        opening_len = max(0.0, line_len - wall_len)
        v_diaph_line = (
            (float(fpx_y["fpx_design_kn"]) / f_roof_elf_y) * v_roof
            if (wdir == "Y" and f_roof_elf_y > 0)
            else ((float(fpx_x["fpx_design_kn"]) / f_roof_elf_x) * v_roof if f_roof_elf_x > 0 else 0.0)
        )
        f_coll_qe = (v_diaph_line / line_len) * opening_len if opening_len > 0 else 0.0

        wall_results.append(
            {
                "id": wid,
                "dir": wdir,
                "len_m": wall_len,
                "v_roof_elf_kn": v_roof,
                "w_wall_inplane_upper_kn": w_self_upper,
                "self_inertia_kn": v_self,
                "q_e_kn": q_e,
                "v_lrfd_kn": v_lrfd,
                "v_asd_kn": v_asd,
                "unit_shear_lrfd_kn_m": v_lrfd / wall_len,
                "unit_shear_asd_kn_m": v_asd / wall_len,
                "m_ot_qe_kn_m": m_ot_qe,
                "collector_opening_m": opening_len,
                "collector_qe_kn": f_coll_qe,
            }
        )

    light_exempt = is_light_frame_collector_exempt(str(sys_cfg["name"]))
    sdc_c_or_higher = _SDC_ORDER[sdc] >= _SDC_ORDER["C"]
    omega_applied = sdc_c_or_higher and (not light_exempt)
    coll_factor = omega_0 if omega_applied else 1.0
    for wr in wall_results:
        wr["collector_lrfd_kn"] = LRFD_SEISMIC_FACTOR * coll_factor * float(wr["collector_qe_kn"])
        wr["collector_asd_kn"] = ASD_SEISMIC_FACTOR * coll_factor * float(wr["collector_qe_kn"])

    ev_coeff = 0.2 * sds
    overturning = {
        "ev_coeff": ev_coeff,
        "lrfd_dead_factor": 0.9 - ev_coeff,
        "asd_dead_factor": 0.6 - 0.7 * ev_coeff,
    }

    sum_qe_x = sum(float(w["q_e_kn"]) for w in wall_results if w["dir"] == "X")
    sum_qe_y = sum(float(w["q_e_kn"]) for w in wall_results if w["dir"] == "Y")
    sum_direct_x = f_roof_elf_x + sum(float(w["self_inertia_kn"]) for w in wall_results if w["dir"] == "X")
    sum_direct_y = f_roof_elf_y + sum(float(w["self_inertia_kn"]) for w in wall_results if w["dir"] == "Y")
    ref_x = sum_qe_x if diaph_type == "flexible" else sum_direct_x
    ref_y = sum_qe_y if diaph_type == "flexible" else sum_direct_y

    equilibrium = {
        "V_base_kn": v_base_total,
        "sum_qe_x_kn": sum_qe_x,
        "sum_qe_y_kn": sum_qe_y,
        "rel_err_x": abs(ref_x - v_base_total) / v_base_total,
        "rel_err_y": abs(ref_y - v_base_total) / v_base_total,
    }

    return {
        "site_and_sdc": site_and_sdc,
        "cs_derivation": cs_derivation,
        "weights": weights,
        "base_shear_kn": v_base_total,
        "diaphragm": {
            "X": {**fpx_x, **diaph_x_beam},
            "Y": {**fpx_y, **diaph_y_beam},
        },
        "collectors": {
            "sdc_requires_omega0": sdc_c_or_higher,
            "light_frame_exempt": light_exempt,
            "omega_0_applied": omega_applied,
            "effective_collector_factor": coll_factor,
        },
        "torsion": torsion_summary,
        "overturning": overturning,
        "factors": {
            "lrfd_seismic_factor": LRFD_SEISMIC_FACTOR,
            "asd_seismic_factor": ASD_SEISMIC_FACTOR,
            "rho": rho,
            "omega_0": omega_0,
        },
        "shear_walls": wall_results,
        "equilibrium": equilibrium,
    }


def compare_wind_vs_seismic_envelope(
    seismic_wall_qe_kn: float,
    wind_wall_w_kn: float,
    rho: float = 1.0,
) -> dict[str, Any]:
    """Member-by-member Wind (T27) vs Seismic (T28) envelope: LRFD 1.0W vs 1.0E, ASD 0.6W vs 0.7E."""
    lrfd_w = 1.0 * wind_wall_w_kn
    lrfd_e = 1.0 * rho * seismic_wall_qe_kn
    asd_w = 0.6 * wind_wall_w_kn
    asd_e = 0.7 * rho * seismic_wall_qe_kn
    return {
        "lrfd_wind_kn": lrfd_w,
        "lrfd_seismic_kn": lrfd_e,
        "lrfd_governing": "Seismic (1.0E)" if lrfd_e >= lrfd_w else "Wind (1.0W)",
        "lrfd_design_kn": max(lrfd_w, lrfd_e),
        "asd_wind_kn": asd_w,
        "asd_seismic_kn": asd_e,
        "asd_governing": "Seismic (0.7E)" if asd_e >= asd_w else "Wind (0.6W)",
        "asd_design_kn": max(asd_w, asd_e),
    }
