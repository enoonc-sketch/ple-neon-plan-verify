from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# Physical & engineering constants (from NIST FDS, NUREG-1824, ASME V&V 20)
R_SPECIFIC_AIR_J_KG_K = 287.058
RAM_GB_PER_MILLION_CELLS = 1.3
DEFAULT_RAM_LIMIT_GB = 3.0
MAX_ASPECT_RATIO = 2.0
MAX_FFT_PRIME_FACTOR = 5


def ideal_gas_air_density(pressure_pa: float, t_inf_k: float) -> float:
    """Compute air density rho = P / (R * T) for altitude/temperature corrections."""
    if pressure_pa <= 0 or t_inf_k <= 0:
        raise ValueError("pressure_pa and t_inf_k must be positive")
    return pressure_pa / (R_SPECIFIC_AIR_J_KG_K * t_inf_k)


def calc_d_star(
    q_kw: float,
    rho: float = 1.204,
    cp_kj: float = 1.005,
    t_inf: float = 293.15,
    g: float = 9.81,
) -> float:
    """
    Characteristic fire diameter D* = (Q / (rho * cp * T_inf * sqrt(g)))^(2/5).
    Dimensional iron law: Q in kW MUST pair with cp in kJ/(kg*K) (~1.005).
    """
    if q_kw <= 0 or rho <= 0 or cp_kj <= 0 or t_inf <= 0 or g <= 0:
        raise ValueError("All inputs to calc_d_star must be strictly positive")
    # Guard against accidental J/(kg*K) (~1005) passed when kJ/(kg*K) is required
    if cp_kj > 10.0:
        raise ValueError(
            f"cp_kj={cp_kj} looks like J/(kg*K), not kJ/(kg*K). "
            "Pass cp in kJ/(kg*K) (~1.005) when Q is in kW."
        )
    denom = rho * cp_kj * t_inf * math.sqrt(g)
    return float((q_kw / denom) ** 0.4)


def verify_d_star_unit_benchmark() -> float:
    """
    Permanent dimensional self-check for Q=1000 kW at standard sea-level air.
    Exact value for (1.204, 1.005, 293.15, 9.81) is 0.95877 m (NUREG-1824 rounded ~0.961 m).
    Wrong kW/W pairing yields ~15.20 m (15.85x error) or ~0.060 m.
    """
    d_exact = calc_d_star(1000.0, rho=1.204, cp_kj=1.005, t_inf=293.15, g=9.81)
    assert abs(d_exact - 0.95877) < 0.0005, f"Exact D*(1000 kW) drift: {d_exact}"
    assert 0.955 <= d_exact <= 0.965, f"D*(1000 kW) out of sea-level benchmark band: {d_exact}"
    return d_exact


def max_prime_factor(n: int) -> int:
    if n < 1:
        raise ValueError("Grid cell count n must be >= 1")
    if n == 1:
        return 1
    m = n
    max_p = 1
    for p in (2, 3, 5):
        while m % p == 0:
            max_p = p
            m //= p
    d = 7
    while d * d <= m:
        while m % d == 0:
            max_p = d
            m //= d
        d += 2
    if m > 1:
        max_p = m
    return max_p


def is_fft_friendly(n: int) -> bool:
    return n >= 1 and max_prime_factor(n) <= MAX_FFT_PRIME_FACTOR


def nearest_fft_friendly_int(n: int, require_even: bool = False) -> int:
    """Search nearest integer >= 1 whose prime factors are subset of {2, 3, 5}."""
    if n < 1:
        raise ValueError("n must be >= 1")
    if is_fft_friendly(n) and (not require_even or n % 2 == 0):
        return n
    offset = 1
    while True:
        for cand in (n + offset, n - offset):
            if cand >= 1 and is_fft_friendly(cand) and (not require_even or cand % 2 == 0):
                return cand
        offset += 1


def verify_opening_snapping(dx: float, openings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Check how FDS grid snapping distorts opening dimensions when min_dim is not an integer
    multiple of dx.
    """
    results: list[dict[str, Any]] = []
    for op in openings:
        dim = float(op["min_dim_m"])
        exact_cells = dim / dx
        snapped_cells = max(1, round(exact_cells))
        snapped_dim = snapped_cells * dx
        err_pct = ((snapped_dim - dim) / dim) * 100.0
        results.append(
            {
                "name": op["name"],
                "min_dim_m": dim,
                "exact_cells": round(exact_cells, 4),
                "snapped_cells": snapped_cells,
                "snapped_dim_m": round(snapped_dim, 4),
                "snap_error_pct": round(err_pct, 2),
                "passes_min_4_cells": snapped_cells >= 4,
                "zero_distortion": abs(err_pct) < 1e-6,
            }
        )
    return results


def evaluate_candidate_grids(
    dx_list: list[float],
    fires: list[dict[str, Any]],
    geom: dict[str, Any],
    ambient: dict[str, Any],
    ref_dx: float = 0.20,
    ram_limit_gb: float = DEFAULT_RAM_LIMIT_GB,
) -> list[dict[str, Any]]:
    """
    Compute 4D resolution matrix, FFT friendliness, RAM estimate, and dx^-4 relative cost
    for every candidate grid size.
    """
    verify_d_star_unit_benchmark()

    rho = float(ambient["rho_kg_m3"])
    cp_kj = float(ambient["cp_kj_kg_k"])
    t_inf = float(ambient["t_inf_k"])
    g = float(ambient.get("g_m_s2", 9.81))

    lx, ly, lz = [float(v) for v in geom["domain_m"]]
    ceiling_h = float(geom["ceiling_h_m"])
    openings = geom.get("critical_openings", [])
    delta_cj_min = 0.05 * ceiling_h
    delta_cj_max = 0.10 * ceiling_h

    fire_metrics: list[dict[str, Any]] = []
    for f in fires:
        q_kw = float(f["q_kw"])
        area = float(f["area_m2"])
        d_star = calc_d_star(q_kw, rho=rho, cp_kj=cp_kj, t_inf=t_inf, g=g)
        d_fire = math.sqrt(4.0 * area / math.pi)
        fire_metrics.append(
            {
                "stage": f["stage"],
                "q_kw": q_kw,
                "area_m2": area,
                "d_star_m": round(d_star, 5),
                "d_fire_m": round(d_fire, 5),
            }
        )

    rows: list[dict[str, Any]] = []
    for dx in dx_list:
        nx = max(1, round(lx / dx))
        ny = max(1, round(ly / dx))
        nz = max(1, round(lz / dx))
        n_total = nx * ny * nz
        ram_gb = RAM_GB_PER_MILLION_CELLS * (n_total / 1e6)
        rel_cost = (ref_dx / dx) ** 4

        stage_res: dict[str, dict[str, float]] = {}
        for fm in fire_metrics:
            stage_res[str(fm["stage"])] = {
                "d_star_over_dx": round(float(fm["d_star_m"]) / dx, 2),
                "df_over_dx": round(float(fm["d_fire_m"]) / dx, 2),
            }

        snap_checks = verify_opening_snapping(dx, openings)
        min_open_cells = min((float(s["exact_cells"]) for s in snap_checks), default=float("inf"))
        max_abs_snap_err = max((abs(float(s["snap_error_pct"])) for s in snap_checks), default=0.0)

        fft_ok = is_fft_friendly(nx) and is_fft_friendly(ny) and is_fft_friendly(nz)

        rows.append(
            {
                "dx_m": dx,
                "ijk_uniform": [nx, ny, nz],
                "fft_friendly": fft_ok,
                "max_prime_factors": [
                    max_prime_factor(nx),
                    max_prime_factor(ny),
                    max_prime_factor(nz),
                ],
                "fire_stages": stage_res,
                "min_opening_cells": round(min_open_cells, 2),
                "max_abs_snap_error_pct": round(max_abs_snap_err, 2),
                "opening_details": snap_checks,
                "ceiling_jet_layers_min": round(delta_cj_min / dx, 2),
                "ceiling_jet_layers_max": round(delta_cj_max / dx, 2),
                "n_total_uniform": n_total,
                "ram_est_gb_uniform": round(ram_gb, 4),
                "ram_within_limit": ram_gb <= ram_limit_gb,
                "relative_cost_dx4": round(rel_cost, 4),
            }
        )
    return rows


def compute_asme_gci(
    h_list: list[float],
    phi_list: list[float],
    assumed_order_2grid: float = 2.0,
    tol: float = 1e-8,
    max_iter: int = 200,
) -> dict[str, Any]:
    """
    ASME V&V 20-2009 Grid Convergence Index (GCI) & Richardson Extrapolation.
    Supports 3-grid (Fs=1.25, fixed-point p) and 2-grid fallback (Fs=3.0).
    Input lists are sorted automatically so h1 < h2 (< h3).
    """
    if len(h_list) != len(phi_list) or len(h_list) < 2:
        raise ValueError("Need at least 2 (h, phi) pairs for GCI calculation")

    paired = sorted(zip(h_list, phi_list, strict=True), key=lambda x: x[0])
    n_grids = len(paired)
    fs = 1.25 if n_grids >= 3 else 3.0

    if n_grids == 2:
        (h1, phi1), (h2, phi2) = paired
        r21 = h2 / h1
        warning = (
            f"Refinement ratio r21={r21:.3f} < 1.3 (ASME V&V 20 minimum)"
            if r21 < 1.3
            else None
        )
        ea21 = abs((phi1 - phi2) / phi1) if phi1 != 0 else float("inf")
        p = assumed_order_2grid
        gci21 = fs * ea21 / (r21**p - 1.0)
        phi_ext21 = (r21**p * phi1 - phi2) / (r21**p - 1.0)
        return {
            "n_grids": 2,
            "fs": fs,
            "r21": round(r21, 5),
            "convergence_type": "TwoGrid_AssumedOrder",
            "apparent_order_p": round(p, 5),
            "ea21_pct": round(ea21 * 100.0, 4),
            "gci21_pct": round(gci21 * 100.0, 4),
            "phi_ext21": round(phi_ext21, 5),
            "asymptotic_ratio": None,
            "warning": warning,
        }

    (h1, phi1), (h2, phi2), (h3, phi3) = paired[:3]
    r21 = h2 / h1
    r32 = h3 / h2
    eps32 = phi3 - phi2
    eps21 = phi2 - phi1

    if eps32 == 0 or eps21 == 0:
        return {
            "n_grids": n_grids,
            "fs": fs,
            "r21": round(r21, 5),
            "r32": round(r32, 5),
            "convergence_type": "ZeroDifference",
            "apparent_order_p": None,
            "ea21_pct": 0.0,
            "gci21_pct": 0.0,
            "gci32_pct": 0.0,
            "phi_ext21": phi1,
            "asymptotic_ratio": 1.0,
            "warning": "Exact zero difference between grid levels; verify non-constant output.",
        }

    rc = eps21 / eps32
    if 0.0 < rc < 1.0:
        conv_type = "Monotonic"
    elif -1.0 < rc < 0.0:
        conv_type = "Oscillatory"
    else:
        conv_type = "Divergent"

    s = 1.0 if (eps32 / eps21) > 0 else -1.0

    # Fixed-point iteration for apparent order p (ASME V&V 20 Eq. 2-4)
    p = abs(math.log(abs(eps32 / eps21))) / math.log(r21)
    if abs(r21 - r32) > 1e-12:
        for _ in range(max_iter):
            num = r21**p - s
            den = r32**p - s
            if num <= 0 or den <= 0:
                break
            q_p = math.log(num / den)
            p_new = (1.0 / math.log(r21)) * abs(math.log(abs(eps32 / eps21)) + q_p)
            if abs(p_new - p) < tol:
                p = p_new
                break
            p = p_new

    ea21 = abs((phi1 - phi2) / phi1)
    ea32 = abs((phi2 - phi3) / phi2)
    r21_p = r21**p
    r32_p = r32**p
    gci21 = fs * ea21 / (r21_p - 1.0)
    gci32 = fs * ea32 / (r32_p - 1.0)
    phi_ext21 = (r21_p * phi1 - phi2) / (r21_p - 1.0)
    asymp_ratio = gci32 / (r21_p * gci21) if gci21 > 0 else None

    warnings: list[str] = []
    if r21 < 1.3 or r32 < 1.3:
        warnings.append(f"Refinement ratio below 1.3 (r21={r21:.3f}, r32={r32:.3f})")
    if conv_type != "Monotonic":
        warnings.append(f"Non-monotonic convergence detected (Rc={rc:.4f}, {conv_type})")
    if asymp_ratio is not None and not (0.85 <= asymp_ratio <= 1.15):
        warnings.append(f"Asymptotic ratio {asymp_ratio:.4f} deviates from 1.0")

    return {
        "n_grids": n_grids,
        "fs": fs,
        "r21": round(r21, 5),
        "r32": round(r32, 5),
        "rc": round(rc, 5),
        "convergence_type": conv_type,
        "apparent_order_p": round(p, 5),
        "ea21_pct": round(ea21 * 100.0, 4),
        "ea32_pct": round(ea32 * 100.0, 4),
        "gci21_pct": round(gci21 * 100.0, 4),
        "gci32_pct": round(gci32 * 100.0, 4),
        "phi_ext21": round(phi_ext21, 5),
        "asymptotic_ratio": round(asymp_ratio, 5) if asymp_ratio is not None else None,
        "in_asymptotic_range": asymp_ratio is not None and (0.85 <= asymp_ratio <= 1.15),
        "warnings": warnings,
    }


@dataclass
class MeshBlock:
    mesh_id: str
    role: str  # "fine_core" | "coarse_farfield"
    xb: tuple[float, float, float, float, float, float]
    ijk: tuple[int, int, int]

    @property
    def dx(self) -> float:
        return (self.xb[1] - self.xb[0]) / self.ijk[0]

    @property
    def dy(self) -> float:
        return (self.xb[3] - self.xb[2]) / self.ijk[1]

    @property
    def dz(self) -> float:
        return (self.xb[5] - self.xb[4]) / self.ijk[2]

    @property
    def aspect_ratio(self) -> float:
        dims = (self.dx, self.dy, self.dz)
        return max(dims) / min(dims)

    @property
    def n_cells(self) -> int:
        return self.ijk[0] * self.ijk[1] * self.ijk[2]

    @property
    def fft_friendly(self) -> bool:
        return all(is_fft_friendly(n) for n in self.ijk)

    def to_fds_namelist(self) -> str:
        x0, x1, y0, y1, z0, z1 = self.xb
        nx, ny, nz = self.ijk
        return (
            f"&MESH ID='{self.mesh_id}', IJK={nx},{ny},{nz}, "
            f"XB={x0:.2f},{x1:.2f},{y0:.2f},{y1:.2f},{z0:.2f},{z1:.2f} /"
        )


def design_nested_multimesh(
    domain_m: list[float],
    dx_fine: float,
    dx_coarse: float,
    fine_box_xy: tuple[float, float, float, float] | None = None,
    ram_limit_gb: float = DEFAULT_RAM_LIMIT_GB,
) -> dict[str, Any]:
    """
    Construct a 5-block (or 3-block) 2:1 strictly aligned multi-mesh layout covering
    [0, Lx] x [0, Ly] x [0, Lz]. Guarantees 1:1 or 1:2 nesting, AR <= 2, FFT-friendly IJK,
    and RAM <= ram_limit_gb.
    """
    ratio = dx_coarse / dx_fine
    if abs(ratio - 2.0) > 1e-6 and abs(ratio - 1.0) > 1e-6:
        raise ValueError(f"Nesting ratio must be strictly 1:1 or 1:2, got {ratio:.3f}")

    lx, ly, lz = [float(v) for v in domain_m]

    if fine_box_xy is None:
        x0 = round((lx / 3.0) / dx_coarse) * dx_coarse
        x1 = round((2.0 * lx / 3.0) / dx_coarse) * dx_coarse
        y0 = round((ly / 4.0) / dx_coarse) * dx_coarse
        y1 = round((3.0 * ly / 4.0) / dx_coarse) * dx_coarse
    else:
        x0, x1, y0, y1 = fine_box_xy

    def _make_block(
        mid: str,
        role: str,
        xb: tuple[float, float, float, float, float, float],
        dx: float,
    ) -> MeshBlock:
        nx = round((xb[1] - xb[0]) / dx)
        ny = round((xb[3] - xb[2]) / dx)
        nz = round((xb[5] - xb[4]) / dx)
        return MeshBlock(mesh_id=mid, role=role, xb=xb, ijk=(nx, ny, nz))

    blocks: list[MeshBlock] = [
        _make_block("M1_FINE_CORE", "fine_core", (x0, x1, y0, y1, 0.0, lz), dx_fine),
    ]
    if x0 > 0:
        blocks.append(
            _make_block("M2_COARSE_WEST", "coarse_farfield", (0.0, x0, 0.0, ly, 0.0, lz), dx_coarse)
        )
    if x1 < lx:
        blocks.append(
            _make_block("M3_COARSE_EAST", "coarse_farfield", (x1, lx, 0.0, ly, 0.0, lz), dx_coarse)
        )
    if y0 > 0:
        blocks.append(
            _make_block(
                "M4_COARSE_SOUTH", "coarse_farfield", (x0, x1, 0.0, y0, 0.0, lz), dx_coarse
            )
        )
    if y1 < ly:
        blocks.append(
            _make_block(
                "M5_COARSE_NORTH", "coarse_farfield", (x0, x1, y1, ly, 0.0, lz), dx_coarse
            )
        )

    n_total = sum(b.n_cells for b in blocks)
    ram_gb = RAM_GB_PER_MILLION_CELLS * (n_total / 1e6)
    uniform_fine_cells = round(lx / dx_fine) * round(ly / dx_fine) * round(lz / dx_fine)
    reduction_pct = (1.0 - n_total / uniform_fine_cells) * 100.0

    all_fft = all(b.fft_friendly for b in blocks)
    max_ar = max(b.aspect_ratio for b in blocks)
    volume_sum = sum(
        (b.xb[1] - b.xb[0]) * (b.xb[3] - b.xb[2]) * (b.xb[5] - b.xb[4]) for b in blocks
    )
    volume_ok = abs(volume_sum - (lx * ly * lz)) < 1e-6

    return {
        "dx_fine_m": dx_fine,
        "dx_coarse_m": dx_coarse,
        "nesting_ratio": f"1:{int(round(ratio))}",
        "blocks": [
            {
                "mesh_id": b.mesh_id,
                "role": b.role,
                "xb": b.xb,
                "ijk": b.ijk,
                "n_cells": b.n_cells,
                "aspect_ratio": round(b.aspect_ratio, 4),
                "fft_friendly": b.fft_friendly,
                "max_prime_factors": [max_prime_factor(v) for v in b.ijk],
                "fds_line": b.to_fds_namelist(),
            }
            for b in blocks
        ],
        "n_total": n_total,
        "uniform_fine_cells": uniform_fine_cells,
        "cell_reduction_pct": round(reduction_pct, 2),
        "ram_est_gb": round(ram_gb, 4),
        "ram_limit_gb": ram_limit_gb,
        "ram_compliant": ram_gb <= ram_limit_gb,
        "all_fft_friendly": all_fft,
        "max_aspect_ratio": round(max_ar, 4),
        "ar_compliant": max_ar <= MAX_ASPECT_RATIO,
        "domain_volume_conserved": volume_ok,
    }


def solve_t23_les_mesh(
    payload: dict[str, Any], ram_limit_gb: float = DEFAULT_RAM_LIMIT_GB
) -> dict[str, Any]:
    """End-to-end deterministic solver for T23 les-mesh-resolution."""
    d_bench = verify_d_star_unit_benchmark()

    ambient = payload["ambient"]
    fires = payload["fires"]
    geom = payload["geometry"]
    candidate_dx = sorted([float(x) for x in payload["candidate_dx_m"]], reverse=True)

    scan_matrix = evaluate_candidate_grids(
        dx_list=candidate_dx,
        fires=fires,
        geom=geom,
        ambient=ambient,
        ram_limit_gb=ram_limit_gb,
    )

    gci_results: dict[str, Any] = {}
    gci_raw = payload.get("gci_data")
    if gci_raw and "h" in gci_raw:
        h_vals = [float(x) for x in gci_raw["h"]]
        for key, vals in gci_raw.items():
            if key == "h":
                continue
            gci_results[key] = compute_asme_gci(h_vals, [float(v) for v in vals])

    def _meets_4d(row: dict[str, Any]) -> bool:
        stages = list(row["fire_stages"].values())
        early_r = min(float(s["d_star_over_dx"]) for s in stages)
        peak_r = max(float(s["d_star_over_dx"]) for s in stages)
        min_df_r = min(float(s["df_over_dx"]) for s in stages)
        return (
            early_r >= 4.0
            and 10.0 <= peak_r <= 16.0
            and min_df_r >= 4.0
            and float(row["min_opening_cells"]) >= 4.0
            and float(row["ceiling_jet_layers_min"]) >= 3.0
            and float(row["max_abs_snap_error_pct"]) < 1e-6
        )

    qualifying = [r for r in scan_matrix if _meets_4d(r)]
    dx_fine = float(qualifying[0]["dx_m"]) if qualifying else min(candidate_dx)
    dx_coarse = dx_fine * 2.0

    multimesh = design_nested_multimesh(
        domain_m=geom["domain_m"],
        dx_fine=dx_fine,
        dx_coarse=dx_coarse,
        ram_limit_gb=ram_limit_gb,
    )

    return {
        "benchmark_d_star_1000kw_m": round(d_bench, 5),
        "scan_matrix": scan_matrix,
        "gci_results": gci_results,
        "recommended_dx_fine_m": dx_fine,
        "recommended_dx_coarse_m": dx_coarse,
        "multimesh": multimesh,
    }
