from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from ple.planner.dag import WorkDAG, WorkNode

GAMMA_W_KPA_M = 9.81


@dataclass(frozen=True)
class FootingSpec:
    B_m: float
    L_m: float
    Df_m: float
    rigid: bool = True
    rigid_factor: float = 0.80
    p_sustained_kn: float | None = None
    q_gross_kpa: float | None = None
    q_net_kpa: float | None = None
    surcharge_kpa: float = 0.0
    adjacent_footings: tuple[tuple[float, float, float, float, float], ...] = ()
    # tuple of (dx_m, dy_m, B_adj_m, L_adj_m, q_net_adj_kpa)


@dataclass(frozen=True)
class SoilLayer:
    name: str
    z_top_m: float
    z_bot_m: float
    gamma_kpa_m: float
    gamma_sat_kpa_m: float
    compressible: bool
    e0: float | None = None
    cc: float | None = None
    cr: float | None = None
    is_modified_ratio: bool = False  # True -> cc/cr already divided by (1+e0)
    ocr_mode: Literal["constant_sigma_p", "constant_ocr", "constant_pop"] = "constant_sigma_p"
    sigma_p_kpa: float | None = None
    ocr: float | None = None
    pop_kpa: float | None = None
    cv_m2_yr: float | None = None
    drainage: Literal["double", "single"] = "double"
    eu_kpa: float | None = None
    nu_u: float = 0.5
    skempton_mu: float = 1.0
    c_alpha: float = 0.0


@dataclass(frozen=True)
class SettlementConfig:
    footing: FootingSpec
    gwt_depth_m: float
    layers: tuple[SoilLayer, ...]
    max_total_mm: float = 25.4
    stress_method: Literal["Boussinesq_center", "2to1"] = "Boussinesq_center"
    gamma_w_kpa_m: float = GAMMA_W_KPA_M
    construction_time_yr: float = 0.5
    design_life_yr: float = 50.0


@dataclass(frozen=True)
class SublayerRow:
    index: int
    layer_name: str
    z_top_m: float
    z_bot_m: float
    z_mid_m: float
    thickness_m: float
    sigma_v0_eff_kpa: float
    sigma_p_kpa: float
    influence_I: float
    delta_sigma_bouss_kpa: float
    delta_sigma_2to1_kpa: float
    delta_sigma_used_kpa: float
    sigma_vf_eff_kpa: float
    regime: Literal["NC", "OC1", "OC2"]
    delta_sc_mm: float


@dataclass
class SettlementResult:
    q_gross_kpa: float
    sigma_v0_base_kpa: float
    q_net_kpa: float
    sublayers: list[SublayerRow]
    sc_1d_flex_mm: float
    sc_design_mm: float
    se_mm: float
    ss_mm: float
    s_total_mm: float
    limit_mm: float
    verdict: Literal["PASS", "FAIL"]
    margin_mm: float
    time_rate: dict[str, Any] = field(default_factory=dict)
    convergence: dict[str, Any] = field(default_factory=dict)
    sensitivity: dict[str, Any] = field(default_factory=dict)
    remediation: list[dict[str, Any]] = field(default_factory=list)


def boussinesq_rect_corner_I(m: float, n: float) -> float:
    """Exact Fadum/Newmark Boussinesq influence factor at corner of m*z by n*z rectangle.

    Handles shallow-depth continuous arctan branch: adds pi when m^2 + n^2 - m^2*n^2 + 1 < 0.
    """
    if m < 0.0 or n < 0.0:
        raise ValueError(f"m and n must be non-negative, got m={m}, n={n}")
    if m == 0.0 or n == 0.0:
        return 0.0
    m2 = m * m
    n2 = n * n
    s = m2 + n2 + 1.0
    sqrt_s = math.sqrt(s)
    num = 2.0 * m * n * sqrt_s
    term1 = (num / (s + m2 * n2)) * ((m2 + n2 + 2.0) / s)
    denom_atan = m2 + n2 - m2 * n2 + 1.0
    angle = math.atan2(num, denom_atan)  # Guaranteed in [0, pi] since num >= 0
    if angle < 0.0:
        angle += math.pi
    I_val = (term1 + angle) / (4.0 * math.pi)
    if not (0.0 <= I_val <= 0.25 + 1e-12):
        raise AssertionError(f"Influence factor out of bounds [0, 0.25]: {I_val}")
    return min(0.25, max(0.0, I_val))


def boussinesq_center_I(B_m: float, L_m: float, z_b: float) -> float:
    """Total influence factor 4*I_corner under the center of B x L rectangular footing."""
    if z_b <= 0.0:
        return 1.0
    m = (B_m / 2.0) / z_b
    n = (L_m / 2.0) / z_b
    return 4.0 * boussinesq_rect_corner_I(m, n)


def stress_2to1_kpa(q_net_kpa: float, B_m: float, L_m: float, z_b: float) -> float:
    if z_b < 0.0:
        return 0.0
    return q_net_kpa * (B_m * L_m) / ((B_m + z_b) * (L_m + z_b))


def effective_vertical_stress_kpa(
    z_m: float,
    layers: tuple[SoilLayer, ...],
    gwt_depth_m: float,
    gamma_w: float = GAMMA_W_KPA_M,
) -> float:
    """Piecewise exact integration of initial effective vertical stress sigma'_v0(z)."""
    if z_m <= 0.0:
        return 0.0
    sigma_eff = 0.0
    for layer in sorted(layers, key=lambda item: item.z_top_m):
        if z_m <= layer.z_top_m:
            break
        seg_bot = min(z_m, layer.z_bot_m)
        seg_top = layer.z_top_m
        if seg_bot <= seg_top:
            continue
        # Split at GWT if water table intersects this segment
        if seg_top < gwt_depth_m < seg_bot:
            sigma_eff += layer.gamma_kpa_m * (gwt_depth_m - seg_top)
            gamma_buoy = layer.gamma_sat_kpa_m - gamma_w
            sigma_eff += gamma_buoy * (seg_bot - gwt_depth_m)
        elif seg_bot <= gwt_depth_m:
            sigma_eff += layer.gamma_kpa_m * (seg_bot - seg_top)
        else:
            gamma_buoy = layer.gamma_sat_kpa_m - gamma_w
            sigma_eff += gamma_buoy * (seg_bot - seg_top)
    return sigma_eff


def resolve_q_net(cfg: SettlementConfig) -> tuple[float, float, float]:
    """Return (q_gross_kpa, sigma_v0_base_kpa, q_net_kpa) with mandatory excavation unloading."""
    f = cfg.footing
    sigma_v0_base = effective_vertical_stress_kpa(
        f.Df_m, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
    )
    if f.q_gross_kpa is not None:
        q_gross = f.q_gross_kpa
    elif f.p_sustained_kn is not None:
        q_gross = f.p_sustained_kn / (f.B_m * f.L_m)
    else:
        raise ValueError("Either q_gross_kpa or p_sustained_kn must be provided")

    q_net = f.q_net_kpa if f.q_net_kpa is not None else q_gross - sigma_v0_base + f.surcharge_kpa
    return q_gross, sigma_v0_base, q_net


def _sigma_p_at(layer: SoilLayer, sigma_v0_eff: float, sigma_p_scale: float = 1.0) -> float:
    if layer.ocr_mode == "constant_sigma_p":
        if layer.sigma_p_kpa is None:
            raise ValueError(f"Layer '{layer.name}' missing sigma_p_kpa")
        base_sp = layer.sigma_p_kpa
    elif layer.ocr_mode == "constant_ocr":
        if layer.ocr is None:
            raise ValueError(f"Layer '{layer.name}' missing ocr")
        base_sp = layer.ocr * sigma_v0_eff
    elif layer.ocr_mode == "constant_pop":
        if layer.pop_kpa is None:
            raise ValueError(f"Layer '{layer.name}' missing pop_kpa")
        base_sp = sigma_v0_eff + layer.pop_kpa
    else:
        raise ValueError(f"Unsupported ocr_mode: {layer.ocr_mode}")
    return max(1e-6, base_sp * sigma_p_scale)


def _sublayer_settlement_mm(
    H_m: float,
    sigma_v0: float,
    sigma_p: float,
    sigma_vf: float,
    layer: SoilLayer,
) -> tuple[Literal["NC", "OC1", "OC2"], float]:
    """Terzaghi 3-regime 1D consolidation settlement using MANDATORY base-10 log10."""
    if sigma_vf <= sigma_v0 or H_m <= 0.0:
        return ("OC1", 0.0)
    if layer.cc is None or layer.cr is None:
        raise ValueError(f"Compressible layer '{layer.name}' missing cc/cr")

    if layer.is_modified_ratio:
        cc_eps = layer.cc
        cr_eps = layer.cr
    else:
        if layer.e0 is None:
            raise ValueError(f"Layer '{layer.name}' requires e0 when is_modified_ratio=False")
        denom = 1.0 + layer.e0
        cc_eps = layer.cc / denom
        cr_eps = layer.cr / denom

    if sigma_v0 >= sigma_p - 1e-9:
        regime: Literal["NC", "OC1", "OC2"] = "NC"
        sc_m = cc_eps * H_m * math.log10(sigma_vf / sigma_v0)
    elif sigma_vf <= sigma_p + 1e-9:
        regime = "OC1"
        sc_m = cr_eps * H_m * math.log10(sigma_vf / sigma_v0)
    else:
        regime = "OC2"
        sc_m = cr_eps * H_m * math.log10(sigma_p / sigma_v0) + cc_eps * H_m * math.log10(
            sigma_vf / sigma_p
        )
    return regime, sc_m * 1000.0


def integrate_consolidation(
    cfg: SettlementConfig,
    dz_m: float = 0.25,
    sigma_p_scale: float = 1.0,
) -> tuple[list[SublayerRow], float, float]:
    """Integrate 1D primary consolidation settlement across all compressible layers below Df.

    Returns (sublayer_rows, sc_1d_flex_mm, sc_3d_weighted_mm).
    """
    _, _, q_net = resolve_q_net(cfg)
    f = cfg.footing
    rows: list[SublayerRow] = []
    idx = 0
    sc_1d_total = 0.0
    sc_3d_total = 0.0

    for layer in sorted(cfg.layers, key=lambda item: item.z_top_m):
        if not layer.compressible:
            continue
        z_start = max(layer.z_top_m, f.Df_m)
        z_end = layer.z_bot_m
        if z_end <= z_start:
            continue

        # Mandatory node insertion at GWT if GWT cuts through compressible layer
        breakpoints = [z_start]
        if z_start < cfg.gwt_depth_m < z_end:
            breakpoints.append(cfg.gwt_depth_m)
        breakpoints.append(z_end)

        for seg_a, seg_b in zip(breakpoints[:-1], breakpoints[1:], strict=True):
            n_sub = max(1, int(math.ceil((seg_b - seg_a) / dz_m)))
            step = (seg_b - seg_a) / n_sub
            for k in range(n_sub):
                zt = seg_a + k * step
                zb_layer = zt + step
                zm = 0.5 * (zt + zb_layer)
                depth_below_base = zm - f.Df_m

                sigma_v0 = effective_vertical_stress_kpa(
                    zm, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
                )
                sigma_p = _sigma_p_at(layer, sigma_v0, sigma_p_scale=sigma_p_scale)
                I_total = boussinesq_center_I(f.B_m, f.L_m, depth_below_base)
                d_bouss = q_net * I_total
                d_2to1 = stress_2to1_kpa(q_net, f.B_m, f.L_m, depth_below_base)
                d_used = d_bouss if cfg.stress_method == "Boussinesq_center" else d_2to1
                sigma_vf = sigma_v0 + d_used

                regime, d_sc_mm = _sublayer_settlement_mm(step, sigma_v0, sigma_p, sigma_vf, layer)
                idx += 1
                rows.append(
                    SublayerRow(
                        index=idx,
                        layer_name=layer.name,
                        z_top_m=zt,
                        z_bot_m=zb_layer,
                        z_mid_m=zm,
                        thickness_m=step,
                        sigma_v0_eff_kpa=sigma_v0,
                        sigma_p_kpa=sigma_p,
                        influence_I=I_total / 4.0,
                        delta_sigma_bouss_kpa=d_bouss,
                        delta_sigma_2to1_kpa=d_2to1,
                        delta_sigma_used_kpa=d_used,
                        sigma_vf_eff_kpa=sigma_vf,
                        regime=regime,
                        delta_sc_mm=d_sc_mm,
                    )
                )
                sc_1d_total += d_sc_mm
                sc_3d_total += d_sc_mm * layer.skempton_mu

    return rows, sc_1d_total, sc_3d_total


def terzaghi_U_series(Tv: float, n_terms: int = 100) -> float:
    """Exact Terzaghi 1D degree of consolidation U(Tv) in [0, 1]."""
    if Tv <= 0.0:
        return 0.0
    summation = 0.0
    for m in range(n_terms):
        M = 0.5 * math.pi * (2 * m + 1)
        term = (2.0 / (M * M)) * math.exp(-(M * M) * Tv)
        summation += term
        if term < 1e-14:
            break
    return min(1.0, max(0.0, 1.0 - summation))


def invert_terzaghi_Tv(target_U: float) -> float:
    """Bisection inversion of Terzaghi series for exact Tv(U)."""
    if not (0.0 < target_U < 1.0):
        raise ValueError("target_U must be in (0, 1)")
    lo, hi = 0.0, 5.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if terzaghi_U_series(mid) < target_U:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def estimate_immediate_settlement_mm(cfg: SettlementConfig, q_net_kpa: float) -> float:
    """Janbu / elastic immediate settlement Se = mu0 * mu1 * q_net * B / Eu (undrained)."""
    f = cfg.footing
    comp_layers = [item for item in cfg.layers if item.compressible and item.z_bot_m > f.Df_m]
    if not comp_layers or comp_layers[0].eu_kpa is None or q_net_kpa <= 0.0:
        return 0.0
    primary = comp_layers[0]
    assert primary.eu_kpa is not None
    H_clay = sum(max(0.0, item.z_bot_m - max(item.z_top_m, f.Df_m)) for item in comp_layers)
    # Christian-Carrier / Janbu smooth approximations for square/rectangular footings (nu=0.5)
    df_over_b = f.Df_m / f.B_m
    h_over_b = H_clay / f.B_m
    mu0 = max(0.85, 1.0 - 0.06 * min(df_over_b, 2.5))
    mu1 = min(0.75, 0.35 + 0.14 * math.log10(max(1.0, h_over_b) + 1.0) * 1.8)
    se_m = mu0 * mu1 * q_net_kpa * f.B_m / primary.eu_kpa
    return se_m * 1000.0


def mesh_convergence_study(
    cfg: SettlementConfig,
    step_sizes_m: tuple[float, ...] = (1.0, 0.5, 0.1, 0.02),
) -> dict[str, Any]:
    results_by_dz: dict[str, float] = {}
    for dz in step_sizes_m:
        _, sc_1d, _ = integrate_consolidation(cfg, dz_m=dz)
        results_by_dz[f"{dz:.2f}m"] = round(sc_1d, 4)

    ref_05 = results_by_dz["0.50m"]
    ref_01 = results_by_dz["0.10m"]
    ref_002 = results_by_dz["0.02m"]
    rel_05_vs_01_pct = abs(ref_05 - ref_01) / max(ref_01, 1e-9) * 100.0
    rel_01_vs_002_pct = abs(ref_01 - ref_002) / max(ref_002, 1e-9) * 100.0
    return {
        "sc_1d_mm_by_dz": results_by_dz,
        "rel_diff_0.5_vs_0.1_pct": round(rel_05_vs_01_pct, 4),
        "rel_diff_0.1_vs_0.02_pct": round(rel_01_vs_002_pct, 4),
        "converged_lt_0_2_pct": rel_05_vs_01_pct < 0.2,
    }


def solve_footing_settlement(cfg: SettlementConfig, dz_m: float = 0.25) -> SettlementResult:
    q_gross, sigma_v0_base, q_net = resolve_q_net(cfg)
    rows, sc_1d_flex, sc_3d_flex = integrate_consolidation(cfg, dz_m=dz_m)
    rigid_mult = cfg.footing.rigid_factor if cfg.footing.rigid else 1.0
    sc_design = sc_3d_flex * rigid_mult
    se_mm = estimate_immediate_settlement_mm(cfg, q_net)

    # Time-rate consolidation for primary compressible layer
    comp_layers = [
        item for item in cfg.layers if item.compressible and item.z_bot_m > cfg.footing.Df_m
    ]
    time_rate: dict[str, Any] = {}
    ss_mm = 0.0
    if comp_layers and comp_layers[0].cv_m2_yr:
        H_total = sum(
            max(0.0, item.z_bot_m - max(item.z_top_m, cfg.footing.Df_m)) for item in comp_layers
        )
        H_dr = H_total / 2.0 if comp_layers[0].drainage == "double" else H_total
        cv = comp_layers[0].cv_m2_yr
        tv_50 = invert_terzaghi_Tv(0.50)
        tv_90 = invert_terzaghi_Tv(0.90)
        t_50 = tv_50 * (H_dr**2) / cv
        t_90 = tv_90 * (H_dr**2) / cv
        schedule: dict[str, dict[str, float]] = {}
        for t_yr in (0.5, 1.0, 2.0, 5.0, 10.0, 50.0):
            tv = cv * t_yr / (H_dr**2)
            U = terzaghi_U_series(tv)
            schedule[f"{t_yr}yr"] = {
                "Tv": round(tv, 4),
                "U_pct": round(U * 100.0, 2),
                "sc_completed_mm": round(sc_design * U, 2),
                "sc_residual_mm": round(sc_design * (1.0 - U), 2),
            }
        u_const = terzaghi_U_series(cv * cfg.construction_time_yr / (H_dr**2))
        time_rate = {
            "H_dr_m": H_dr,
            "cv_m2_yr": cv,
            "t_50_yr": round(t_50, 3),
            "t_90_yr": round(t_90, 3),
            "construction_completed_mm": round(se_mm + sc_design * u_const, 2),
            "post_construction_residual_mm": round(sc_design * (1.0 - u_const), 2),
            "schedule": schedule,
        }
        if comp_layers[0].c_alpha > 0.0 and cfg.design_life_yr > t_90:
            e0 = comp_layers[0].e0 or 0.0
            ss_mm = (
                (comp_layers[0].c_alpha / (1.0 + e0))
                * H_total
                * math.log10(cfg.design_life_yr / t_90)
                * 1000.0
            )

    s_total = se_mm + sc_design + ss_mm
    verdict: Literal["PASS", "FAIL"] = "PASS" if s_total <= cfg.max_total_mm else "FAIL"
    margin = cfg.max_total_mm - s_total

    # Sensitivity: sigma'_p +/- 15% and GWT drawdown 1.0 m
    _, _, sc_sp_low = integrate_consolidation(cfg, dz_m=dz_m, sigma_p_scale=0.85)
    _, _, sc_sp_high = integrate_consolidation(cfg, dz_m=dz_m, sigma_p_scale=1.15)
    sc_sp_low_d = sc_sp_low * rigid_mult
    sc_sp_high_d = sc_sp_high * rigid_mult
    cliff_ratio = sc_sp_low_d / max(sc_sp_high_d, 1e-6)
    sensitivity = {
        "sigma_p_minus_15pct_total_mm": round(se_mm + sc_sp_low_d + ss_mm, 2),
        "sigma_p_plus_15pct_total_mm": round(se_mm + sc_sp_high_d + ss_mm, 2),
        "cliff_sensitivity_ratio": round(cliff_ratio, 3),
        "in_preconsolidation_cliff_zone": cliff_ratio >= 1.5,
        "flexible_center_total_mm": round(se_mm + sc_3d_flex + ss_mm, 2),
        "rigid_avg_total_mm": round(s_total, 2),
    }

    remediation: list[dict[str, Any]] = []
    if verdict == "FAIL":
        remediation = _compute_remediation_options(cfg, dz_m=max(dz_m, 0.25))

    return SettlementResult(
        q_gross_kpa=round(q_gross, 3),
        sigma_v0_base_kpa=round(sigma_v0_base, 3),
        q_net_kpa=round(q_net, 3),
        sublayers=rows,
        sc_1d_flex_mm=round(sc_1d_flex, 3),
        sc_design_mm=round(sc_design, 3),
        se_mm=round(se_mm, 3),
        ss_mm=round(ss_mm, 3),
        s_total_mm=round(s_total, 3),
        limit_mm=cfg.max_total_mm,
        verdict=verdict,
        margin_mm=round(margin, 3),
        time_rate=time_rate,
        convergence=mesh_convergence_study(cfg),
        sensitivity=sensitivity,
        remediation=remediation,
    )


def _compute_remediation_options(
    cfg: SettlementConfig, dz_m: float = 0.25
) -> list[dict[str, Any]]:
    """Quantitatively size footing widening & compensated foundation deepening when FAIL."""
    options: list[dict[str, Any]] = []
    f = cfg.footing
    p_load = (
        f.p_sustained_kn
        if f.p_sustained_kn is not None
        else (f.q_gross_kpa or 0.0) * f.B_m * f.L_m
    )

    # Option 1: Widen square/proportional footing B x L
    for scale in (1.25, 1.5, 2.0, 2.5, 3.0):
        B_new = round(f.B_m * scale, 2)
        L_new = round(f.L_m * scale, 2)
        q_gross_new = p_load / (B_new * L_new)
        new_f = FootingSpec(
            B_m=B_new,
            L_m=L_new,
            Df_m=f.Df_m,
            rigid=f.rigid,
            rigid_factor=f.rigid_factor,
            p_sustained_kn=p_load,
            q_gross_kpa=q_gross_new,
        )
        new_cfg = SettlementConfig(
            footing=new_f,
            gwt_depth_m=cfg.gwt_depth_m,
            layers=cfg.layers,
            max_total_mm=cfg.max_total_mm,
            stress_method=cfg.stress_method,
        )
        _, _, q_net_new = resolve_q_net(new_cfg)
        _, _, sc_3d = integrate_consolidation(new_cfg, dz_m=dz_m)
        s_est = estimate_immediate_settlement_mm(new_cfg, q_net_new) + sc_3d * (
            f.rigid_factor if f.rigid else 1.0
        )
        if s_est <= cfg.max_total_mm or scale == 3.0:
            options.append(
                {
                    "option": f"Widen footing to {B_new}m x {L_new}m",
                    "q_net_kpa": round(q_net_new, 2),
                    "s_total_mm": round(s_est, 2),
                    "meets_limit": s_est <= cfg.max_total_mm,
                }
            )
            if s_est <= cfg.max_total_mm:
                break

    # Option 2: Compensated foundation (deepen Df by +1.0 m and +2.0 m)
    for add_df in (1.0, 2.0):
        df_new = round(f.Df_m + add_df, 2)
        new_f = FootingSpec(
            B_m=f.B_m,
            L_m=f.L_m,
            Df_m=df_new,
            rigid=f.rigid,
            rigid_factor=f.rigid_factor,
            p_sustained_kn=p_load,
            q_gross_kpa=f.q_gross_kpa,
        )
        new_cfg = SettlementConfig(
            footing=new_f,
            gwt_depth_m=cfg.gwt_depth_m,
            layers=cfg.layers,
            max_total_mm=cfg.max_total_mm,
            stress_method=cfg.stress_method,
        )
        _, _, q_net_new = resolve_q_net(new_cfg)
        _, _, sc_3d = integrate_consolidation(new_cfg, dz_m=dz_m)
        s_est = estimate_immediate_settlement_mm(new_cfg, q_net_new) + sc_3d * (
            f.rigid_factor if f.rigid else 1.0
        )
        options.append(
            {
                "option": f"Compensated foundation deepen Df to {df_new}m",
                "q_net_kpa": round(q_net_new, 2),
                "s_total_mm": round(s_est, 2),
                "meets_limit": s_est <= cfg.max_total_mm,
            }
        )

    options.append(
        {
            "option": (
                "Deep foundation (driven piles / drilled shafts) "
                "or preloading with wick drains"
            ),
            "q_net_kpa": 0.0,
            "s_total_mm": None,
            "meets_limit": True,
        }
    )
    return options


def build_t14_neon_dag() -> WorkDAG:
    """Construct the staged NEON execution DAG for T14 (Plan -> Execute -> Verify -> Finalize)."""
    return WorkDAG(
        [
            WorkNode("W1_DISCOVER", "Inspect workspace & parse settlement_t14.json", "DISCOVER"),
            WorkNode(
                "W2_PLAN",
                "Lock OCR mode, Cc/Cc_eps flag, GWT & sublayer nodes",
                "PLAN",
                ["W1_DISCOVER"],
            ),
            WorkNode(
                "W3_SOLVE_CORE",
                "Run sublayer integration, Se/Sc/Ss & Terzaghi time-rate",
                "EXECUTE",
                ["W2_PLAN"],
            ),
            WorkNode(
                "W4_SENS_REMED",
                "Run sigma'_p +/-15% cliff scan & remediation sizing",
                "EXECUTE",
                ["W3_SOLVE_CORE"],
            ),
            WorkNode(
                "W5_VERIFY_GATES",
                "Execute V1-V9 veto gates & independent dual-script check",
                "VERIFY",
                ["W3_SOLVE_CORE", "W4_SENS_REMED"],
            ),
            WorkNode(
                "W6_REPORT",
                "Render 5-section verification memo, sublayer CSV & plots",
                "FINALIZE",
                ["W5_VERIFY_GATES"],
            ),
        ]
    )
