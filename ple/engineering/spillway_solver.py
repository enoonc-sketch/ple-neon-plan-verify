from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

G_SI = 9.80665
GAMMA_W_SI = 9810.0  # N/m^3

# Exact SI conversion constants (never use Imperial Manning 1.486 in core solver)
FT_TO_M = 0.3048
CFS_TO_M3S = 0.028316846592
ACRE_FT_TO_M3 = 1233.48183754752
PSF_TO_PA = 47.88025898
FPS_TO_MS = 0.3048


class StageStorageExtrapolationError(ValueError):
    """Raised when routed WSE or storage exceeds the provided stage-storage table."""


@dataclass(frozen=True)
class DamSpec:
    hazard_class: str
    top_elev_m: float
    min_freeboard_m: float
    init_wse_m: float
    tailwater_elev_m: float = 0.0
    wave_runup_m: float = 0.0


@dataclass(frozen=True)
class PrincipalSpillwaySpec:
    crest_elev_m: float
    kind: str  # "riser_pipe" | "weir" | "orifice" | "custom_curve"
    dia_m: float = 0.0
    cd_orifice: float = 0.62
    cw_weir_si: float = 1.65
    weir_len_m: float = 0.0
    clogging_cases: tuple[float, ...] = (0.0, 0.5, 1.0)
    custom_curve: tuple[tuple[float, float], ...] = ()  # (wse_m, q_m3s)


@dataclass(frozen=True)
class EmergencySpillwaySpec:
    crest_elev_m: float
    bottom_width_m: float
    side_slope_z: float
    control_len_m: float
    exit_slope: float
    manning_n_nominal: float
    manning_n_high: float
    manning_n_low: float
    lining: str
    v_allow_m_s: float
    tau_allow_pa: float
    k_entrance: float = 0.10
    naive_cw_si: float = 1.70  # Reference naive broad-crested weir (3.09 Imperial ≈ 1.705 SI)


@dataclass(frozen=True)
class InflowHydrograph:
    t_s: tuple[float, ...]
    q_m3s: tuple[float, ...]

    @property
    def dt_s(self) -> float:
        return self.t_s[1] - self.t_s[0]

    def q_at(self, t: float) -> float:
        if t <= self.t_s[0]:
            return self.q_m3s[0]
        if t >= self.t_s[-1]:
            return self.q_m3s[-1]
        # Binary search linear interpolation
        lo, hi = 0, len(self.t_s) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.t_s[mid] <= t:
                lo = mid
            else:
                hi = mid
        frac = (t - self.t_s[lo]) / (self.t_s[hi] - self.t_s[lo])
        return self.q_m3s[lo] + frac * (self.q_m3s[hi] - self.q_m3s[lo])


@dataclass(frozen=True)
class SpillwayTaskInput:
    dam: DamSpec
    stage_storage: tuple[tuple[float, float], ...]  # sorted (elev_m, storage_m3)
    principal: PrincipalSpillwaySpec
    emergency: EmergencySpillwaySpec
    inflow: InflowHydrograph
    review_comments: tuple[dict[str, str], ...] = ()


# -----------------------------
# Trapezoidal Channel Geometry
# -----------------------------
def trap_area(y: float, b: float, z: float) -> float:
    return (b + z * y) * y


def trap_top_width(y: float, b: float, z: float) -> float:
    return b + 2.0 * z * y


def trap_wetted_perimeter(y: float, b: float, z: float) -> float:
    return b + 2.0 * y * math.hypot(1.0, z)


def trap_hydraulic_radius(y: float, b: float, z: float) -> float:
    p = trap_wetted_perimeter(y, b, z)
    return 0.0 if p <= 0.0 else trap_area(y, b, z) / p


def critical_discharge(y_c: float, b: float, z: float) -> float:
    if y_c <= 0.0:
        return 0.0
    a = trap_area(y_c, b, z)
    t = trap_top_width(y_c, b, z)
    return math.sqrt(G_SI * (a ** 3) / t)


# -----------------------------
# 1. Energy-Iteration Rating Curve + Villemonte Submergence
# -----------------------------
def villemonte_submergence_factor(h1: float, h2: float) -> float:
    """Villemonte (1947) submerged weir reduction: [1 - (H2/H1)^1.5]^0.385."""
    if h1 <= 0.0 or h2 <= 0.0:
        return 1.0
    if h2 >= h1:
        return 0.0
    ratio = h2 / h1
    return float((1.0 - (ratio ** 1.5)) ** 0.385)


def solve_emergency_discharge_point(
    wse_m: float,
    geom: EmergencySpillwaySpec,
    manning_n: float,
    tailwater_elev_m: float = 0.0,
) -> tuple[float, float, float]:
    """
    Solve trapezoidal critical-flow energy equation for a single reservoir WSE:
      H_res = y_c + (1 + K_ent) * Q^2/(2*g*A_c^2) + S_f_avg * L_c
    Returns (q_submerged_m3s, y_c_m, villemonte_factor).
    """
    h_res = wse_m - geom.crest_elev_m
    if h_res <= 1e-6:
        return 0.0, 0.0, 1.0

    b, z, lc, k_ent = geom.bottom_width_m, geom.side_slope_z, geom.control_len_m, geom.k_entrance

    def energy_required(yc: float) -> float:
        q = critical_discharge(yc, b, z)
        a_c = trap_area(yc, b, z)
        r_c = trap_hydraulic_radius(yc, b, z)
        v_c = q / a_c
        hv_c = (v_c * v_c) / (2.0 * G_SI)
        sf_c = ((q * manning_n) / (a_c * (r_c ** (2.0 / 3.0)))) ** 2

        # Estimate subcritical entrance depth y_1 ≈ min(h_res, yc + 0.35*(h_res - yc))
        # for average friction slope along control reach
        y1 = max(yc * 1.05, min(h_res, yc + 0.5 * hv_c))
        a_1 = trap_area(y1, b, z)
        r_1 = trap_hydraulic_radius(y1, b, z)
        sf_1 = ((q * manning_n) / (a_1 * (r_1 ** (2.0 / 3.0)))) ** 2
        sf_avg = 0.5 * (sf_1 + sf_c)

        return float(yc + (1.0 + k_ent) * hv_c + sf_avg * lc)

    # Because S_f ~ y_c^(-1/3) near 0+, find minimum of energy_required on (0, h_res]
    # and bisect on the strictly increasing right branch [y_min_e, h_res].
    n_scan = 80
    best_y = h_res
    best_e = energy_required(h_res)
    for i in range(1, n_scan):
        yc_try = h_res * (i / n_scan)
        e_try = energy_required(yc_try)
        if e_try < best_e:
            best_e = e_try
            best_y = yc_try

    if best_e >= h_res:
        # Ultra-shallow friction-choked regime: cap by Manning slope h_res/L_c
        yc_est = best_y
        a_est = trap_area(yc_est, b, z)
        r_est = trap_hydraulic_radius(yc_est, b, z)
        q_free = (1.0 / manning_n) * a_est * (r_est ** (2.0 / 3.0)) * math.sqrt(h_res / max(lc, 1.0))
        q_free = min(q_free, critical_discharge(yc_est, b, z))
    else:
        lo, hi = best_y, h_res
        for _ in range(70):
            mid = 0.5 * (lo + hi)
            if energy_required(mid) < h_res:
                lo = mid
            else:
                hi = mid
        yc_est = 0.5 * (lo + hi)
        q_free = critical_discharge(yc_est, b, z)

    h2 = tailwater_elev_m - geom.crest_elev_m
    sub_factor = villemonte_submergence_factor(h_res, h2)
    return q_free * sub_factor, yc_est, sub_factor


def naive_broad_crested_weir_q(wse_m: float, geom: EmergencySpillwaySpec) -> float:
    """Reference naive rectangular broad-crested weir Q = Cw * b * H^1.5 (for audit comparison only)."""
    h = max(0.0, wse_m - geom.crest_elev_m)
    return float(geom.naive_cw_si * geom.bottom_width_m * (h ** 1.5))


def principal_spillway_q(wse_m: float, spec: PrincipalSpillwaySpec, clogging_frac: float) -> float:
    """Principal spillway discharge reduced by clogging fraction (0.0, 0.5, 1.0)."""
    open_frac = max(0.0, min(1.0, 1.0 - clogging_frac))
    if open_frac <= 0.0 or wse_m <= spec.crest_elev_m:
        return 0.0
    h = wse_m - spec.crest_elev_m
    if spec.kind == "custom_curve" and spec.custom_curve:
        zs = [p[0] for p in spec.custom_curve]
        qs = [p[1] for p in spec.custom_curve]
        return open_frac * _interp_clamped(wse_m, zs, qs)
    if spec.kind == "riser_pipe":
        # Min of riser perimeter weir control and pipe orifice control
        weir_len = spec.weir_len_m if spec.weir_len_m > 0 else math.pi * spec.dia_m
        q_weir = spec.cw_weir_si * weir_len * (h ** 1.5)
        area = 0.25 * math.pi * (spec.dia_m ** 2)
        q_orif = spec.cd_orifice * area * math.sqrt(2.0 * G_SI * h)
        return float(open_frac * min(q_weir, q_orif))
    if spec.kind == "orifice":
        area = 0.25 * math.pi * (spec.dia_m ** 2)
        return open_frac * spec.cd_orifice * area * math.sqrt(2.0 * G_SI * h)
    # Default weir
    weir_len = spec.weir_len_m if spec.weir_len_m > 0 else max(spec.dia_m, 1.0)
    return float(open_frac * spec.cw_weir_si * weir_len * (h ** 1.5))


@dataclass
class RatingCurveRow:
    wse_m: float
    h_res_m: float
    q_energy_m3s: float
    y_c_m: float
    submergence_factor: float
    q_naive_weir_m3s: float
    overest_pct: float


def build_rating_curve(
    elevs_m: Sequence[float],
    geom: EmergencySpillwaySpec,
    manning_n: float,
    tailwater_elev_m: float = 0.0,
) -> list[RatingCurveRow]:
    rows: list[RatingCurveRow] = []
    for z in elevs_m:
        q_e, yc, sub = solve_emergency_discharge_point(z, geom, manning_n, tailwater_elev_m)
        q_n = naive_broad_crested_weir_q(z, geom)
        overest = 0.0 if q_e <= 1e-9 else ((q_n - q_e) / q_e) * 100.0
        rows.append(RatingCurveRow(z, max(0.0, z - geom.crest_elev_m), q_e, yc, sub, q_n, overest))
    return rows


# -----------------------------
# 2. Dual Flood Routing (Modified Puls + RK4 ODE)
# -----------------------------
def _interp_strict(x: float, xs: Sequence[float], ys: Sequence[float], label: str) -> float:
    if x < xs[0] - 1e-9 or x > xs[-1] + 1e-9:
        raise StageStorageExtrapolationError(
            f"{label}={x:.4f} outside table bounds [{xs[0]:.4f}, {xs[-1]:.4f}]"
        )
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x:
            lo = mid
        else:
            hi = mid
    frac = (x - xs[lo]) / (xs[hi] - xs[lo])
    return ys[lo] + frac * (ys[hi] - ys[lo])


def _interp_clamped(x: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    return _interp_strict(x, xs, ys, "clamped")


@dataclass
class RoutingResult:
    method: str
    t_s: list[float]
    wse_m: list[float]
    storage_m3: list[float]
    outflow_total_m3s: list[float]
    outflow_emerg_m3s: list[float]
    z_peak_m: float
    q_in_peak_m3s: float
    q_out_peak_m3s: float
    q_emerg_peak_m3s: float
    mass_err_rel: float
    emerg_duration_hr: float
    emerg_volume_m3: float
    extrapolated: bool = False


def route_modified_puls(
    t_s: Sequence[float],
    inflow_m3s: Sequence[float],
    elev_grid: Sequence[float],
    storage_grid: Sequence[float],
    outflow_total_grid: Sequence[float],
    outflow_emerg_grid: Sequence[float],
    z0_m: float,
) -> RoutingResult:
    """Modified Puls level-pool routing using G(Z) = 2*S(Z)/dt + O(Z)."""
    dt = t_s[1] - t_s[0]
    g_grid = [2.0 * s / dt + o for s, o in zip(storage_grid, outflow_total_grid, strict=True)]

    z_curr = z0_m
    s_curr = _interp_strict(z_curr, elev_grid, storage_grid, "init_wse_m")
    o_curr = _interp_strict(z_curr, elev_grid, outflow_total_grid, "init_wse_m")
    oe_curr = _interp_strict(z_curr, elev_grid, outflow_emerg_grid, "init_wse_m")

    zs, ss, os_tot, os_em = [z_curr], [s_curr], [o_curr], [oe_curr]
    extrapolated = False

    for i in range(len(t_s) - 1):
        dt_step = t_s[i + 1] - t_s[i]
        if abs(dt_step - dt) > 1e-6:
            dt = dt_step
            g_grid = [2.0 * s / dt + o for s, o in zip(storage_grid, outflow_total_grid, strict=True)]

        rhs = (inflow_m3s[i] + inflow_m3s[i + 1]) + (2.0 * s_curr / dt - o_curr)
        if rhs > g_grid[-1]:
            extrapolated = True
            z_next = elev_grid[-1]
        else:
            z_next = _interp_strict(rhs, g_grid, elev_grid, "G(Z)")
        s_next = _interp_strict(z_next, elev_grid, storage_grid, "Z")
        o_next = _interp_strict(z_next, elev_grid, outflow_total_grid, "Z")
        oe_next = _interp_strict(z_next, elev_grid, outflow_emerg_grid, "Z")

        zs.append(z_next)
        ss.append(s_next)
        os_tot.append(o_next)
        os_em.append(oe_next)
        z_curr, s_curr, o_curr = z_next, s_next, o_next

    vol_in = sum(
        0.5 * (inflow_m3s[i] + inflow_m3s[i + 1]) * (t_s[i + 1] - t_s[i])
        for i in range(len(t_s) - 1)
    )
    vol_out = sum(0.5 * (os_tot[i] + os_tot[i + 1]) * (t_s[i + 1] - t_s[i]) for i in range(len(t_s) - 1))
    vol_em = sum(0.5 * (os_em[i] + os_em[i + 1]) * (t_s[i + 1] - t_s[i]) for i in range(len(t_s) - 1))
    ds = ss[-1] - ss[0]
    mass_err = abs(vol_in - vol_out - ds) / max(vol_in, 1e-9)
    em_dur_s = sum(
        (t_s[i + 1] - t_s[i])
        for i in range(len(t_s) - 1)
        if os_em[i] > 1e-4 or os_em[i + 1] > 1e-4
    )

    return RoutingResult(
        method="Modified_Puls",
        t_s=list(t_s),
        wse_m=zs,
        storage_m3=ss,
        outflow_total_m3s=os_tot,
        outflow_emerg_m3s=os_em,
        z_peak_m=max(zs),
        q_in_peak_m3s=max(inflow_m3s),
        q_out_peak_m3s=max(os_tot),
        q_emerg_peak_m3s=max(os_em),
        mass_err_rel=mass_err,
        emerg_duration_hr=em_dur_s / 3600.0,
        emerg_volume_m3=vol_em,
        extrapolated=extrapolated,
    )


def route_rk4_ode(
    t_s: Sequence[float],
    inflow_fn: Callable[[float], float],
    elev_grid: Sequence[float],
    storage_grid: Sequence[float],
    outflow_total_grid: Sequence[float],
    outflow_emerg_grid: Sequence[float],
    z0_m: float,
    substeps: int = 5,
) -> RoutingResult:
    """Independent 4th-order Runge-Kutta continuous ODE solver with sub-stepping dt/5."""
    s_curr = _interp_strict(z0_m, elev_grid, storage_grid, "init_wse_m")
    z_curr = z0_m
    o_curr = _interp_strict(z_curr, elev_grid, outflow_total_grid, "init_wse_m")
    oe_curr = _interp_strict(z_curr, elev_grid, outflow_emerg_grid, "init_wse_m")

    zs, ss, os_tot, os_em = [z_curr], [s_curr], [o_curr], [oe_curr]
    vol_in = 0.0
    vol_out = 0.0
    vol_em = 0.0
    em_dur_s = 0.0
    extrapolated = False

    def ds_dt(t: float, s_val: float) -> float:
        s_clamped = max(storage_grid[0], min(storage_grid[-1], s_val))
        z_val = _interp_strict(s_clamped, storage_grid, elev_grid, "S")
        o_val = _interp_strict(z_val, elev_grid, outflow_total_grid, "Z")
        return inflow_fn(t) - o_val

    for i in range(len(t_s) - 1):
        t0, t1 = t_s[i], t_s[i + 1]
        h = (t1 - t0) / substeps
        t = t0
        for _ in range(substeps):
            k1 = ds_dt(t, s_curr)
            k2 = ds_dt(t + 0.5 * h, s_curr + 0.5 * h * k1)
            k3 = ds_dt(t + 0.5 * h, s_curr + 0.5 * h * k2)
            k4 = ds_dt(t + h, s_curr + h * k3)
            s_next = s_curr + (h / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4)
            if s_next > storage_grid[-1]:
                extrapolated = True
                s_next = storage_grid[-1]
            s_next = max(storage_grid[0], s_next)

            z0_sub = _interp_strict(s_curr, storage_grid, elev_grid, "S")
            z1_sub = _interp_strict(s_next, storage_grid, elev_grid, "S")
            o0_sub = _interp_strict(z0_sub, elev_grid, outflow_total_grid, "Z")
            o1_sub = _interp_strict(z1_sub, elev_grid, outflow_total_grid, "Z")
            oe0_sub = _interp_strict(z0_sub, elev_grid, outflow_emerg_grid, "Z")
            oe1_sub = _interp_strict(z1_sub, elev_grid, outflow_emerg_grid, "Z")

            vol_in += 0.5 * (inflow_fn(t) + inflow_fn(t + h)) * h
            vol_out += 0.5 * (o0_sub + o1_sub) * h
            vol_em += 0.5 * (oe0_sub + oe1_sub) * h
            if oe0_sub > 1e-4 or oe1_sub > 1e-4:
                em_dur_s += h

            s_curr = s_next
            t += h

        z_curr = _interp_strict(s_curr, storage_grid, elev_grid, "S")
        o_curr = _interp_strict(z_curr, elev_grid, outflow_total_grid, "Z")
        oe_curr = _interp_strict(z_curr, elev_grid, outflow_emerg_grid, "Z")
        zs.append(z_curr)
        ss.append(s_curr)
        os_tot.append(o_curr)
        os_em.append(oe_curr)

    ds = ss[-1] - ss[0]
    mass_err = abs(vol_in - vol_out - ds) / max(vol_in, 1e-9)
    q_in_samples = [inflow_fn(t) for t in t_s]

    return RoutingResult(
        method="RK4_ODE",
        t_s=list(t_s),
        wse_m=zs,
        storage_m3=ss,
        outflow_total_m3s=os_tot,
        outflow_emerg_m3s=os_em,
        z_peak_m=max(zs),
        q_in_peak_m3s=max(q_in_samples),
        q_out_peak_m3s=max(os_tot),
        q_emerg_peak_m3s=max(os_em),
        mass_err_rel=mass_err,
        emerg_duration_hr=em_dur_s / 3600.0,
        emerg_volume_m3=vol_em,
        extrapolated=extrapolated,
    )


# -----------------------------
# 3. Exit Slope Erosion, Headcut & Riprap D50
# -----------------------------
@dataclass
class ErosionCheckResult:
    q_peak_m3s: float
    y_normal_m: float
    v_max_m_s: float
    froude_num: float
    tau0_pa: float
    unit_discharge_m2s: float
    v_pass: bool
    tau_pass: bool
    headcut_risk: str  # "LOW" | "MODERATE" | "HIGH_BREACH_RISK"
    riprap_d50_m: float
    riprap_thickness_m: float


def check_exit_erosion(
    q_peak_m3s: float,
    geom: EmergencySpillwaySpec,
    manning_n_low: float,
    duration_hr: float,
) -> ErosionCheckResult:
    """Solve normal depth on steep exit slope S_0 using Manning SI (coeff=1.0) and size riprap D50."""
    if q_peak_m3s <= 1e-6:
        return ErosionCheckResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, True, True, "LOW", 0.0, 0.0)

    b, z, s0 = geom.bottom_width_m, geom.side_slope_z, geom.exit_slope

    def q_manning(y: float) -> float:
        a = trap_area(y, b, z)
        r = trap_hydraulic_radius(y, b, z)
        return float((1.0 / manning_n_low) * a * (r ** (2.0 / 3.0)) * math.sqrt(s0))

    lo, hi = 1e-5, 20.0
    while q_manning(hi) < q_peak_m3s:
        hi *= 2.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if q_manning(mid) < q_peak_m3s:
            lo = mid
        else:
            hi = mid

    yn = 0.5 * (lo + hi)
    a_n = trap_area(yn, b, z)
    t_n = trap_top_width(yn, b, z)
    r_n = trap_hydraulic_radius(yn, b, z)
    v_max = q_peak_m3s / a_n
    fr = v_max / math.sqrt(G_SI * (a_n / t_n))
    tau0 = GAMMA_W_SI * r_n * s0
    q_unit = q_peak_m3s / max(b, 0.1)

    v_pass = v_max <= geom.v_allow_m_s
    tau_pass = tau0 <= geom.tau_allow_pa

    if not v_pass and not tau_pass and duration_hr >= 0.5:
        risk = "HIGH_BREACH_RISK"
    elif not v_pass or not tau_pass:
        risk = "MODERATE"
    else:
        risk = "LOW"

    # Abt & Johnson (1991) steep-slope riprap D50 (SI equivalent of D50_in = 5.23 * S0^0.43 * q_f^0.56)
    q_f = 1.35 * q_unit
    d50_m = 0.503 * (s0 ** 0.43) * (q_f ** 0.56)
    thickness_m = max(2.0 * d50_m, 0.30)

    return ErosionCheckResult(
        q_peak_m3s=q_peak_m3s,
        y_normal_m=yn,
        v_max_m_s=v_max,
        froude_num=fr,
        tau0_pa=tau0,
        unit_discharge_m2s=q_unit,
        v_pass=v_pass,
        tau_pass=tau_pass,
        headcut_risk=risk,
        riprap_d50_m=d50_m,
        riprap_thickness_m=thickness_m,
    )


# -----------------------------
# 4. Multi-Case Runner & Retrofit Optimizer
# -----------------------------
@dataclass
class CaseRunSummary:
    case_id: str
    description: str
    clogging_frac: float
    manning_n: float
    used_naive_weir: bool
    mp: RoutingResult
    rk4: RoutingResult
    dt_half_peak_diff_pct: float
    freeboard_static_m: float
    freeboard_effective_m: float
    freeboard_pass: bool
    erosion: ErosionCheckResult
    overall_pass: bool


def _build_fine_elev_grid(
    stage_storage: Sequence[tuple[float, float]],
    crest_m: float,
    n_pts: int = 200,
) -> tuple[list[float], list[float]]:
    z_raw = [p[0] for p in stage_storage]
    s_raw = [p[1] for p in stage_storage]
    z_min, z_max = z_raw[0], z_raw[-1]
    grid_z = sorted(set(
        [z_min + (z_max - z_min) * i / (n_pts - 1) for i in range(n_pts)]
        + list(z_raw)
        + ([crest_m] if z_min <= crest_m <= z_max else [])
    ))
    grid_s = [_interp_strict(z, z_raw, s_raw, "Z") for z in grid_z]
    return grid_z, grid_s


def run_single_case(
    task: SpillwayTaskInput,
    case_id: str,
    description: str,
    clogging_frac: float,
    manning_n: float,
    geom_override: EmergencySpillwaySpec | None = None,
    use_naive_weir: bool = False,
) -> CaseRunSummary:
    geom = geom_override or task.emergency
    grid_z, grid_s = _build_fine_elev_grid(task.stage_storage, geom.crest_elev_m)

    o_em: list[float] = []
    o_tot: list[float] = []
    for z in grid_z:
        q_p = principal_spillway_q(z, task.principal, clogging_frac)
        if use_naive_weir:
            q_e = naive_broad_crested_weir_q(z, geom)
        else:
            q_e, _, _ = solve_emergency_discharge_point(z, geom, manning_n, task.dam.tailwater_elev_m)
        o_em.append(q_e)
        o_tot.append(q_p + q_e)

    mp = route_modified_puls(
        task.inflow.t_s, task.inflow.q_m3s, grid_z, grid_s, o_tot, o_em, task.dam.init_wse_m
    )
    rk4 = route_rk4_ode(
        task.inflow.t_s, task.inflow.q_at, grid_z, grid_s, o_tot, o_em, task.dam.init_wse_m, substeps=5
    )

    # Timestep-independence check (dt/2)
    t_half: list[float] = []
    q_half: list[float] = []
    for i in range(len(task.inflow.t_s) - 1):
        t0, t1 = task.inflow.t_s[i], task.inflow.t_s[i + 1]
        tm = 0.5 * (t0 + t1)
        t_half.extend([t0, tm])
        q_half.extend([task.inflow.q_at(t0), task.inflow.q_at(tm)])
    t_half.append(task.inflow.t_s[-1])
    q_half.append(task.inflow.q_at(task.inflow.t_s[-1]))
    mp_half = route_modified_puls(t_half, q_half, grid_z, grid_s, o_tot, o_em, task.dam.init_wse_m)
    dt_half_diff_pct = (
        0.0 if mp.q_out_peak_m3s <= 1e-9
        else abs(mp_half.q_out_peak_m3s - mp.q_out_peak_m3s) / mp.q_out_peak_m3s * 100.0
    )

    fb_static = task.dam.top_elev_m - mp.z_peak_m
    fb_eff = fb_static - task.dam.wave_runup_m
    fb_pass = fb_eff >= task.dam.min_freeboard_m and not mp.extrapolated

    erosion = check_exit_erosion(mp.q_emerg_peak_m3s, geom, manning_n, mp.emerg_duration_hr)
    overall = fb_pass and erosion.v_pass and erosion.tau_pass

    return CaseRunSummary(
        case_id=case_id,
        description=description,
        clogging_frac=clogging_frac,
        manning_n=manning_n,
        used_naive_weir=use_naive_weir,
        mp=mp,
        rk4=rk4,
        dt_half_peak_diff_pct=dt_half_diff_pct,
        freeboard_static_m=fb_static,
        freeboard_effective_m=fb_eff,
        freeboard_pass=fb_pass,
        erosion=erosion,
        overall_pass=overall,
    )


@dataclass
class RetrofitProposal:
    new_bottom_width_m: float
    new_lining: str
    riprap_d50_m: float
    riprap_thickness_m: float
    verified_high_n: CaseRunSummary
    verified_low_n: CaseRunSummary
    passed_100_pct: bool


def optimize_and_verify_retrofit(
    task: SpillwayTaskInput,
    governing_clogging: float = 1.0,
    width_step_m: float = 2.0,
    max_width_m: float = 60.0,
) -> RetrofitProposal:
    """
    Search minimum widened bottom width + riprap/concrete armoring that passes BOTH:
      - High-n freeboard check (effective FB >= min_freeboard_m)
      - Low-n erosion check (with riprap armoring if native grass fails)
    via full secondary dual-algorithm re-routing.
    """
    base = task.emergency
    b_try = base.bottom_width_m
    best_prop: RetrofitProposal | None = None

    while b_try <= max_width_m + 1e-6:
        # First check freeboard at high n
        cand_high = EmergencySpillwaySpec(
            crest_elev_m=base.crest_elev_m,
            bottom_width_m=b_try,
            side_slope_z=base.side_slope_z,
            control_len_m=base.control_len_m,
            exit_slope=base.exit_slope,
            manning_n_nominal=base.manning_n_nominal,
            manning_n_high=base.manning_n_high,
            manning_n_low=base.manning_n_low,
            lining=base.lining,
            v_allow_m_s=base.v_allow_m_s,
            tau_allow_pa=base.tau_allow_pa,
            k_entrance=base.k_entrance,
            naive_cw_si=base.naive_cw_si,
        )
        res_high = run_single_case(
            task, "Case_3_Retrofit_nHigh", f"Retrofit b={b_try:.1f}m, clog={governing_clogging:.0%}, n_high",
            governing_clogging, base.manning_n_high, geom_override=cand_high,
        )
        if res_high.freeboard_pass:
            # Check erosion at low n; if native grass fails, upgrade exit lining to sized riprap
            res_low_grass = run_single_case(
                task,
                "Case_3_Retrofit_nLow",
                f"Retrofit b={b_try:.1f}m, clog={governing_clogging:.0%}, n_low",
                governing_clogging, base.manning_n_low, geom_override=cand_high,
            )
            if res_low_grass.erosion.v_pass and res_low_grass.erosion.tau_pass:
                return RetrofitProposal(
                    new_bottom_width_m=b_try,
                    new_lining=base.lining,
                    riprap_d50_m=0.0,
                    riprap_thickness_m=0.0,
                    verified_high_n=res_high,
                    verified_low_n=res_low_grass,
                    passed_100_pct=True,
                )
            # Upgrade to engineered riprap (permissible V ~ 4.5 m/s, tau ~ 350 Pa for D50 >= 0.30 m)
            d50 = max(res_low_grass.erosion.riprap_d50_m, 0.30)
            thick = max(2.0 * d50, 0.45)
            riprap_v_allow = min(5.5, 4.5 * math.sqrt(d50 / 0.30))
            riprap_tau_allow = 785.0 * d50  # Shields-based conservative permissible shear (Pa)
            cand_riprap = EmergencySpillwaySpec(
                crest_elev_m=base.crest_elev_m,
                bottom_width_m=b_try,
                side_slope_z=base.side_slope_z,
                control_len_m=base.control_len_m,
                exit_slope=base.exit_slope,
                manning_n_nominal=base.manning_n_nominal,
                manning_n_high=base.manning_n_high,
                manning_n_low=base.manning_n_low,
                lining=f"Engineered Riprap (D50={d50:.2f}m, t={thick:.2f}m)",
                v_allow_m_s=riprap_v_allow,
                tau_allow_pa=riprap_tau_allow,
                k_entrance=base.k_entrance,
                naive_cw_si=base.naive_cw_si,
            )
            res_low_rip = run_single_case(
                task,
                "Case_3_Retrofit_nLow_Riprap",
                f"Retrofit b={b_try:.1f}m + Riprap D50={d50:.2f}m, n_low",
                governing_clogging, base.manning_n_low, geom_override=cand_riprap,
            )
            passed = res_high.freeboard_pass and res_low_rip.overall_pass
            best_prop = RetrofitProposal(
                new_bottom_width_m=b_try,
                new_lining=cand_riprap.lining,
                riprap_d50_m=d50,
                riprap_thickness_m=thick,
                verified_high_n=res_high,
                verified_low_n=res_low_rip,
                passed_100_pct=passed,
            )
            if passed:
                return best_prop
        b_try += width_step_m

    assert best_prop is not None, (
        "No feasible retrofit found within max_width_m; consider lowering crest or raising dam."
    )
    return best_prop
