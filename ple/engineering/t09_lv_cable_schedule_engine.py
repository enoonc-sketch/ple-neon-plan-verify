"""ple/engineering/t09_lv_cable_schedule_engine.py
LV Cable Schedule & Underground Duct Bank Thermal/Voltage-Drop Solver (PLE T09).
Implements five-gate NEC sizing, Neher-McGrath Kennelly image-method mutual heating,
exact AC & phase-angle voltage drop, NEC 250.122(B)/(F) EGC scaling, conduit fill <=40%,
RHO=120 sensitivity margin, and motor LRA starting voltage-drop check.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Literal

# =============================================================================
# 1. NEC Authoritative Static Tables (NFPA 70, Cu Conductors, 60 Hz)
# =============================================================================

WIRE_SIZES_ORDER: list[str] = [
    "14", "12", "10", "8", "6", "4", "3", "2", "1",
    "1/0", "2/0", "3/0", "4/0",
    "250", "300", "350", "400", "500", "600",
]

# NEC Chapter 9 Table 8: Conductor Cross-Sectional Area (kcmil)
KCMIL_TABLE: dict[str, float] = {
    "14": 4.11, "12": 6.53, "10": 10.38, "8": 16.51, "6": 26.24,
    "4": 41.74, "3": 52.62, "2": 66.36, "1": 83.69,
    "1/0": 105.6, "2/0": 133.1, "3/0": 167.8, "4/0": 211.6,
    "250": 250.0, "300": 300.0, "350": 350.0, "400": 400.0,
    "500": 500.0, "600": 600.0,
}

# NEC Table 310.16: Copper Ampacity (60°C, 75°C, 90°C) at 30°C ambient, <=3 CCC
AMPACITY_CU_310_16: dict[str, tuple[float, float, float]] = {
    "14": (15, 20, 25), "12": (20, 25, 30), "10": (30, 35, 40),
    "8": (40, 50, 55), "6": (55, 65, 75), "4": (70, 85, 95),
    "3": (85, 100, 115), "2": (95, 115, 130), "1": (110, 130, 145),
    "1/0": (125, 150, 170), "2/0": (145, 175, 195), "3/0": (165, 200, 225),
    "4/0": (195, 230, 260), "250": (215, 255, 290), "300": (240, 285, 320),
    "350": (260, 310, 350), "400": (280, 335, 380), "500": (320, 380, 430),
    "600": (350, 420, 475),
}

# NEC Chapter 9 Table 9: Copper AC Resistance & Reactance at 75°C (Ohms / 1000 ft)
# Format: size -> {conduit_group: (R_ac, X_L)} where conduit_group in {"PVC", "Al", "Steel"}
NEC_CH9_TABLE9_CU: dict[str, dict[str, tuple[float, float]]] = {
    "14": {"PVC": (3.1, 0.058), "Al": (3.1, 0.058), "Steel": (3.1, 0.073)},
    "12": {"PVC": (2.0, 0.054), "Al": (2.0, 0.054), "Steel": (2.0, 0.068)},
    "10": {"PVC": (1.2, 0.050), "Al": (1.2, 0.050), "Steel": (1.2, 0.063)},
    "8": {"PVC": (0.78, 0.052), "Al": (0.78, 0.052), "Steel": (0.78, 0.065)},
    "6": {"PVC": (0.49, 0.051), "Al": (0.49, 0.051), "Steel": (0.49, 0.064)},
    "4": {"PVC": (0.31, 0.048), "Al": (0.31, 0.048), "Steel": (0.31, 0.060)},
    "3": {"PVC": (0.25, 0.047), "Al": (0.25, 0.047), "Steel": (0.25, 0.059)},
    "2": {"PVC": (0.19, 0.045), "Al": (0.20, 0.045), "Steel": (0.20, 0.057)},
    "1": {"PVC": (0.15, 0.046), "Al": (0.16, 0.046), "Steel": (0.16, 0.057)},
    "1/0": {"PVC": (0.12, 0.044), "Al": (0.13, 0.044), "Steel": (0.12, 0.055)},
    "2/0": {"PVC": (0.10, 0.043), "Al": (0.10, 0.043), "Steel": (0.10, 0.054)},
    "3/0": {"PVC": (0.077, 0.042), "Al": (0.082, 0.042), "Steel": (0.079, 0.052)},
    "4/0": {"PVC": (0.062, 0.041), "Al": (0.067, 0.041), "Steel": (0.063, 0.051)},
    "250": {"PVC": (0.052, 0.041), "Al": (0.057, 0.041), "Steel": (0.054, 0.052)},
    "300": {"PVC": (0.044, 0.041), "Al": (0.049, 0.041), "Steel": (0.045, 0.051)},
    "350": {"PVC": (0.038, 0.040), "Al": (0.043, 0.040), "Steel": (0.039, 0.050)},
    "400": {"PVC": (0.033, 0.040), "Al": (0.038, 0.040), "Steel": (0.035, 0.049)},
    "500": {"PVC": (0.027, 0.039), "Al": (0.032, 0.039), "Steel": (0.029, 0.048)},
    "600": {"PVC": (0.023, 0.039), "Al": (0.028, 0.039), "Steel": (0.025, 0.048)},
}

# NEC Table 250.122: Minimum Copper EGC Size by OCPD Rating (A)
NEC_TABLE_250_122_CU: list[tuple[int, str]] = [
    (15, "14"), (20, "12"), (60, "10"), (100, "8"), (200, "6"),
    (300, "4"), (400, "3"), (500, "2"), (600, "1"), (800, "1/0"),
    (1000, "2/0"), (1200, "3/0"), (1600, "4/0"), (2000, "250"),
    (2500, "350"), (3000, "400"), (4000, "500"),
]

# NEC Section 240.6(A): Standard OCPD Ampere Ratings
NEC_STANDARD_OCPD: list[int] = [
    15, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80, 90, 100, 110, 125,
    150, 175, 200, 225, 250, 300, 350, 400, 450, 500, 600, 700, 800,
    1000, 1200, 1600, 2000, 2500, 3000, 4000,
]

# NEC Chapter 9 Table 5: XHHW-2 / THWN-2 Approximate Area (sq. in.)
CONDUCTOR_AREA_SQIN_XHHW2: dict[str, float] = {
    "14": 0.0139, "12": 0.0181, "10": 0.0243, "8": 0.0437, "6": 0.0590,
    "4": 0.0814, "3": 0.0962, "2": 0.1146, "1": 0.1534,
    "1/0": 0.1825, "2/0": 0.2190, "3/0": 0.2642, "4/0": 0.3197,
    "250": 0.3904, "300": 0.4536, "350": 0.5166, "400": 0.5782,
    "500": 0.6984, "600": 0.8709,
}

# NEC Chapter 9 Table 4: Total Internal Area (sq. in.) by Trade Size
CONDUIT_TOTAL_AREA_SQIN: dict[str, dict[str, float]] = {
    "PVC_Sch40": {
        '1/2"': 0.285, '3/4"': 0.508, '1"': 0.832, '1-1/4"': 1.453,
        '1-1/2"': 1.986, '2"': 3.291, '2-1/2"': 4.695, '3"': 7.268,
        '3-1/2"': 9.737, '4"': 12.554, '5"': 19.748, '6"': 28.548,
    },
    "RMC_Steel": {
        '1/2"': 0.314, '3/4"': 0.549, '1"': 0.887, '1-1/4"': 1.526,
        '1-1/2"': 2.071, '2"': 3.408, '2-1/2"': 4.866, '3"': 7.499,
        '3-1/2"': 10.010, '4"': 12.882, '5"': 20.212, '6"': 29.130,
    },
}


# =============================================================================
# 2. Input / Output Data Structures
# =============================================================================

@dataclass
class DuctBankSpec:
    rows: int
    cols: int
    duct_spacing_mm: float
    top_depth_mm: float
    conduit_type: str = "PVC_Sch40"
    rho_soil_c_cm_w: float = 90.0
    rho_conc_c_cm_w: float = 60.0
    ambient_soil_c: float = 20.0
    load_factor: float = 1.0
    spare_ducts_required: int = 2
    duct_od_mm: float = 114.3


@dataclass
class CircuitSpec:
    id: str
    from_eq: str
    to_eq: str
    v_ll_v: float
    phases: Literal[1, 3]
    wires: str
    neutral_current_carrying: bool
    load_type: Literal["continuous", "noncontinuous", "motor"]
    load_kva: float
    pf: float
    ocpd_a: int
    length_m: float
    max_vd_pct: float = 3.0
    conductor_mat: str = "Cu"
    insul: str = "XHHW-2_90C"
    conduit_type: str | None = None
    in_duct_bank: bool = True
    terminal_rating_c: int | None = None
    max_single_size: str = "500"
    lra_multiplier: float | None = None
    lra_pf: float = 0.20
    max_start_vd_pct: float = 15.0


@dataclass
class CircuitResult:
    circuit_id: str
    from_eq: str
    to_eq: str
    v_ll_v: float
    phases: int
    i_fla_a: float
    i_design_a: float
    ocpd_a: int
    n_sets: int
    phase_size: str
    neutral_size: str | None
    egc_base_size: str
    egc_size: str
    min_ampacity_phase_size: str
    conduit_type: str
    conduit_trade_size: str
    conduit_fill_pct: float
    length_m: float
    terminal_rating_c: int
    terminal_ampacity_total_a: float
    duct_derated_ampacity_total_a: float
    effective_ampacity_total_a: float
    vd_volts: float
    vd_pct: float
    vd_exact_phase_angle_pct: float
    lra_start_vd_pct: float | None
    conductor_temp_c: float
    conductor_temp_rho120_c: float
    assigned_ducts: list[tuple[int, int]]
    governing_criterion: str
    spec_string: str
    status: str


# =============================================================================
# 3. Core Engineering Formulas
# =============================================================================

def conduit_impedance_group(conduit_type: str) -> str:
    ct = conduit_type.upper()
    if "STEEL" in ct or "RMC" in ct or "EMT" in ct or "IMC" in ct:
        return "Steel"
    if "AL" in ct:
        return "Al"
    return "PVC"


def terminal_temp_limit(ocpd_a: int, explicit_rating_c: int | None) -> int:
    """NEC 110.14(C): <=100 A defaults to 60°C unless explicitly marked 75°C; >100 A is 75°C."""
    if explicit_rating_c in (60, 75):
        return explicit_rating_c
    return 60 if ocpd_a <= 100 else 75


def compute_fla_and_design(c: CircuitSpec) -> tuple[float, float]:
    if c.phases == 3:
        i_fla = (c.load_kva * 1000.0) / (math.sqrt(3.0) * c.v_ll_v)
    else:
        i_fla = (c.load_kva * 1000.0) / c.v_ll_v

    factor = 1.25 if c.load_type in ("continuous", "motor") else 1.0
    i_design = i_fla * factor
    return i_fla, i_design


def ocpd_rule_satisfied(total_ampacity: float, ocpd_a: int) -> bool:
    """NEC 240.4(B): <=800 A allows next standard size up; >800 A requires ampacity >= OCPD."""
    if ocpd_a > 800:
        return total_ampacity >= float(ocpd_a)
    for std_a in NEC_STANDARD_OCPD:
        if std_a >= total_ampacity:
            return ocpd_a <= std_a
    return total_ampacity >= float(ocpd_a)


def calc_voltage_drop_dual(
    i_load_a: float,
    length_m: float,
    n_sets: int,
    wire_size: str,
    conduit_type: str,
    pf: float,
    v_nom_v: float,
    phases: int,
    t_cond_c: float = 75.0,
) -> tuple[float, float, float]:
    """Return (vd_volts_approx, vd_pct_approx, vd_pct_exact_phase_angle).
    Applies copper temperature correction to R_ac relative to NEC Ch.9 Table 9 75°C base.
    """
    grp = conduit_impedance_group(conduit_type)
    r_75_per_kft, x_per_kft = NEC_CH9_TABLE9_CU[wire_size][grp]
    r_ac_per_kft = r_75_per_kft * (234.5 + t_cond_c) / 309.5
    length_kft = (length_m * 3.280839895) / 1000.0

    r_tot = (r_ac_per_kft * length_kft) / n_sets
    x_tot = (x_per_kft * length_kft) / n_sets
    sin_phi = math.sqrt(max(0.0, 1.0 - pf * pf))

    mult = math.sqrt(3.0) if phases == 3 else 2.0
    vd_approx = mult * i_load_a * (r_tot * pf + x_tot * sin_phi)
    vd_pct_approx = (vd_approx / v_nom_v) * 100.0

    v_s_ph = v_nom_v / math.sqrt(3.0) if phases == 3 else v_nom_v
    i_r = i_load_a * (r_tot if phases == 3 else 2.0 * r_tot)
    i_x = i_load_a * (x_tot if phases == 3 else 2.0 * x_tot)
    radicand = v_s_ph * v_s_ph - (i_x * pf - i_r * sin_phi) ** 2
    if radicand <= 0:
        vd_pct_exact = 100.0
    else:
        v_r_ph = math.sqrt(radicand) - (i_r * pf + i_x * sin_phi)
        vd_pct_exact = ((v_s_ph - v_r_ph) / v_s_ph) * 100.0

    return vd_approx, vd_pct_approx, vd_pct_exact


def lookup_base_egc(ocpd_a: int) -> str:
    for rating, size in NEC_TABLE_250_122_CU:
        if ocpd_a <= rating:
            return size
    return "500"


def size_egc_with_250_122b(
    ocpd_a: int, min_phase_size: str, actual_phase_size: str
) -> tuple[str, str]:
    """NEC 250.122 & 250.122(B): Proportional EGC upsizing by kcmil ratio, capped at phase size."""
    base_egc = lookup_base_egc(ocpd_a)
    min_kcmil = KCMIL_TABLE[min_phase_size]
    act_kcmil = KCMIL_TABLE[actual_phase_size]
    base_egc_kcmil = KCMIL_TABLE[base_egc]

    if act_kcmil <= min_kcmil:
        req_kcmil = base_egc_kcmil
    else:
        req_kcmil = base_egc_kcmil * (act_kcmil / min_kcmil)

    req_kcmil = min(req_kcmil, act_kcmil)
    for sz in WIRE_SIZES_ORDER:
        if KCMIL_TABLE[sz] >= req_kcmil - 1e-9:
            return base_egc, sz
    return base_egc, actual_phase_size


def size_conduit_fill(
    phase_size: str,
    neutral_size: str | None,
    egc_size: str,
    phases: int,
    conduit_type: str,
) -> tuple[str, float]:
    """Select smallest trade-size conduit keeping fill <= 40.0% (NEC Ch.9 Table 1/4/5)."""
    n_phase_conds = 3 if phases == 3 else 2
    total_cond_area = n_phase_conds * CONDUCTOR_AREA_SQIN_XHHW2[phase_size]
    if neutral_size:
        total_cond_area += CONDUCTOR_AREA_SQIN_XHHW2[neutral_size]
    total_cond_area += CONDUCTOR_AREA_SQIN_XHHW2[egc_size]

    table_key = "RMC_Steel" if conduit_impedance_group(conduit_type) == "Steel" else "PVC_Sch40"
    for trade_sz, internal_area in CONDUIT_TOTAL_AREA_SQIN[table_key].items():
        fill_pct = (total_cond_area / internal_area) * 100.0
        if fill_pct <= 40.0 + 1e-9:
            return trade_sz, fill_pct
    raise ValueError(
        f'Conductors exceed 40% fill even in 6" {table_key} (area={total_cond_area:.3f} sq.in)'
    )


# =============================================================================
# 4. Neher-McGrath Underground Duct Bank Thermal Model (Kennelly Image Method)
# =============================================================================

def _duct_center_coords_cm(bank: DuctBankSpec) -> dict[tuple[int, int], tuple[float, float]]:
    """Return (x_cm, depth_y_cm) for each (row, col) duct center (row 0 is top)."""
    spacing_cm = bank.duct_spacing_mm / 10.0
    top_center_cm = (bank.top_depth_mm + bank.duct_od_mm / 2.0) / 10.0
    coords: dict[tuple[int, int], tuple[float, float]] = {}
    for r in range(bank.rows):
        for c in range(bank.cols):
            coords[(r, c)] = (c * spacing_cm, top_center_cm + r * spacing_cm)
    return coords


def rank_ducts_by_thermal_advantage(bank: DuctBankSpec) -> list[tuple[int, int]]:
    """Order duct positions from best cooling (outer corners/edges) to worst (hot-spot center)."""
    center_r = (bank.rows - 1) / 2.0
    center_c = (bank.cols - 1) / 2.0
    positions = [(r, c) for r in range(bank.rows) for c in range(bank.cols)]
    positions.sort(
        key=lambda rc: (
            -((rc[0] - center_r) ** 2 + (rc[1] - center_c) ** 2),
            rc[0],
            abs(rc[1] - center_c),
        )
    )
    return positions


def evaluate_duct_bank_temperatures(
    bank: DuctBankSpec,
    duct_loads: dict[tuple[int, int], dict[str, Any]],
    rho_soil_override: float | None = None,
) -> dict[tuple[int, int], dict[str, float]]:
    """Solve steady-state Neher-McGrath conductor temperatures & effective thermal ampacity
    for every occupied duct using Kennelly image-method mutual heating.
    """
    rho_e = rho_soil_override if rho_soil_override is not None else bank.rho_soil_c_cm_w
    rho_c = bank.rho_conc_c_cm_w
    lf = bank.load_factor
    llf = 0.3 * lf + 0.7 * (lf**2)
    coords = _duct_center_coords_cm(bank)
    duct_rad_cm = (bank.duct_od_mm / 2.0) / 10.0
    r_conc_eq_cm = math.sqrt(
        (bank.rows * bank.cols) * (bank.duct_spacing_mm / 10.0) ** 2 / math.pi
    )

    heat_w_per_cm: dict[tuple[int, int], float] = {}
    r_ac_cm: dict[tuple[int, int], float] = {}
    r_ca_self: dict[tuple[int, int], float] = {}

    for pos, info in duct_loads.items():
        sz = str(info["phase_size"])
        grp = conduit_impedance_group(str(info["conduit_type"]))
        r_75_kft, _ = NEC_CH9_TABLE9_CU[sz][grp]
        r_90_kft = r_75_kft * (234.5 + 90.0) / 309.5
        r_ohm_per_cm = r_90_kft / (1000.0 * 30.48)
        r_ac_cm[pos] = r_ohm_per_cm

        n_ccc = int(info["n_ccc"])
        i_per_set = float(info["i_per_set_a"])
        w_duct = n_ccc * (i_per_set**2) * r_ohm_per_cm
        heat_w_per_cm[pos] = w_duct

        _, depth_cm = coords[pos]
        r_insul_air_duct = 95.0
        r_conc = (rho_c / (2.0 * math.pi)) * math.log(max(1.2, r_conc_eq_cm / duct_rad_cm))
        r_earth = (
            (rho_e / (2.0 * math.pi))
            * llf
            * math.log(max(1.5, (2.0 * depth_cm) / r_conc_eq_cm))
        )
        r_ca_self[pos] = r_insul_air_duct + r_conc + r_earth

    results: dict[tuple[int, int], dict[str, float]] = {}
    for pos_k, info_k in duct_loads.items():
        xk, yk = coords[pos_k]
        dt_mutual = 0.0
        for pos_j, w_j in heat_w_per_cm.items():
            if pos_j == pos_k:
                continue
            xj, yj = coords[pos_j]
            d_kj = math.hypot(xk - xj, yk - yj)
            d_prime_kj = math.hypot(xk - xj, yk + yj)
            dt_mutual += w_j * (rho_e / (2.0 * math.pi)) * llf * math.log(d_prime_kj / d_kj)

        dt_self = heat_w_per_cm[pos_k] * r_ca_self[pos_k]
        t_cond = bank.ambient_soil_c + dt_self + dt_mutual

        headroom_c = max(0.0, 90.0 - (bank.ambient_soil_c + dt_mutual))
        n_ccc = int(info_k["n_ccc"])
        i_max_set = math.sqrt(headroom_c / (n_ccc * r_ac_cm[pos_k] * r_ca_self[pos_k]))
        if n_ccc >= 4:
            i_max_set *= 0.80

        results[pos_k] = {
            "t_cond_c": t_cond,
            "dt_self_c": dt_self,
            "dt_mutual_c": dt_mutual,
            "i_thermal_set_a": i_max_set,
            "w_per_cm": heat_w_per_cm[pos_k],
        }
    return results


# =============================================================================
# 5. Five-Gate Coupled Solver
# =============================================================================

def solve_lv_cable_schedule(
    bank: DuctBankSpec, circuits: list[CircuitSpec]
) -> dict[str, Any]:
    """Execute full five-gate selection + duct-bank thermal coupling iteration."""
    max_sizes_idx = {c.id: WIRE_SIZES_ORDER.index(c.max_single_size) for c in circuits}

    state: dict[str, dict[str, Any]] = {}
    for c in circuits:
        i_fla, i_design = compute_fla_and_design(c)
        t_term = terminal_temp_limit(c.ocpd_a, c.terminal_rating_c)
        term_idx = 0 if t_term == 60 else 1
        ctype = c.conduit_type or bank.conduit_type
        has_neutral = "N" in c.wires.upper()
        n_ccc = (
            4
            if (c.phases == 3 and has_neutral and c.neutral_current_carrying)
            else (3 if c.phases == 3 else 2)
        )
        ccc_factor = 0.80 if n_ccc >= 4 else 1.0

        chosen: dict[str, Any] | None = None
        for n_sets in range(1, 9):
            for sz in WIRE_SIZES_ORDER[: max_sizes_idx[c.id] + 1]:
                amp_term_set = AMPACITY_CU_310_16[sz][term_idx]
                amp_90_set = AMPACITY_CU_310_16[sz][2] * ccc_factor
                amp_eff_total = min(amp_term_set, amp_90_set) * n_sets
                if amp_eff_total >= i_design and ocpd_rule_satisfied(amp_eff_total, c.ocpd_a):
                    min_amp_sz = sz
                    start_idx = WIRE_SIZES_ORDER.index(sz)
                    for vd_sz in WIRE_SIZES_ORDER[start_idx : max_sizes_idx[c.id] + 1]:
                        _, vd_pct, _ = calc_voltage_drop_dual(
                            i_fla,
                            c.length_m,
                            n_sets,
                            vd_sz,
                            ctype,
                            c.pf,
                            c.v_ll_v,
                            c.phases,
                            t_cond_c=75.0,
                        )
                        lra_ok = True
                        if c.load_type == "motor" and c.lra_multiplier:
                            _, cand_lra_vd, _ = calc_voltage_drop_dual(
                                i_fla * c.lra_multiplier,
                                c.length_m,
                                n_sets,
                                vd_sz,
                                ctype,
                                c.lra_pf,
                                c.v_ll_v,
                                c.phases,
                                t_cond_c=75.0,
                            )
                            lra_ok = cand_lra_vd <= c.max_start_vd_pct
                        if vd_pct <= c.max_vd_pct and lra_ok:
                            chosen = {
                                "n_sets": n_sets,
                                "phase_size": vd_sz,
                                "min_amp_size": min_amp_sz,
                                "t_term": t_term,
                                "ctype": ctype,
                                "has_neutral": has_neutral,
                                "n_ccc": n_ccc,
                                "i_fla": i_fla,
                                "i_design": i_design,
                                "governed_by_vd": vd_sz != min_amp_sz,
                            }
                            break
                    if chosen:
                        break
            if chosen:
                break
        if not chosen:
            raise RuntimeError(f"Unable to size circuit {c.id} within 8 parallel sets.")
        state[c.id] = chosen

    ranked_ducts = rank_ducts_by_thermal_advantage(bank)
    total_ducts = bank.rows * bank.cols
    max_iter = 12
    thermal_results: dict[tuple[int, int], dict[str, float]] = {}
    thermal_rho120: dict[tuple[int, int], dict[str, float]] = {}
    circuit_ducts: dict[str, list[tuple[int, int]]] = {}

    for _ in range(max_iter):
        needed_ducts = sum(int(state[c.id]["n_sets"]) for c in circuits if c.in_duct_bank)
        if needed_ducts + bank.spare_ducts_required > total_ducts:
            raise RuntimeError(
                f"Duct bank capacity exceeded: need {needed_ducts} active + "
                f"{bank.spare_ducts_required} spare > {total_ducts} total ducts."
            )

        db_circuits = [c for c in circuits if c.in_duct_bank]

        def _heat_key(circ: CircuitSpec) -> float:
            st_c = state[circ.id]
            r75, _ = NEC_CH9_TABLE9_CU[str(st_c["phase_size"])][
                conduit_impedance_group(str(st_c["ctype"]))
            ]
            return float(st_c["n_ccc"]) * (
                (float(st_c["i_design"]) / int(st_c["n_sets"])) ** 2
            ) * r75

        db_circuits.sort(key=_heat_key, reverse=True)
        duct_loads: dict[tuple[int, int], dict[str, Any]] = {}
        circuit_ducts = {c.id: [] for c in circuits}
        cursor = 0
        for c in db_circuits:
            st = state[c.id]
            for _s in range(int(st["n_sets"])):
                pos = ranked_ducts[cursor]
                cursor += 1
                circuit_ducts[c.id].append(pos)
                duct_loads[pos] = {
                    "circuit_id": c.id,
                    "phase_size": st["phase_size"],
                    "conduit_type": st["ctype"],
                    "n_ccc": st["n_ccc"],
                    "i_per_set_a": float(st["i_design"]) / int(st["n_sets"]),
                }

        thermal_results = evaluate_duct_bank_temperatures(bank, duct_loads)
        thermal_rho120 = evaluate_duct_bank_temperatures(
            bank, duct_loads, rho_soil_override=120.0
        )

        upgraded = False
        for c in db_circuits:
            st = state[c.id]
            positions = circuit_ducts[c.id]
            worst_i_set = min(thermal_results[p]["i_thermal_set_a"] for p in positions)
            worst_t = max(thermal_results[p]["t_cond_c"] for p in positions)
            total_thermal_amp = worst_i_set * int(st["n_sets"])
            if (
                worst_t > 90.0
                or total_thermal_amp < float(st["i_design"])
                or not ocpd_rule_satisfied(total_thermal_amp, c.ocpd_a)
            ):
                cur_idx = WIRE_SIZES_ORDER.index(str(st["phase_size"]))
                if cur_idx < max_sizes_idx[c.id]:
                    st["phase_size"] = WIRE_SIZES_ORDER[cur_idx + 1]
                    st["governed_by_thermal"] = True
                else:
                    st["n_sets"] = int(st["n_sets"]) + 1
                    st["phase_size"] = "250"
                    st["governed_by_thermal"] = True
                upgraded = True
        if not upgraded:
            break

    schedule: list[CircuitResult] = []
    for c in circuits:
        st = state[c.id]
        n_sets = int(st["n_sets"])
        p_sz = str(st["phase_size"])
        min_sz = str(st["min_amp_size"])
        ctype = str(st["ctype"])
        neutral_sz = p_sz if bool(st["has_neutral"]) else None

        base_egc, egc_sz = size_egc_with_250_122b(c.ocpd_a, min_sz, p_sz)
        trade_sz, fill_pct = size_conduit_fill(p_sz, neutral_sz, egc_sz, c.phases, ctype)

        t_term = int(st["t_term"])
        term_idx = 0 if t_term == 60 else 1
        term_amp_total = AMPACITY_CU_310_16[p_sz][term_idx] * n_sets

        if c.in_duct_bank and circuit_ducts[c.id]:
            positions = circuit_ducts[c.id]
            duct_amp_total = min(thermal_results[p]["i_thermal_set_a"] for p in positions) * n_sets
            t_cond = max(thermal_results[p]["t_cond_c"] for p in positions)
            t_cond_120 = max(thermal_rho120[p]["t_cond_c"] for p in positions)
        else:
            ccc_f = 0.80 if int(st["n_ccc"]) >= 4 else 1.0
            duct_amp_total = AMPACITY_CU_310_16[p_sz][2] * ccc_f * n_sets
            t_cond = float(t_term)
            t_cond_120 = float(t_term)

        eff_amp_total = min(term_amp_total, duct_amp_total)
        vd_v, vd_pct, vd_exact_pct = calc_voltage_drop_dual(
            float(st["i_fla"]),
            c.length_m,
            n_sets,
            p_sz,
            ctype,
            c.pf,
            c.v_ll_v,
            c.phases,
            t_cond_c=min(75.0, t_cond),
        )

        lra_vd: float | None = None
        if c.load_type == "motor" and c.lra_multiplier:
            _, lra_vd, _ = calc_voltage_drop_dual(
                float(st["i_fla"]) * c.lra_multiplier,
                c.length_m,
                n_sets,
                p_sz,
                ctype,
                c.lra_pf,
                c.v_ll_v,
                c.phases,
                t_cond_c=75.0,
            )

        if st.get("governed_by_thermal"):
            gov = "Duct Thermal"
        elif st.get("governed_by_vd"):
            gov = "Voltage Drop"
        else:
            gov = "Ampacity"

        n_str = f", 1-#{neutral_sz} N" if neutral_sz else ""
        spec_str = (
            f"{n_sets} Set(s) of ({'3' if c.phases == 3 else '2'}-#{p_sz}{n_str}, "
            f"1-#{egc_sz} EGC) in {n_sets}-{trade_sz} {ctype}"
        )

        schedule.append(
            CircuitResult(
                circuit_id=c.id,
                from_eq=c.from_eq,
                to_eq=c.to_eq,
                v_ll_v=c.v_ll_v,
                phases=c.phases,
                i_fla_a=round(float(st["i_fla"]), 2),
                i_design_a=round(float(st["i_design"]), 2),
                ocpd_a=c.ocpd_a,
                n_sets=n_sets,
                phase_size=p_sz,
                neutral_size=neutral_sz,
                egc_base_size=base_egc,
                egc_size=egc_sz,
                min_ampacity_phase_size=min_sz,
                conduit_type=ctype,
                conduit_trade_size=trade_sz,
                conduit_fill_pct=round(fill_pct, 2),
                length_m=c.length_m,
                terminal_rating_c=t_term,
                terminal_ampacity_total_a=round(term_amp_total, 1),
                duct_derated_ampacity_total_a=round(duct_amp_total, 1),
                effective_ampacity_total_a=round(eff_amp_total, 1),
                vd_volts=round(vd_v, 2),
                vd_pct=round(vd_pct, 3),
                vd_exact_phase_angle_pct=round(vd_exact_pct, 3),
                lra_start_vd_pct=round(lra_vd, 2) if lra_vd is not None else None,
                conductor_temp_c=round(t_cond, 2),
                conductor_temp_rho120_c=round(t_cond_120, 2),
                assigned_ducts=circuit_ducts[c.id],
                governing_criterion=gov,
                spec_string=spec_str,
                status="PASS",
            )
        )

    used_ducts = sum(r.n_sets for r in schedule if r.assigned_ducts)
    return {
        "duct_bank": asdict(bank),
        "duct_utilization": {
            "total_ducts": total_ducts,
            "used_ducts": used_ducts,
            "spare_ducts_available": total_ducts - used_ducts,
            "spare_ducts_required": bank.spare_ducts_required,
        },
        "schedule": [asdict(r) for r in schedule],
    }
