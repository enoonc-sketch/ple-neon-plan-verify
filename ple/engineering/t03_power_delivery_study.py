"""T03 13.8 kV MV Conveyance Study Solver: Polar NR, Independent Z-Bus Cross-Check, C37.010 SC, Mitigation."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

OHM_PER_KFT_TO_OHM_PER_KM = 3.28084
SQRT3 = math.sqrt(3.0)


@dataclass
class PowerFlowResult:
    case_id: str
    converged: bool
    iterations: int
    max_mismatch_pu: float
    bus_names: list[str]
    v_mag_pu: dict[str, float]
    v_ang_deg: dict[str, float]
    branch_results: list[dict[str, Any]]
    transformer_results: list[dict[str, Any]]
    p_gen_mw: float
    q_gen_mvar: float
    p_load_mw: float
    q_load_mvar: float
    p_loss_mw: float
    q_loss_mvar: float
    p_balance_residual_pu: float
    q_balance_residual_pu: float
    solver_name: str = "polar_nr"


@dataclass
class ShortCircuitBusResult:
    bus: str
    zkk_mag_pu: float
    ik_3ph_ka: float
    xr_c37_010: float
    asymmetric_check_required: bool
    asym_multiplying_factor: float
    ik_asym_ka: float
    breaker_rating_ka: float | None
    duty_pct: float | None
    status: str


def _rx_from_z_xr(z_pu: float, xr: float) -> tuple[float, float]:
    r_pu = z_pu / math.sqrt(1.0 + xr * xr)
    x_pu = r_pu * xr
    return r_pu, x_pu


def _cable_r_x_ohm_km(branch: dict[str, Any]) -> tuple[float, float]:
    if "r1_ohm_km" in branch and "x1_ohm_km" in branch:
        return float(branch["r1_ohm_km"]), float(branch["x1_ohm_km"])
    if "r1_ohm_kft" in branch and "x1_ohm_kft" in branch:
        return (
            float(branch["r1_ohm_kft"]) * OHM_PER_KFT_TO_OHM_PER_KM,
            float(branch["x1_ohm_kft"]) * OHM_PER_KFT_TO_OHM_PER_KM,
        )
    raise ValueError(f"Branch '{branch.get('id')}' missing r1/x1 impedance fields.")


def _branch_length_km(branch: dict[str, Any]) -> float:
    if "length_km" in branch:
        return float(branch["length_km"])
    if "length_ft" in branch:
        return float(branch["length_ft"]) / 3280.84
    return 0.0


def _transformer_z_pu_sys(xfmr: dict[str, Any], s_base_mva: float, v_base_kv: float) -> tuple[float, float]:
    """Convert transformer nameplate %Z strictly on ONAN/OA self-cooled base."""
    s_onan = float(xfmr["s_onan_mva"])
    if s_onan <= 0:
        raise ValueError(f"Transformer '{xfmr['id']}' has invalid s_onan_mva={s_onan}")
    z_pct = float(xfmr["z_pct_on_onan"])
    v_rated = float(xfmr.get("v_rated_kv", v_base_kv))
    z_pu_sys = (z_pct / 100.0) * (s_base_mva / s_onan) * ((v_rated / v_base_kv) ** 2)
    xr = float(xfmr["xr"])
    return _rx_from_z_xr(z_pu_sys, xr)


def _utility_z_pu(util: dict[str, Any], s_base_mva: float) -> tuple[float, float]:
    mva_sc = float(util["mva_sc_3ph"])
    if mva_sc <= 0:
        raise ValueError("utility_source.mva_sc_3ph must be positive")
    z_pu = s_base_mva / mva_sc
    return _rx_from_z_xr(z_pu, float(util["xr_3ph"]))


def _collect_buses(net: dict[str, Any]) -> list[str]:
    buses: list[str] = ["GRID_INF"]

    def _add(name: str) -> None:
        if name not in buses:
            buses.append(name)

    _add(net.get("utility_source", {}).get("bus", "UTIL"))
    for xf in net.get("transformers", []):
        _add(xf["from_bus"])
        _add(xf["to_bus"])
    for br in net.get("branches", []):
        _add(br["from_bus"])
        _add(br["to_bus"])
    for ld in net.get("loads", []):
        _add(ld["bus"])
    return buses


def build_ybus(
    net: dict[str, Any],
    include_shunt_caps: bool = True,
) -> tuple[NDArray[np.complex128], list[str], dict[str, int]]:
    """Build complex nodal admittance matrix Y_bus with utility impedance, off-nominal taps, and parallel cables."""
    s_base = float(net["base"]["s_base_mva"])
    v_base = float(net["base"]["v_base_kv"])
    z_base = (v_base ** 2) / s_base

    bus_names = _collect_buses(net)
    idx = {name: i for i, name in enumerate(bus_names)}
    n = len(bus_names)
    ybus: NDArray[np.complex128] = np.zeros((n, n), dtype=np.complex128)

    # 1. Utility equivalent impedance: GRID_INF -> UTIL
    util_bus = net.get("utility_source", {}).get("bus", "UTIL")
    r_u, x_u = _utility_z_pu(net["utility_source"], s_base)
    y_u = 1.0 / complex(r_u, x_u)
    i_inf, i_util = idx["GRID_INF"], idx[util_bus]
    ybus[i_inf, i_inf] += y_u
    ybus[i_util, i_util] += y_u
    ybus[i_inf, i_util] -= y_u
    ybus[i_util, i_inf] -= y_u

    # 2. Transformers (with off-nominal tap_pu on from_bus side)
    for xf in net.get("transformers", []):
        if xf.get("status", "closed") != "closed":
            continue
        r_pu, x_pu = _transformer_z_pu_sys(xf, s_base, v_base)
        y = 1.0 / complex(r_pu, x_pu)
        a = float(xf.get("tap_pu", 1.0))
        i, j = idx[xf["from_bus"]], idx[xf["to_bus"]]
        ybus[i, i] += y / (a * a)
        ybus[j, j] += y
        ybus[i, j] -= y / a
        ybus[j, i] -= y / a

    # 3. Branches & tie breakers
    for br in net.get("branches", []):
        if br.get("status", "closed") != "closed":
            continue
        i, j = idx[br["from_bus"]], idx[br["to_bus"]]
        length_km = _branch_length_km(br)
        if length_km <= 0.0:
            # Closed tie breaker / zero-length bus tie modeled with low well-conditioned impedance
            z_pu = complex(1e-5, 1e-4)
        else:
            sets = max(1, int(br.get("sets", 1)))
            r1, x1 = _cable_r_x_ohm_km(br)
            z_pu = complex((r1 * length_km) / (sets * z_base), (x1 * length_km) / (sets * z_base))
        y = 1.0 / z_pu
        ybus[i, i] += y
        ybus[j, j] += y
        ybus[i, j] -= y
        ybus[j, i] -= y

    # 4. Shunt capacitors (constant impedance Y_shunt = +j * Q_cap_pu)
    if include_shunt_caps:
        for cap in net.get("capacitors", []):
            if cap.get("status", "closed") != "closed":
                continue
            q_mvar = float(cap["q_kvar"]) / 1000.0
            i = idx[cap["bus"]]
            ybus[i, i] += complex(0.0, q_mvar / s_base)

    return ybus, bus_names, idx


def _build_load_vectors(
    net: dict[str, Any],
    bus_idx: dict[str, int],
    mode: str = "future",
    light_load_scale: float = 0.30,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Build constant-power P_spec, Q_spec (p.u., negative for loads) preserving exact PF/Q."""
    s_base = float(net["base"]["s_base_mva"])
    n = len(bus_idx)
    p_spec: NDArray[np.float64] = np.zeros(n, dtype=np.float64)
    q_spec: NDArray[np.float64] = np.zeros(n, dtype=np.float64)

    for ld in net.get("loads", []):
        i = bus_idx[ld["bus"]]
        div = float(ld.get("diversity", 1.0))
        p_exist = float(ld.get("p_exist_kw", 0.0))
        pf_exist = float(ld.get("pf_exist", 0.90))
        q_exist = p_exist * math.tan(math.acos(max(-1.0, min(1.0, pf_exist)))) if p_exist > 0 else 0.0

        p_new = float(ld.get("p_new_kw", 0.0))
        pf_new = float(ld.get("pf_new", pf_exist))
        q_new = p_new * math.tan(math.acos(max(-1.0, min(1.0, pf_new)))) if p_new > 0 else 0.0

        if mode == "existing":
            p_kw, q_kvar = p_exist * div, q_exist * div
        elif mode == "light":
            p_kw = (p_exist + p_new) * div * light_load_scale
            q_kvar = (q_exist + q_new) * div * light_load_scale
        else:
            p_kw = (p_exist + p_new) * div
            q_kvar = (q_exist + q_new) * div

        p_spec[i] -= (p_kw / 1000.0) / s_base
        q_spec[i] -= (q_kvar / 1000.0) / s_base

    return p_spec, q_spec


def _postprocess_flows(
    net: dict[str, Any],
    ybus: NDArray[np.complex128],
    bus_names: list[str],
    bus_idx: dict[str, int],
    v_complex: NDArray[np.complex128],
    p_spec: NDArray[np.float64],
    q_spec: NDArray[np.float64],
    case_id: str,
    converged: bool,
    iterations: int,
    max_mismatch_pu: float,
    is_contingency: bool,
    solver_name: str,
) -> PowerFlowResult:
    s_base = float(net["base"]["s_base_mva"])
    v_base = float(net["base"]["v_base_kv"])
    z_base = (v_base ** 2) / s_base
    i_base_a = (s_base * 1e3) / (SQRT3 * v_base)

    # Nodal power injections S_inj = V * conj(Y_bus * V)
    i_bus = ybus @ v_complex
    s_inj = v_complex * np.conj(i_bus)

    # Slack bus is index 0 (GRID_INF)
    p_gen_pu = float(np.real(s_inj[0]))
    q_gen_pu = float(np.imag(s_inj[0]))

    # Total load (positive values)
    p_load_pu = float(-np.sum(p_spec[1:]))
    q_load_pu = float(-np.sum(q_spec[1:]))

    # Account for shunt capacitor reactive injection in reactive power balance
    q_cap_pu = 0.0
    for cap in net.get("capacitors", []):
        if cap.get("status", "closed") != "closed":
            continue
        ci = bus_idx[cap["bus"]]
        q_cap_pu += (float(cap["q_kvar"]) / 1000.0 / s_base) * (abs(v_complex[ci]) ** 2)

    total_p_loss_pu = 0.0
    total_q_loss_pu = 0.0

    # Utility source branch loss
    util_bus = net.get("utility_source", {}).get("bus", "UTIL")
    r_u, x_u = _utility_z_pu(net["utility_source"], s_base)
    y_u = 1.0 / complex(r_u, x_u)
    i_u = (v_complex[0] - v_complex[bus_idx[util_bus]]) * y_u
    s_loss_u = (abs(i_u) ** 2) * complex(r_u, x_u)
    total_p_loss_pu += float(np.real(s_loss_u))
    total_q_loss_pu += float(np.imag(s_loss_u))

    xfmr_results: list[dict[str, Any]] = []
    for xf in net.get("transformers", []):
        if xf.get("status", "closed") != "closed":
            xfmr_results.append(
                {
                    "id": xf["id"],
                    "status": "open",
                    "s_mva": 0.0,
                    "loading_onan_pct": 0.0,
                    "loading_onaf_pct": 0.0,
                }
            )
            continue
        r_pu, x_pu = _transformer_z_pu_sys(xf, s_base, v_base)
        y = 1.0 / complex(r_pu, x_pu)
        a = float(xf.get("tap_pu", 1.0))
        i, j = bus_idx[xf["from_bus"]], bus_idx[xf["to_bus"]]
        vi, vj = v_complex[i], v_complex[j]
        i_from = (vi / a - vj) * (y / a)
        i_to = (vj - vi / a) * y
        s_from = vi * np.conj(i_from)
        s_to = vj * np.conj(i_to)
        s_loss = s_from + s_to
        total_p_loss_pu += float(np.real(s_loss))
        total_q_loss_pu += float(np.imag(s_loss))

        s_mva = max(abs(s_from), abs(s_to)) * s_base
        s_onan = float(xf["s_onan_mva"])
        s_onaf = float(xf.get("s_onaf_mva", s_onan))
        rating_mva = s_onaf if is_contingency else s_onan
        xfmr_results.append(
            {
                "id": xf["id"],
                "status": "closed",
                "tap_pu": a,
                "s_mva": round(s_mva, 4),
                "i_sec_a": round(abs(i_to) * i_base_a, 2),
                "p_loss_kw": round(float(np.real(s_loss)) * s_base * 1000.0, 3),
                "loading_onan_pct": round(100.0 * s_mva / s_onan, 2),
                "loading_onaf_pct": round(100.0 * s_mva / s_onaf, 2),
                "governing_loading_pct": round(100.0 * s_mva / rating_mva, 2),
            }
        )

    branch_results: list[dict[str, Any]] = []
    for br in net.get("branches", []):
        if br.get("status", "closed") != "closed":
            branch_results.append({"id": br["id"], "status": "open", "i_a": 0.0, "loading_pct": 0.0, "p_loss_kw": 0.0})
            continue
        i, j = bus_idx[br["from_bus"]], bus_idx[br["to_bus"]]
        length_km = _branch_length_km(br)
        sets = max(1, int(br.get("sets", 1)))
        if length_km <= 0.0:
            z_pu = complex(1e-5, 1e-4)
        else:
            r1, x1 = _cable_r_x_ohm_km(br)
            z_pu = complex((r1 * length_km) / (sets * z_base), (x1 * length_km) / (sets * z_base))
        y = 1.0 / z_pu
        i_ij = (v_complex[i] - v_complex[j]) * y
        s_loss = (abs(i_ij) ** 2) * z_pu
        total_p_loss_pu += float(np.real(s_loss))
        total_q_loss_pu += float(np.imag(s_loss))

        i_amps = abs(i_ij) * i_base_a
        derate = float(br.get("derating_factor", 1.0))
        amp_per_set = float(br["ampacity_emerg_a"] if is_contingency else br["ampacity_norm_a"])
        amp_eff = amp_per_set * sets * derate
        loading_pct = (100.0 * i_amps / amp_eff) if amp_eff > 0 else 0.0
        branch_results.append(
            {
                "id": br["id"],
                "from_bus": br["from_bus"],
                "to_bus": br["to_bus"],
                "status": "closed",
                "sets": sets,
                "i_a": round(i_amps, 2),
                "ampacity_eff_a": round(amp_eff, 2),
                "loading_pct": round(loading_pct, 2),
                "p_loss_kw": round(float(np.real(s_loss)) * s_base * 1000.0, 3),
            }
        )

    p_balance_res = abs(p_gen_pu - p_load_pu - total_p_loss_pu)
    q_balance_res = abs((q_gen_pu + q_cap_pu) - q_load_pu - total_q_loss_pu)

    return PowerFlowResult(
        case_id=case_id,
        converged=converged,
        iterations=iterations,
        max_mismatch_pu=max_mismatch_pu,
        bus_names=bus_names,
        v_mag_pu={name: round(float(abs(v_complex[k])), 6) for k, name in enumerate(bus_names)},
        v_ang_deg={
            name: round(float(math.degrees(float(np.angle(v_complex[k])))), 4)
            for k, name in enumerate(bus_names)
        },
        branch_results=branch_results,
        transformer_results=xfmr_results,
        p_gen_mw=round(p_gen_pu * s_base, 6),
        q_gen_mvar=round(q_gen_pu * s_base, 6),
        p_load_mw=round(p_load_pu * s_base, 6),
        q_load_mvar=round(q_load_pu * s_base, 6),
        p_loss_mw=round(total_p_loss_pu * s_base, 6),
        q_loss_mvar=round(total_q_loss_pu * s_base, 6),
        p_balance_residual_pu=p_balance_res,
        q_balance_residual_pu=q_balance_res,
        solver_name=solver_name,
    )


def solve_nr_power_flow(
    net: dict[str, Any],
    case_id: str = "Case_1",
    mode: str = "future",
    is_contingency: bool = False,
    light_load_scale: float = 0.30,
    tol: float = 1e-9,
    max_iter: int = 50,
) -> PowerFlowResult:
    """Solver A: Polar-coordinate Newton-Raphson AC power flow."""
    ybus, bus_names, bus_idx = build_ybus(net, include_shunt_caps=True)
    p_spec, q_spec = _build_load_vectors(net, bus_idx, mode=mode, light_load_scale=light_load_scale)

    n = len(bus_names)
    pq_indices = list(range(1, n))
    npq = len(pq_indices)

    v_mag: NDArray[np.float64] = np.ones(n, dtype=np.float64)
    v_mag[0] = float(net["utility_source"].get("v_set_pu", 1.0))
    v_ang: NDArray[np.float64] = np.zeros(n, dtype=np.float64)

    g_mat = np.real(ybus)
    b_mat = np.imag(ybus)

    converged = False
    max_mis = float("inf")
    iterations = 0

    for step in range(1, max_iter + 1):
        iterations = step
        p_calc: NDArray[np.float64] = np.zeros(n, dtype=np.float64)
        q_calc: NDArray[np.float64] = np.zeros(n, dtype=np.float64)
        for i in range(n):
            theta_ij = v_ang[i] - v_ang
            p_calc[i] = v_mag[i] * np.sum(v_mag * (g_mat[i] * np.cos(theta_ij) + b_mat[i] * np.sin(theta_ij)))
            q_calc[i] = v_mag[i] * np.sum(v_mag * (g_mat[i] * np.sin(theta_ij) - b_mat[i] * np.cos(theta_ij)))

        dp = p_spec[pq_indices] - p_calc[pq_indices]
        dq = q_spec[pq_indices] - q_calc[pq_indices]
        mismatch = np.concatenate([dp, dq])
        max_mis = float(np.max(np.abs(mismatch))) if mismatch.size else 0.0
        if max_mis < tol:
            converged = True
            break

        j11: NDArray[np.float64] = np.zeros((npq, npq), dtype=np.float64)
        j12: NDArray[np.float64] = np.zeros((npq, npq), dtype=np.float64)
        j21: NDArray[np.float64] = np.zeros((npq, npq), dtype=np.float64)
        j22: NDArray[np.float64] = np.zeros((npq, npq), dtype=np.float64)

        for r, i in enumerate(pq_indices):
            for c, j in enumerate(pq_indices):
                if i == j:
                    j11[r, c] = -q_calc[i] - b_mat[i, i] * (v_mag[i] ** 2)
                    j12[r, c] = p_calc[i] / v_mag[i] + g_mat[i, i] * v_mag[i]
                    j21[r, c] = p_calc[i] - g_mat[i, i] * (v_mag[i] ** 2)
                    j22[r, c] = q_calc[i] / v_mag[i] - b_mat[i, i] * v_mag[i]
                else:
                    th = v_ang[i] - v_ang[j]
                    j11[r, c] = v_mag[i] * v_mag[j] * (g_mat[i, j] * math.sin(th) - b_mat[i, j] * math.cos(th))
                    j12[r, c] = v_mag[i] * (g_mat[i, j] * math.cos(th) + b_mat[i, j] * math.sin(th))
                    j21[r, c] = -v_mag[i] * v_mag[j] * (g_mat[i, j] * math.cos(th) + b_mat[i, j] * math.sin(th))
                    j22[r, c] = v_mag[i] * (g_mat[i, j] * math.sin(th) - b_mat[i, j] * math.cos(th))

        jac = np.block([[j11, j12], [j21, j22]])
        delta = np.linalg.solve(jac, mismatch)
        v_ang[pq_indices] += delta[:npq]
        v_mag[pq_indices] += delta[npq:]

    v_complex: NDArray[np.complex128] = (v_mag * np.exp(1j * v_ang)).astype(np.complex128)
    return _postprocess_flows(
        net, ybus, bus_names, bus_idx, v_complex, p_spec, q_spec,
        case_id, converged, iterations, max_mis, is_contingency, solver_name="polar_nr",
    )


def solve_zbus_gauss_crosscheck(
    net: dict[str, Any],
    case_id: str = "Case_1",
    mode: str = "future",
    is_contingency: bool = False,
    light_load_scale: float = 0.30,
    tol: float = 1e-10,
    max_iter: int = 100,
) -> PowerFlowResult:
    """Solver B (Independent): Implicit Z-Bus Current-Injection Gauss method (zero shared Jacobian code)."""
    ybus, bus_names, bus_idx = build_ybus(net, include_shunt_caps=True)
    p_spec, q_spec = _build_load_vectors(net, bus_idx, mode=mode, light_load_scale=light_load_scale)
    s_spec_n = p_spec[1:] + 1j * q_spec[1:]

    v_slack = complex(float(net["utility_source"].get("v_set_pu", 1.0)), 0.0)
    y_nn = ybus[1:, 1:]
    y_ns = ybus[1:, 0]
    z_nn = np.linalg.inv(y_nn)
    v_noload = -z_nn @ (y_ns * v_slack)

    v_n: NDArray[np.complex128] = v_noload.copy()
    converged = False
    max_mis = float("inf")
    iterations = 0

    for step in range(1, max_iter + 1):
        iterations = step
        i_inj = np.conj(s_spec_n / v_n)
        v_next = v_noload + z_nn @ i_inj
        v_full = np.concatenate([[v_slack], v_next])
        s_calc = v_full[1:] * np.conj((ybus @ v_full)[1:])
        max_mis = float(np.max(np.abs(s_calc - s_spec_n)))
        v_n = v_next
        if max_mis < tol:
            converged = True
            break

    v_complex: NDArray[np.complex128] = np.concatenate([[v_slack], v_n])
    return _postprocess_flows(
        net, ybus, bus_names, bus_idx, v_complex, p_spec, q_spec,
        case_id, converged, iterations, max_mis, is_contingency, solver_name="implicit_zbus_gauss",
    )


def _apply_switching(base_net: dict[str, Any], open_ids: list[str], close_ids: list[str]) -> dict[str, Any]:
    net = deepcopy(base_net)
    open_set, close_set = set(open_ids), set(close_ids)
    for group in ("transformers", "branches", "capacitors"):
        for elem in net.get(group, []):
            if elem["id"] in open_set:
                elem["status"] = "open"
            elif elem["id"] in close_set:
                elem["status"] = "closed"
    return net


def run_contingency_suite(
    base_net: dict[str, Any],
    light_load_scale: float = 0.30,
    switch_caps_off_at_light_load: bool = False,
) -> dict[str, PowerFlowResult]:
    """Run complete T03 case matrix: Case 0 Existing, Case 1 Future N-0, Case 2a..2m N-1, Case 3 Light-Load."""
    results: dict[str, PowerFlowResult] = {}
    results["Case_0_Existing"] = solve_nr_power_flow(base_net, "Case_0_Existing", mode="existing", is_contingency=False)
    results["Case_1_Future_N0"] = solve_nr_power_flow(base_net, "Case_1_Future_N0", mode="future", is_contingency=False)

    for idx_c, cont in enumerate(base_net.get("contingencies", []), start=1):
        cid = f"Case_2{chr(96 + idx_c)}_{cont['id']}"
        switched = _apply_switching(base_net, cont.get("open", []), cont.get("close", []))
        results[cid] = solve_nr_power_flow(switched, cid, mode="future", is_contingency=True)

    light_net = deepcopy(base_net)
    if switch_caps_off_at_light_load:
        for cap in light_net.get("capacitors", []):
            if cap.get("switched", True):
                cap["status"] = "open"
    results["Case_3_LightLoad"] = solve_nr_power_flow(
        light_net, "Case_3_LightLoad", mode="light", is_contingency=False, light_load_scale=light_load_scale
    )
    return results


def short_circuit_zbus(
    net: dict[str, Any],
    c_factor: float = 1.0,
    freq_hz: float = 60.0,
    contact_parting_s: float = 0.05,
) -> list[ShortCircuitBusResult]:
    """3-phase short-circuit via Z_bus = Y_bus^-1 and IEEE C37.010 separate R & X matrices."""
    s_base = float(net["base"]["s_base_mva"])
    v_base = float(net["base"]["v_base_kv"])
    z_base = (v_base ** 2) / s_base

    ybus, bus_names, idx = build_ybus(net, include_shunt_caps=False)
    # Remove GRID_INF (grounded behind utility impedance) for Thevenin Z_bus at energized buses
    z_bus = np.linalg.inv(ybus[1:, 1:])

    # Separate R-only and X-only admittance matrices per IEEE C37.010
    n = len(bus_names)
    y_r: NDArray[np.float64] = np.zeros((n, n), dtype=np.float64)
    y_x: NDArray[np.float64] = np.zeros((n, n), dtype=np.float64)

    def _stamp_rx(i: int, j: int, r_pu: float, x_pu: float, tap: float = 1.0) -> None:
        gr = 1.0 / max(r_pu, 1e-9)
        bx = 1.0 / max(x_pu, 1e-9)
        y_r[i, i] += gr / (tap * tap)
        y_r[j, j] += gr
        y_r[i, j] -= gr / tap
        y_r[j, i] -= gr / tap

        y_x[i, i] += bx / (tap * tap)
        y_x[j, j] += bx
        y_x[i, j] -= bx / tap
        y_x[j, i] -= bx / tap

    util_bus = net.get("utility_source", {}).get("bus", "UTIL")
    r_u, x_u = _utility_z_pu(net["utility_source"], s_base)
    _stamp_rx(0, idx[util_bus], r_u, x_u)

    for xf in net.get("transformers", []):
        if xf.get("status", "closed") != "closed":
            continue
        r_pu, x_pu = _transformer_z_pu_sys(xf, s_base, v_base)
        _stamp_rx(idx[xf["from_bus"]], idx[xf["to_bus"]], r_pu, x_pu, float(xf.get("tap_pu", 1.0)))

    for br in net.get("branches", []):
        if br.get("status", "closed") != "closed":
            continue
        length_km = _branch_length_km(br)
        if length_km <= 0.0:
            r_pu, x_pu = 1e-5, 1e-4
        else:
            sets = max(1, int(br.get("sets", 1)))
            r1, x1 = _cable_r_x_ohm_km(br)
            r_pu = (r1 * length_km) / (sets * z_base)
            x_pu = (x1 * length_km) / (sets * z_base)
        _stamp_rx(idx[br["from_bus"]], idx[br["to_bus"]], r_pu, x_pu)

    r_bus = np.linalg.inv(y_r[1:, 1:])
    x_bus = np.linalg.inv(y_x[1:, 1:])
    breaker_ratings: dict[str, float] = net.get("breaker_ratings_ka", {})

    sc_results: list[ShortCircuitBusResult] = []
    for k, bus in enumerate(bus_names[1:]):
        zkk = abs(z_bus[k, k])
        ik_3ph_ka = (c_factor * v_base) / (SQRT3 * zkk * z_base)
        xr = float(x_bus[k, k] / max(r_bus[k, k], 1e-12))
        asym_req = xr > 17.0
        tau = xr / (2.0 * math.pi * freq_hz)
        mf = math.sqrt(1.0 + 2.0 * math.exp(-2.0 * contact_parting_s / max(tau, 1e-9))) if asym_req else 1.0
        ik_asym_ka = ik_3ph_ka * mf
        rating = breaker_ratings.get(bus)
        duty_pct = round(100.0 * ik_asym_ka / rating, 2) if rating else None
        status = "PASS" if (duty_pct is None or duty_pct <= 100.0) else "FAIL_BREAKER_DUTY"
        sc_results.append(
            ShortCircuitBusResult(
                bus=bus,
                zkk_mag_pu=round(zkk, 6),
                ik_3ph_ka=round(ik_3ph_ka, 3),
                xr_c37_010=round(xr, 2),
                asymmetric_check_required=asym_req,
                asym_multiplying_factor=round(mf, 4),
                ik_asym_ka=round(ik_asym_ka, 3),
                breaker_rating_ka=rating,
                duty_pct=duty_pct,
                status=status,
            )
        )
    return sc_results


def optimize_mitigation(
    base_net: dict[str, Any],
    v_n0_limits: tuple[float, float] = (0.95, 1.05),
    v_n1_limits: tuple[float, float] = (0.917, 1.058),
    target_pf: float = 0.96,
) -> dict[str, Any]:
    """Tiered Level 1 -> Level 2 -> Level 3 mitigation optimizer with full post-upgrade verification."""
    net = deepcopy(base_net)
    actions: list[dict[str, Any]] = []

    def _is_compliant(suite: dict[str, PowerFlowResult]) -> tuple[bool, list[str]]:
        viols: list[str] = []
        for cid, res in suite.items():
            if not res.converged:
                viols.append(f"{cid}: non-convergent")
                continue
            vmin_lim, vmax_lim = v_n1_limits if cid.startswith("Case_2") else v_n0_limits
            for bus, v in res.v_mag_pu.items():
                if bus in ("GRID_INF", net.get("utility_source", {}).get("bus", "UTIL")):
                    continue
                if v < vmin_lim or v > vmax_lim:
                    viols.append(f"{cid}:{bus} V={v:.4f} outside [{vmin_lim}, {vmax_lim}]")
            for br in res.branch_results:
                if br["status"] == "closed" and br["loading_pct"] > 100.0:
                    viols.append(f"{cid}:Branch {br['id']} loading={br['loading_pct']}%")
            for xf in res.transformer_results:
                if xf["status"] == "closed" and xf["governing_loading_pct"] > 100.0:
                    viols.append(f"{cid}:Xfmr {xf['id']} loading={xf['governing_loading_pct']}%")
        return len(viols) == 0, viols

    # Level 1: Transformer LTC/DETC tap optimization (boost secondary by lowering primary tap)
    for tap_candidate in (0.975, 0.9625, 0.95):
        trial = deepcopy(net)
        for xf in trial.get("transformers", []):
            lo, hi = xf.get("ltc_range", [0.95, 1.05])
            if lo <= tap_candidate <= hi:
                xf["tap_pu"] = tap_candidate
        suite = run_contingency_suite(trial, switch_caps_off_at_light_load=True)
        ll_max = max(v for b, v in suite["Case_3_LightLoad"].v_mag_pu.items() if b != "GRID_INF")
        if ll_max <= v_n0_limits[1]:
            net = trial
            actions.append({"level": 1, "action": "adjust_transformer_tap", "tap_pu": tap_candidate})
            ok, _ = _is_compliant(suite)
            if ok:
                return {"mitigated_net": net, "actions": actions, "post_cases": suite, "violations": []}

    # Level 2: Switched shunt capacitors at low-PF heavy buses (target PF 0.95-0.98)
    caps = list(net.get("capacitors", []))
    for ld in net.get("loads", []):
        p_tot = float(ld.get("p_exist_kw", 0.0)) + float(ld.get("p_new_kw", 0.0))
        if p_tot <= 0:
            continue
        q_tot = (
            float(ld.get("p_exist_kw", 0.0)) * math.tan(math.acos(float(ld.get("pf_exist", 0.90))))
            + float(ld.get("p_new_kw", 0.0)) * math.tan(math.acos(float(ld.get("pf_new", 0.90))))
        )
        pf_cur = p_tot / math.hypot(p_tot, q_tot)
        if pf_cur < target_pf:
            q_target = p_tot * math.tan(math.acos(target_pf))
            q_need = max(0.0, q_tot - q_target)
            q_bank = math.ceil(q_need / 300.0) * 300.0
            if q_bank > 0:
                caps.append(
                    {"id": f"CAP_{ld['bus']}", "bus": ld["bus"], "q_kvar": q_bank, "status": "closed", "switched": True}
                )
                actions.append({"level": 2, "action": "add_switched_capacitor", "bus": ld["bus"], "q_kvar": q_bank})
    net["capacitors"] = caps
    suite = run_contingency_suite(net, switch_caps_off_at_light_load=True)
    ok, viols = _is_compliant(suite)
    if ok:
        return {"mitigated_net": net, "actions": actions, "post_cases": suite, "violations": []}

    # Level 3: Physical reinforcement (parallel cable sets on thermally overloaded branches)
    overloaded_branches: set[str] = set()
    for res in suite.values():
        for br in res.branch_results:
            if br["status"] == "closed" and br["loading_pct"] > 100.0:
                overloaded_branches.add(br["id"])
    for br in net.get("branches", []):
        if br["id"] in overloaded_branches:
            br["sets"] = int(br.get("sets", 1)) + 1
            actions.append(
                {"level": 3, "action": "add_parallel_cable_set", "branch_id": br["id"], "new_sets": br["sets"]}
            )

    suite = run_contingency_suite(net, switch_caps_off_at_light_load=True)
    _, viols = _is_compliant(suite)
    return {"mitigated_net": net, "actions": actions, "post_cases": suite, "violations": viols}
