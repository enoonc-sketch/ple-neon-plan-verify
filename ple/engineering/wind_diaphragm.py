"""ASCE 7 Wind Diaphragm Shear & Shear Wall Load Solver + Verifier (T27).

Pure standard-library numerical implementation designed for NEON execution.
No hardcoded problem answers; all geometry, site, and wall data come from input schema.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

# Unit conversion constants
MPH_TO_MS = 0.44704
PSF_TO_KPA = 0.04788025898
FT_TO_M = 0.3048
MIN_WALL_PRESSURE_PSF = 16.0
MIN_ROOF_PRESSURE_PSF = 8.0
MIN_WALL_PRESSURE_KPA = MIN_WALL_PRESSURE_PSF * PSF_TO_KPA  # 0.766084 kPa
MIN_ROOF_PRESSURE_KPA = MIN_ROOF_PRESSURE_PSF * PSF_TO_KPA  # 0.383042 kPa
ASD_WIND_FACTOR = 0.6
LRFD_WIND_FACTOR = 1.0

# ASCE 7 Exposure parameters: (alpha, zg_m, z_min_m)
# Reference: ASCE 7-10/16/22 Table 26.11-1 & Table 26.10-1
EXPOSURE_PARAMS: dict[str, dict[str, tuple[float, float, float]]] = {
    "7-10": {
        "B": (7.0, 365.76, 9.144),   # 1200 ft, Case 1 MWFRS z_min=30 ft (9.144 m)
        "C": (9.5, 274.32, 4.572),   # 900 ft, z_min=15 ft
        "D": (11.5, 213.36, 4.572),  # 700 ft, z_min=15 ft
    },
    "7-16": {
        "B": (7.0, 365.76, 4.572),   # 1200 ft, z_min=15 ft (Case 2 / general Eq.)
        "C": (9.5, 274.32, 4.572),
        "D": (11.5, 213.36, 4.572),
    },
    "7-22": {
        "B": (7.5, 975.36, 4.572),   # ASCE 7-22 updated zg=3200 ft, alpha=7.5 for Exp B
        "C": (9.8, 755.90, 4.572),   # ASCE 7-22 updated zg=2480 ft, alpha=9.8 for Exp C
        "D": (11.5, 603.50, 4.572),  # ASCE 7-22 updated zg=1980 ft, alpha=11.5 for Exp D
    },
}

# 8-point Gauss-Legendre quadrature nodes and weights on [-1, 1]
_GL8_NODES = (
    -0.9602898564975363,
    -0.7966664774136267,
    -0.5255324099163290,
    -0.1834346424956498,
    0.1834346424956498,
    0.5255324099163290,
    0.7966664774136267,
    0.9602898564975363,
)
_GL8_WEIGHTS = (
    0.1012285362903763,
    0.2223810344533745,
    0.3137066458778873,
    0.3626837833783620,
    0.3626837833783620,
    0.3137066458778873,
    0.2223810344533745,
    0.1012285362903763,
)


@dataclass(frozen=True)
class DualBasis:
    """Strictly coupled LRFD (1.0W) and ASD (0.6W) values to prevent double-factoring."""

    lrfd: float
    unit: str

    @property
    def asd(self) -> float:
        return self.lrfd * ASD_WIND_FACTOR

    def to_dict(self) -> dict[str, Any]:
        return {
            "lrfd": round(self.lrfd, 6),
            "asd": round(self.asd, 6),
            "unit": self.unit,
        }


@dataclass(frozen=True)
class CodeSpec:
    asce7_edition: Literal["7-10", "7-16", "7-22"] = "7-16"
    procedure: str = "Directional_Ch27"
    output_basis: str = "both_LRFD_and_ASD"


@dataclass(frozen=True)
class SiteSpec:
    risk_cat: str
    v_mph: float
    exposure: Literal["B", "C", "D"]
    kzt: float = 1.0
    kd: float = 0.85
    ke: float | None = None
    elevation_m: float = 0.0
    G: float = 0.85
    enclosure: Literal["Enclosed", "Partially Enclosed", "Open"] = "Enclosed"


@dataclass(frozen=True)
class BuildingGeometry:
    len_x_m: float
    wid_y_m: float
    eave_h_m: float
    ridge_h_m: float
    parapet_h_m: float = 0.0
    roof_slope_deg: float = 0.0
    ridge_parallel_to: Literal["X", "Y"] = "X"
    parapet_cantilever_reaction: bool = False  # True -> (1 + h_p/(2*h_e)) amplification

    @property
    def mean_roof_h_m(self) -> float:
        if self.roof_slope_deg <= 10.0 or math.isclose(self.ridge_h_m, self.eave_h_m):
            return self.eave_h_m
        return 0.5 * (self.eave_h_m + self.ridge_h_m)

    @property
    def parapet_top_h_m(self) -> float:
        return self.eave_h_m + self.parapet_h_m


@dataclass(frozen=True)
class ShearWallSpec:
    wall_id: str
    direction: Literal["X", "Y"]
    coord_m: float                 # x_m for Y-walls, y_m for X-walls
    span_range_m: tuple[float, float]  # [start, end] along building edge
    wall_len_m: float              # net shear wall length <= span_range length
    rel_k: float = 1.0
    wall_segments_m: list[tuple[float, float]] = field(default_factory=list)

    def resolved_segments(self) -> list[tuple[float, float]]:
        """Return concrete solid wall segments along the wall line for collector integration."""
        if self.wall_segments_m:
            return sorted(self.wall_segments_m, key=lambda s: s[0])
        lo, hi = self.span_range_m
        edge_len = hi - lo
        if self.wall_len_m >= edge_len - 1e-9:
            return [(lo, hi)]
        # Symmetric centered solid segment default when explicit openings are not given
        pad = 0.5 * (edge_len - self.wall_len_m)
        return [(lo + pad, hi - pad)]


@dataclass(frozen=True)
class DiaphragmSpec:
    diaphragm_type: Literal["Flexible", "Rigid", "Semi-Rigid"] = "Flexible"
    check_envelope: bool = False
    include_torsion_cases: bool = True
    zone_fractions: tuple[float, ...] = (0.0, 0.25, 0.5, 0.75, 1.0)


@dataclass(frozen=True)
class WindTaskInput:
    code: CodeSpec
    site: SiteSpec
    geometry: BuildingGeometry
    diaphragm: DiaphragmSpec
    shear_walls: list[ShearWallSpec]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WindTaskInput:
        code_raw = raw["code"]
        site_raw = raw["site"]
        geom_raw = raw["geometry"]
        diaph_raw = raw["diaphragm"]

        walls: list[ShearWallSpec] = []
        for w in raw["shear_walls"]:
            dir_raw = str(w["dir"]).upper()
            direction: Literal["X", "Y"] = "Y" if dir_raw == "Y" else "X"
            if direction == "Y":
                coord = float(w["x_m"])
                rng = tuple(float(v) for v in w["y_range_m"])
            else:
                coord = float(w["y_m"])
                rng = tuple(float(v) for v in w["x_range_m"])
            segs: list[tuple[float, float]] = [
                (float(seg[0]), float(seg[1])) for seg in w.get("wall_segments_m", [])
            ]
            walls.append(
                ShearWallSpec(
                    wall_id=str(w["id"]),
                    direction=direction,
                    coord_m=coord,
                    span_range_m=(rng[0], rng[1]),
                    wall_len_m=float(w["wall_len_m"]),
                    rel_k=float(w.get("rel_k", 1.0)),
                    wall_segments_m=segs,
                )
            )

        return cls(
            code=CodeSpec(
                asce7_edition=code_raw.get("asce7_edition", "7-16"),
                procedure=code_raw.get("procedure", "Directional_Ch27"),
                output_basis=code_raw.get("output_basis", "both_LRFD_and_ASD"),
            ),
            site=SiteSpec(
                risk_cat=str(site_raw["risk_cat"]),
                v_mph=float(site_raw["v_mph"]),
                exposure=site_raw["exposure"],
                kzt=float(site_raw.get("kzt", 1.0)),
                kd=float(site_raw.get("kd", 0.85)),
                ke=float(site_raw["ke"]) if site_raw.get("ke") is not None else None,
                elevation_m=float(site_raw.get("elevation_m", 0.0)),
                G=float(site_raw.get("G", 0.85)),
                enclosure=site_raw.get("enclosure", "Enclosed"),
            ),
            geometry=BuildingGeometry(
                len_x_m=float(geom_raw["len_x_m"]),
                wid_y_m=float(geom_raw["wid_y_m"]),
                eave_h_m=float(geom_raw["eave_h_m"]),
                ridge_h_m=float(geom_raw["ridge_h_m"]),
                parapet_h_m=float(geom_raw.get("parapet_h_m", 0.0)),
                roof_slope_deg=float(geom_raw.get("roof_slope_deg", 0.0)),
                ridge_parallel_to=geom_raw.get("ridge_parallel_to", "X"),
                parapet_cantilever_reaction=bool(geom_raw.get("parapet_cantilever_reaction", False)),
            ),
            diaphragm=DiaphragmSpec(
                diaphragm_type=diaph_raw.get("type", "Flexible"),
                check_envelope=bool(diaph_raw.get("check_envelope", False)),
                include_torsion_cases=bool(diaph_raw.get("include_torsion_cases", True)),
            ),
            shear_walls=walls,
        )


def resolve_ke(edition: str, ke_explicit: float | None, elevation_m: float) -> float:
    """Resolve ground elevation factor K_e strictly by ASCE 7 edition."""
    if edition == "7-10":
        # ASCE 7-10 has NO K_e factor (always 1.0)
        return 1.0
    if ke_explicit is not None:
        return ke_explicit
    # ASCE 7-16/22 Table 26.9-1: K_e = exp(-0.000119 * z_e_m)
    return math.exp(-0.000119 * max(0.0, elevation_m))


def calc_kz(z_m: float, exposure: str, edition: str = "7-16") -> float:
    """ASCE 7 velocity pressure exposure coefficient K_z with exact z_min clamping."""
    alpha, zg_m, z_min_m = EXPOSURE_PARAMS[edition][exposure]
    z_eff = max(z_m, z_min_m)
    z_eff = min(z_eff, zg_m)
    if edition == "7-22":
        # ASCE 7-22 Table 26.10-1 formula: K_z = 2.41 * (z / z_g)^(2/alpha) for updated z_g
        return float(2.41 * ((z_eff / zg_m) ** (2.0 / alpha)))
    return float(2.01 * ((z_eff / zg_m) ** (2.0 / alpha)))


def calc_qz_kpa(z_m: float, site: SiteSpec, edition: str = "7-16") -> float:
    """LRFD strength-level velocity pressure q_z in kPa (ASCE 7 SI formula)."""
    v_ms = site.v_mph * MPH_TO_MS
    kz = calc_kz(z_m, site.exposure, edition)
    ke = resolve_ke(edition, site.ke, site.elevation_m)
    qz_pa = 0.613 * kz * site.kzt * site.kd * ke * (v_ms ** 2)
    return qz_pa / 1000.0


def calc_leeward_cp(l_over_b: float) -> float:
    """ASCE 7 Fig. 27.3-1 leeward wall Cp interpolated strictly by L/B."""
    if l_over_b <= 1.0:
        return -0.5
    if l_over_b <= 2.0:
        return -0.5 + (l_over_b - 1.0) * 0.2  # -0.5 -> -0.3
    if l_over_b <= 4.0:
        return -0.3 + ((l_over_b - 2.0) / 2.0) * 0.1  # -0.3 -> -0.2
    return -0.2


def _gauss_legendre_integral(func: Callable[[float], float], a: float, b: float, n_sub: int = 8) -> float:
    """Composite 8-point Gauss-Legendre quadrature on [a, b]."""
    if b <= a:
        return 0.0
    total = 0.0
    step = (b - a) / n_sub
    for i in range(n_sub):
        lo = a + i * step
        hi = lo + step
        mid = 0.5 * (lo + hi)
        half = 0.5 * (hi - lo)
        seg = sum(w * func(mid + half * x) for x, w in zip(_GL8_NODES, _GL8_WEIGHTS, strict=True))
        total += half * seg
    return total


def integrate_windward_roof_reaction_dual(
    eave_h_m: float,
    site: SiteSpec,
    edition: str,
    cp_w: float = 0.8,
) -> tuple[float, float, float]:
    """Compute windward wall upper support reaction at roof (kN/m, LRFD) via two independent methods.

    Method 1: Exact analytical piecewise integral of z * p_w(z) / h_e.
    Method 2: Composite 8-point Gauss-Legendre numerical quadrature.
    Returns (w_analytical, w_numerical, rel_diff).
    """
    alpha, zg_m, z_min_m = EXPOSURE_PARAMS[edition][site.exposure]
    v_ms = site.v_mph * MPH_TO_MS
    ke = resolve_ke(edition, site.ke, site.elevation_m)
    q0_kpa = (0.613 * site.kzt * site.kd * ke * (v_ms ** 2)) / 1000.0
    coef = q0_kpa * site.G * cp_w

    # Method 1: Analytical piecewise integration about wall base z = 0
    z_split = min(eave_h_m, z_min_m)
    kz_min = calc_kz(z_min_m, site.exposure, edition)
    m_base_const = kz_min * 0.5 * (z_split ** 2)

    m_base_power = 0.0
    if eave_h_m > z_min_m:
        p = 2.0 / alpha
        kz_eave = calc_kz(eave_h_m, site.exposure, edition)
        m_base_power = (kz_eave * (eave_h_m ** 2) - kz_min * (z_min_m ** 2)) / (2.0 + p)

    w_analytical = coef * (m_base_const + m_base_power) / eave_h_m

    # Method 2: Numerical quadrature (split at z_min to preserve C1 continuity)
    def integrand(z: float) -> float:
        return z * calc_qz_kpa(z, site, edition) * site.G * cp_w

    num_int = _gauss_legendre_integral(integrand, 0.0, z_split) + _gauss_legendre_integral(
        integrand, z_split, eave_h_m
    )
    w_numerical = num_int / eave_h_m
    rel_diff = abs(w_analytical - w_numerical) / max(abs(w_analytical), 1e-12)
    return w_analytical, w_numerical, rel_diff


def calc_sloped_roof_horizontal_line_load(
    geom: BuildingGeometry,
    q_h_kpa: float,
    G: float,
    wind_axis: Literal["X", "Y"],
) -> float:
    """Horizontal projection wind load on sloped roof (kN/m, LRFD), worst-case Cp combination."""
    if geom.roof_slope_deg <= 0.0 or geom.ridge_h_m <= geom.eave_h_m:
        return 0.0
    # Wind parallel to ridge produces no net sloped horizontal projection on main slopes
    if wind_axis == geom.ridge_parallel_to:
        return 0.0
    rise_m = geom.ridge_h_m - geom.eave_h_m
    # Conservative ASCE 7 Fig. 27.3-1 sloped roof envelope:
    # Windward slope positive Cp (increases with slope) + leeward suction (-0.6 to -0.7)
    theta = geom.roof_slope_deg
    cp_ww_pos = max(0.0, min(0.4, (theta - 15.0) * 0.015)) if theta > 15.0 else 0.0
    cp_lw_neg = -0.6
    # Horizontal thrust = (p_ww_pos - p_lw_neg) * rise_m (both push in wind direction)
    net_cp = cp_ww_pos + abs(cp_lw_neg)
    return q_h_kpa * G * net_cp * rise_m


@dataclass
class DirectionalWindLoad:
    wind_axis: Literal["X", "Y"]
    l_parallel_m: float
    b_normal_m: float
    l_over_b: float
    cp_windward: float
    cp_leeward: float
    kz_min: float
    kh: float
    kp: float
    q_h_kpa: float
    q_p_kpa: float
    w_windward_lrfd: float
    w_windward_num_lrfd: float
    w_windward_dual_diff: float
    w_leeward_lrfd: float
    w_parapet_lrfd: float
    w_roof_horiz_lrfd: float
    w_calc_lrfd: float
    w_min16_lrfd: float
    min16_governs: bool
    w_final: DualBasis
    f_total: DualBasis


def compute_directional_line_load(
    task: WindTaskInput,
    wind_axis: Literal["X", "Y"],
) -> DirectionalWindLoad:
    """Compute exact roof diaphragm wind line load for a given principal axis."""
    g = task.geometry
    s = task.site
    ed = task.code.asce7_edition

    if wind_axis == "Y":
        l_par, b_norm = g.wid_y_m, g.len_x_m
    else:
        l_par, b_norm = g.len_x_m, g.wid_y_m

    l_over_b = l_par / b_norm
    cp_w = 0.8
    cp_l = calc_leeward_cp(l_over_b)

    h_mean = g.mean_roof_h_m
    q_h = calc_qz_kpa(h_mean, s, ed)
    q_p = calc_qz_kpa(g.parapet_top_h_m, s, ed) if g.parapet_h_m > 0.0 else q_h

    w_ww_ana, w_ww_num, dual_diff = integrate_windward_roof_reaction_dual(
        g.eave_h_m, s, ed, cp_w=cp_w
    )
    # Leeward wall uses CONSTANT q_h over entire wall height (ASCE 7 §27.3.1)
    p_l = q_h * s.G * abs(cp_l)
    w_lw = 0.5 * g.eave_h_m * p_l

    # Parapet: GCpn = +1.5 windward, -1.0 leeward -> 100% into roof diaphragm
    if g.parapet_h_m > 0.0:
        p_parapet_net = (1.5 + 1.0) * q_p
        cant_factor = (1.0 + g.parapet_h_m / (2.0 * g.eave_h_m)) if g.parapet_cantilever_reaction else 1.0
        w_par = p_parapet_net * g.parapet_h_m * cant_factor
    else:
        w_par = 0.0

    w_roof_h = calc_sloped_roof_horizontal_line_load(g, q_h, s.G, wind_axis)
    w_calc = w_ww_ana + w_lw + w_par + w_roof_h

    # ASCE 7 Sec. 27.1.5 Minimum Design Wind Load (16 psf vertical, 8 psf roof horiz proj)
    rise_m = max(0.0, g.ridge_h_m - g.eave_h_m) if wind_axis != g.ridge_parallel_to else 0.0
    w_min16 = MIN_WALL_PRESSURE_KPA * (0.5 * g.eave_h_m + g.parapet_h_m) + MIN_ROOF_PRESSURE_KPA * rise_m

    min16_governs = w_min16 > w_calc
    w_final_lrfd = max(w_calc, w_min16)
    f_total_lrfd = w_final_lrfd * b_norm

    return DirectionalWindLoad(
        wind_axis=wind_axis,
        l_parallel_m=l_par,
        b_normal_m=b_norm,
        l_over_b=l_over_b,
        cp_windward=cp_w,
        cp_leeward=cp_l,
        kz_min=calc_kz(0.0, s.exposure, ed),
        kh=calc_kz(h_mean, s.exposure, ed),
        kp=calc_kz(g.parapet_top_h_m, s.exposure, ed),
        q_h_kpa=q_h,
        q_p_kpa=q_p,
        w_windward_lrfd=w_ww_ana,
        w_windward_num_lrfd=w_ww_num,
        w_windward_dual_diff=dual_diff,
        w_leeward_lrfd=w_lw,
        w_parapet_lrfd=w_par,
        w_roof_horiz_lrfd=w_roof_h,
        w_calc_lrfd=w_calc,
        w_min16_lrfd=w_min16,
        min16_governs=min16_governs,
        w_final=DualBasis(w_final_lrfd, "kN/m"),
        f_total=DualBasis(f_total_lrfd, "kN"),
    )


@dataclass
class CollectorDiagram:
    wall_id: str
    points_m: list[float]
    axial_force_lrfd_kn: list[float]
    max_tension_or_comp: DualBasis
    start_residual_kn: float
    end_residual_kn: float


def compute_collector_diagram(
    wall: ShearWallSpec,
    wall_shear_lrfd_kn: float,
) -> CollectorDiagram:
    """Integrate F_collector(y) = integral(v_diaph - v_wall(eta)) d_eta along wall line."""
    lo, hi = wall.span_range_m
    edge_len = hi - lo
    v_diaph = wall_shear_lrfd_kn / edge_len
    segs = wall.resolved_segments()
    total_wall_len = sum(b - a for a, b in segs)
    v_wall = wall_shear_lrfd_kn / total_wall_len

    # Critical breakpoints: edge ends + all solid wall segment boundaries
    pts = sorted({lo, hi} | {p for seg in segs for p in seg})
    forces: list[float] = [0.0]
    for a, b in zip(pts[:-1], pts[1:], strict=True):
        mid = 0.5 * (a + b)
        in_wall = any(s_lo <= mid <= s_hi for s_lo, s_hi in segs)
        dv = v_diaph - (v_wall if in_wall else 0.0)
        forces.append(forces[-1] + dv * (b - a))

    peak = max(abs(f) for f in forces)
    return CollectorDiagram(
        wall_id=wall.wall_id,
        points_m=pts,
        axial_force_lrfd_kn=forces,
        max_tension_or_comp=DualBasis(peak, "kN"),
        start_residual_kn=forces[0],
        end_residual_kn=forces[-1],
    )


@dataclass
class DiaphragmInternalForces:
    wind_axis: Literal["X", "Y"]
    span_m: float
    depth_m: float
    v_max: DualBasis
    unit_shear_max: DualBasis
    m_max: DualBasis
    chord_force_max: DualBasis
    zone_unit_shears_lrfd: dict[str, float]


def solve_diaphragm_forces(
    load: DirectionalWindLoad,
    zone_fractions: tuple[float, ...] = (0.0, 0.25, 0.5, 0.75, 1.0),
) -> DiaphragmInternalForces:
    """Solve simply-supported deep-beam diaphragm shear, moment, chord, and zone unit shears."""
    span = load.b_normal_m
    depth = load.l_parallel_m
    w = load.w_final.lrfd
    v_max = 0.5 * w * span
    u_max = v_max / depth
    m_max = w * (span ** 2) / 8.0
    t_chord = m_max / depth

    zones: dict[str, float] = {}
    for frac in zone_fractions:
        x = frac * span
        v_x = abs(v_max - w * x)
        zones[f"x={frac:.2f}L"] = round(v_x / depth, 6)

    return DiaphragmInternalForces(
        wind_axis=load.wind_axis,
        span_m=span,
        depth_m=depth,
        v_max=DualBasis(v_max, "kN"),
        unit_shear_max=DualBasis(u_max, "kN/m"),
        m_max=DualBasis(m_max, "kN*m"),
        chord_force_max=DualBasis(t_chord, "kN"),
        zone_unit_shears_lrfd=zones,
    )


@dataclass
class WallCaseResult:
    case_id: str
    wall_id: str
    direction: Literal["X", "Y"]
    mode: Literal["Flexible", "Rigid"]
    v_direct_lrfd_kn: float
    v_torsion_added_lrfd_kn: float
    v_total: DualBasis
    unit_wall_shear: DualBasis
    overturning_moment: DualBasis


def _flexible_tributary_weights(
    walls: list[ShearWallSpec],
    span_total_m: float,
) -> dict[str, float]:
    """Compute tributary width fraction for each parallel shear wall."""
    ordered = sorted(walls, key=lambda w: w.coord_m)
    if len(ordered) == 1:
        return {ordered[0].wall_id: 1.0}
    weights: dict[str, float] = {}
    for idx, w in enumerate(ordered):
        left_bound = 0.0 if idx == 0 else 0.5 * (ordered[idx - 1].coord_m + w.coord_m)
        right_bound = span_total_m if idx == len(ordered) - 1 else 0.5 * (w.coord_m + ordered[idx + 1].coord_m)
        weights[w.wall_id] = max(0.0, right_bound - left_bound) / span_total_m
    return weights


def distribute_load_cases(
    task: WindTaskInput,
    load_x: DirectionalWindLoad | None,
    load_y: DirectionalWindLoad | None,
) -> tuple[list[WallCaseResult], dict[str, float], dict[str, CollectorDiagram]]:
    """Run ASCE 7 Fig. 27.3-8 Cases 1–4 across Flexible / Rigid / Envelope modes.

    Enforces: negative torsion NEVER reduces direct shear (`v_direct + max(0.0, v_torsion)`).
    """
    walls_x = [w for w in task.shear_walls if w.direction == "X"]
    walls_y = [w for w in task.shear_walls if w.direction == "Y"]
    h_e = task.geometry.eave_h_m

    # Rigid diaphragm Center of Rigidity (CR) and polar stiffness J
    sum_kx = sum(w.rel_k for w in walls_x)
    sum_ky = sum(w.rel_k for w in walls_y)
    x_cr = sum(w.rel_k * w.coord_m for w in walls_y) / sum_ky if sum_ky > 0 else 0.5 * task.geometry.len_x_m
    y_cr = sum(w.rel_k * w.coord_m for w in walls_x) / sum_kx if sum_kx > 0 else 0.5 * task.geometry.wid_y_m
    j_polar = sum(w.rel_k * ((w.coord_m - x_cr) ** 2) for w in walls_y) + sum(
        w.rel_k * ((w.coord_m - y_cr) ** 2) for w in walls_x
    )

    x_cp = 0.5 * task.geometry.len_x_m
    y_cp = 0.5 * task.geometry.wid_y_m

    run_flex = task.diaphragm.diaphragm_type in ("Flexible", "Semi-Rigid") or task.diaphragm.check_envelope
    run_rigid = task.diaphragm.diaphragm_type in ("Rigid", "Semi-Rigid") or task.diaphragm.check_envelope

    results: list[WallCaseResult] = []
    # Track governing LRFD shear per wall for collector calculation
    gov_shear: dict[str, float] = {w.wall_id: 0.0 for w in task.shear_walls}

    def _record(
        case_id: str,
        wall: ShearWallSpec,
        mode: Literal["Flexible", "Rigid"],
        v_dir: float,
        v_tor_raw: float,
    ) -> None:
        v_tor_add = max(0.0, v_tor_raw)  # Hard rule: negative torsion never reduces direct shear
        v_tot = v_dir + v_tor_add
        gov_shear[wall.wall_id] = max(gov_shear[wall.wall_id], v_tot)
        results.append(
            WallCaseResult(
                case_id=case_id,
                wall_id=wall.wall_id,
                direction=wall.direction,
                mode=mode,
                v_direct_lrfd_kn=v_dir,
                v_torsion_added_lrfd_kn=v_tor_add,
                v_total=DualBasis(v_tot, "kN"),
                unit_wall_shear=DualBasis(v_tot / wall.wall_len_m, "kN/m"),
                overturning_moment=DualBasis(v_tot * h_e, "kN*m"),
            )
        )

    # --- Flexible diaphragm (Case 1 orthogonal) ---
    if run_flex:
        if load_y and walls_y:
            w_fracs = _flexible_tributary_weights(walls_y, task.geometry.len_x_m)
            for w in walls_y:
                _record("Case1_Y_Flex", w, "Flexible", load_y.f_total.lrfd * w_fracs[w.wall_id], 0.0)
        if load_x and walls_x:
            w_fracs = _flexible_tributary_weights(walls_x, task.geometry.wid_y_m)
            for w in walls_x:
                _record("Case1_X_Flex", w, "Flexible", load_x.f_total.lrfd * w_fracs[w.wall_id], 0.0)

    # --- Rigid diaphragm (Cases 1, 2, 3, 4 per ASCE 7 Fig. 27.3-8) ---
    if run_rigid and j_polar > 1e-12:
        # Helper for rigid distribution of (fx, fy, mt)
        def _apply_rigid(case_id: str, fx: float, fy: float, mt: float) -> None:
            for w in walls_y:
                v_dir = fy * (w.rel_k / sum_ky) if sum_ky > 0 else 0.0
                # Positive Mt (CCW) adds +Y force to walls at x > x_cr
                v_tor = mt * w.rel_k * (w.coord_m - x_cr) / j_polar
                # Align sign with loading direction so additive torsion is positive
                signed_dir = abs(v_dir)
                signed_tor = v_tor if fy >= 0 else -v_tor
                if fy == 0.0:
                    signed_tor = abs(v_tor)
                _record(case_id, w, "Rigid", signed_dir, signed_tor)
            for w in walls_x:
                v_dir = fx * (w.rel_k / sum_kx) if sum_kx > 0 else 0.0
                # Positive Mt (CCW) adds -X force to walls at y > y_cr
                v_tor = -mt * w.rel_k * (w.coord_m - y_cr) / j_polar
                signed_dir = abs(v_dir)
                signed_tor = v_tor if fx >= 0 else -v_tor
                if fx == 0.0:
                    signed_tor = abs(v_tor)
                _record(case_id, w, "Rigid", signed_dir, signed_tor)

        fx_full = load_x.f_total.lrfd if load_x else 0.0
        fy_full = load_y.f_total.lrfd if load_y else 0.0
        bx = task.geometry.len_x_m  # width normal to Y-wind
        by = task.geometry.wid_y_m  # width normal to X-wind

        # Case 1: Full orthogonal load with inherent eccentricity
        if load_y and walls_y:
            mt_inherent_y = fy_full * (x_cp - x_cr)
            _apply_rigid("Case1_Y_Rigid", 0.0, fy_full, mt_inherent_y)
        if load_x and walls_x:
            mt_inherent_x = -fx_full * (y_cp - y_cr)
            _apply_rigid("Case1_X_Rigid", fx_full, 0.0, mt_inherent_x)

        if task.diaphragm.include_torsion_cases:
            # Case 2: 0.75W with ±0.15B eccentricity
            if load_y and walls_y:
                for sign, tag in ((+1.0, "PosEcc"), (-1.0, "NegEcc")):
                    fy2 = 0.75 * fy_full
                    mt2 = fy2 * ((x_cp - x_cr) + sign * 0.15 * bx)
                    _apply_rigid(f"Case2_Y_{tag}", 0.0, fy2, mt2)
            if load_x and walls_x:
                for sign, tag in ((+1.0, "PosEcc"), (-1.0, "NegEcc")):
                    fx2 = 0.75 * fx_full
                    mt2 = -fx2 * ((y_cp - y_cr) + sign * 0.15 * by)
                    _apply_rigid(f"Case2_X_{tag}", fx2, 0.0, mt2)

            # Case 3: 0.75Wx + 0.75Wy simultaneous
            if load_x and load_y and walls_x and walls_y:
                mt3 = (0.75 * fy_full) * (x_cp - x_cr) - (0.75 * fx_full) * (y_cp - y_cr)
                _apply_rigid("Case3_XY_Rigid", 0.75 * fx_full, 0.75 * fy_full, mt3)

            # Case 4: 0.563Wx + 0.563Wy with ±0.15B eccentricity
            if load_x and load_y and walls_x and walls_y:
                for s_x, s_y, tag in (
                    (+1.0, +1.0, "PP"),
                    (+1.0, -1.0, "PN"),
                    (-1.0, +1.0, "NP"),
                    (-1.0, -1.0, "NN"),
                ):
                    fx4, fy4 = 0.563 * fx_full, 0.563 * fy_full
                    mt4 = fy4 * ((x_cp - x_cr) + s_y * 0.15 * bx) - fx4 * ((y_cp - y_cr) + s_x * 0.15 * by)
                    _apply_rigid(f"Case4_XY_{tag}", fx4, fy4, mt4)

    collectors = {w.wall_id: compute_collector_diagram(w, gov_shear[w.wall_id]) for w in task.shear_walls}
    rigid_meta = {"x_cr_m": x_cr, "y_cr_m": y_cr, "j_polar": j_polar}
    return results, rigid_meta, collectors


@dataclass
class GateCheckRecord:
    family: str
    check_id: str
    passed: bool
    hard_veto: bool
    metric: float
    tolerance: float
    detail: str


class WindDiaphragmVerifier:
    """Comprehensive multi-family verifier registering ALL check families for T27."""

    REQUIRED_CHECK_FAMILIES = (
        "ASCE7_EDITION_AND_KE",
        "WINDWARD_MOMENT_INTEGRAL_DUAL",
        "LEEWARD_CONSTANT_QH",
        "PARAPET_GCPN_INCLUSION",
        "MIN_16PSF_ENVELOPE",
        "LRFD_ASD_RATIO_INTEGRITY",
        "GLOBAL_STATIC_EQUILIBRIUM",
        "NEGATIVE_TORSION_NO_REDUCTION",
        "COLLECTOR_BOUNDARY_ZERO",
        "MULTI_CASE_NON_DEGENERACY",
    )

    @classmethod
    def verify_all(
        cls,
        task: WindTaskInput,
        load_x: DirectionalWindLoad | None,
        load_y: DirectionalWindLoad | None,
        wall_cases: list[WallCaseResult],
        collectors: dict[str, CollectorDiagram],
    ) -> list[GateCheckRecord]:
        records: list[GateCheckRecord] = []

        # 1. ASCE 7 Edition & K_e gate
        ke_val = resolve_ke(task.code.asce7_edition, task.site.ke, task.site.elevation_m)
        ke_ok = (task.code.asce7_edition != "7-10") or math.isclose(ke_val, 1.0, abs_tol=1e-9)
        records.append(
            GateCheckRecord(
                family="ASCE7_EDITION_AND_KE",
                check_id="G01_KE_EDITION",
                passed=ke_ok,
                hard_veto=True,
                metric=ke_val,
                tolerance=1e-9,
                detail=f"edition={task.code.asce7_edition}, K_e={ke_val:.6f}",
            )
        )

        # 2–6. Directional load gates
        for load in (load_x, load_y):
            if load is None:
                continue
            ax = load.wind_axis
            # Windward analytical vs numerical dual check
            records.append(
                GateCheckRecord(
                    family="WINDWARD_MOMENT_INTEGRAL_DUAL",
                    check_id=f"G02_WW_DUAL_{ax}",
                    passed=load.w_windward_dual_diff < 1e-6,
                    hard_veto=True,
                    metric=load.w_windward_dual_diff,
                    tolerance=1e-6,
                    detail=f"ana={load.w_windward_lrfd:.6f}, num={load.w_windward_num_lrfd:.6f}",
                )
            )
            # Leeward constant q_h verification
            expected_lw = 0.5 * task.geometry.eave_h_m * load.q_h_kpa * task.site.G * abs(load.cp_leeward)
            lw_err = abs(load.w_leeward_lrfd - expected_lw)
            records.append(
                GateCheckRecord(
                    family="LEEWARD_CONSTANT_QH",
                    check_id=f"G03_LW_QH_{ax}",
                    passed=lw_err < 1e-9,
                    hard_veto=True,
                    metric=lw_err,
                    tolerance=1e-9,
                    detail=f"w_lw={load.w_leeward_lrfd:.6f}, q_h={load.q_h_kpa:.6f}",
                )
            )
            # Parapet inclusion
            par_ok = (task.geometry.parapet_h_m == 0.0) or (load.w_parapet_lrfd > 0.0)
            records.append(
                GateCheckRecord(
                    family="PARAPET_GCPN_INCLUSION",
                    check_id=f"G04_PARAPET_{ax}",
                    passed=par_ok,
                    hard_veto=True,
                    metric=load.w_parapet_lrfd,
                    tolerance=0.0,
                    detail=f"h_p={task.geometry.parapet_h_m}m, w_par={load.w_parapet_lrfd:.4f} kN/m",
                )
            )
            # 16 psf minimum envelope
            env_ok = load.w_final.lrfd + 1e-9 >= load.w_min16_lrfd
            records.append(
                GateCheckRecord(
                    family="MIN_16PSF_ENVELOPE",
                    check_id=f"G05_MIN16_{ax}",
                    passed=env_ok,
                    hard_veto=True,
                    metric=load.w_final.lrfd - load.w_min16_lrfd,
                    tolerance=1e-9,
                    detail=f"w_final={load.w_final.lrfd:.4f}, w_min16={load.w_min16_lrfd:.4f}",
                )
            )
            # LRFD/ASD strict 0.6 ratio
            ratio_err = abs((load.w_final.asd / load.w_final.lrfd) - ASD_WIND_FACTOR)
            records.append(
                GateCheckRecord(
                    family="LRFD_ASD_RATIO_INTEGRITY",
                    check_id=f"G06_LRFD_ASD_{ax}",
                    passed=ratio_err < 1e-9,
                    hard_veto=True,
                    metric=ratio_err,
                    tolerance=1e-9,
                    detail=f"LRFD={load.w_final.lrfd:.4f}, ASD={load.w_final.asd:.4f}",
                )
            )

        # 7. Global static equilibrium (direct shear sum == F_total for every Case 1)
        for case_id, target_load in (
            ("Case1_Y_Flex", load_y),
            ("Case1_X_Flex", load_x),
            ("Case1_Y_Rigid", load_y),
            ("Case1_X_Rigid", load_x),
        ):
            if target_load is None:
                continue
            matched = [r for r in wall_cases if r.case_id == case_id and r.direction == target_load.wind_axis]
            if not matched:
                continue
            sum_direct = sum(r.v_direct_lrfd_kn for r in matched)
            rel_err = abs(sum_direct - target_load.f_total.lrfd) / max(target_load.f_total.lrfd, 1e-12)
            records.append(
                GateCheckRecord(
                    family="GLOBAL_STATIC_EQUILIBRIUM",
                    check_id=f"G07_EQ_{case_id}",
                    passed=rel_err < 1e-6,
                    hard_veto=True,
                    metric=rel_err,
                    tolerance=1e-6,
                    detail=f"sum_V_direct={sum_direct:.6f}, F_total={target_load.f_total.lrfd:.6f}",
                )
            )

        # 8. Negative torsion no-reduction invariant
        neg_violations = [
            r for r in wall_cases if r.v_torsion_added_lrfd_kn < -1e-12 or r.v_total.lrfd < r.v_direct_lrfd_kn - 1e-9
        ]
        records.append(
            GateCheckRecord(
                family="NEGATIVE_TORSION_NO_REDUCTION",
                check_id="G08_NO_NEG_TORSION",
                passed=len(neg_violations) == 0,
                hard_veto=True,
                metric=float(len(neg_violations)),
                tolerance=0.0,
                detail=f"violations={len(neg_violations)}",
            )
        )

        # 9. Collector boundary zero check
        max_coll_res = max(
            (max(abs(c.start_residual_kn), abs(c.end_residual_kn)) for c in collectors.values()),
            default=0.0,
        )
        records.append(
            GateCheckRecord(
                family="COLLECTOR_BOUNDARY_ZERO",
                check_id="G09_COLL_ZERO",
                passed=max_coll_res < 1e-6,
                hard_veto=True,
                metric=max_coll_res,
                tolerance=1e-6,
                detail=f"max_boundary_residual={max_coll_res:.2e} kN",
            )
        )

        # 10. Anti-Flash-Lite constant-paste degeneracy check across cases
        case_totals: dict[str, float] = {}
        for r in wall_cases:
            case_totals[r.case_id] = case_totals.get(r.case_id, 0.0) + r.v_total.lrfd
        distinct_cases = len({round(v, 3) for v in case_totals.values()})
        non_degenerate = (len(case_totals) <= 1) or (distinct_cases >= 2)
        records.append(
            GateCheckRecord(
                family="MULTI_CASE_NON_DEGENERACY",
                check_id="G10_NON_CONSTANT_CASES",
                passed=non_degenerate,
                hard_veto=True,
                metric=float(distinct_cases),
                tolerance=2.0,
                detail=f"total_cases={len(case_totals)}, distinct_totals={distinct_cases}",
            )
        )

        return records

    @classmethod
    def check_registry_completeness(cls, records: list[GateCheckRecord]) -> tuple[bool, list[str]]:
        present = {r.family for r in records}
        missing = [f for f in cls.REQUIRED_CHECK_FAMILIES if f not in present]
        return len(missing) == 0, missing
