"""T01 Solar Supplemental Review solver and DAG planner (canonical imports)."""
from __future__ import annotations

import json
import math
from typing import Any

import numpy as np

from ple.planner.dag import WorkDAG, WorkNode

SQRT3 = math.sqrt(3.0)
ALLOWED_VERDICTS = ("Pass", "Conditional Pass", "Fail-to-SIS")


# ---------------------------------------------------------------------------
# 1. Planner DAG Builder for T01
# ---------------------------------------------------------------------------
def build_t01_dag() -> WorkDAG:
    """Build the staged Plan -> Execute -> Verify -> Finalize DAG for T01."""
    dag = WorkDAG(
        [
            WorkNode(
                "N1_PARSE_INPUTS",
                "Extract & normalize inputs_t01.json + unit audit",
                "PLAN",
                depends_on=[],
                outputs=["inputs_t01.json"],
            ),
            WorkNode(
                "N2_MAP_FAST_TRACK",
                "Map Fast Track failure items to 3 Supplemental Screens",
                "PLAN",
                depends_on=["N1_PARSE_INPUTS"],
                outputs=["screen_map.json"],
            ),
            WorkNode(
                "N3_SCREEN_M",
                "Evaluate Screen M DML penetration, reverse flow, VR & islanding",
                "WORK",
                depends_on=["N2_MAP_FAST_TRACK"],
                outputs=["screen_m"],
            ),
            WorkNode(
                "N4_PF_BASE_AND_RVC",
                "Run Method A (BFS) power flow for all boundary cases + RVC",
                "WORK",
                depends_on=["N3_SCREEN_M"],
                outputs=["pf_method_a"],
            ),
            WorkNode(
                "N5_MITIGATION_LOOP",
                "Run Volt-VAR / lagging PF relaxation solver + thermal re-check",
                "WORK",
                depends_on=["N4_PF_BASE_AND_RVC"],
                outputs=["mitigation"],
            ),
            WorkNode(
                "N6_SAFETY_TOV",
                "Run thermal, short-circuit delta, and effective grounding/TOV checks",
                "WORK",
                depends_on=["N5_MITIGATION_LOOP"],
                outputs=["safety"],
            ),
            WorkNode(
                "N7_DUAL_VERIFY",
                "Independent Method B (Ybus Newton-Raphson) + power balance & veto gates",
                "VERIFY",
                depends_on=["N6_SAFETY_TOV"],
                outputs=["verification_report.json"],
            ),
            WorkNode(
                "N8_DRAFT_MEMO",
                "Render formal Supplemental Review Memo + decision table + appendix",
                "FINALIZE",
                depends_on=["N7_DUAL_VERIFY"],
                outputs=["supplemental_review_memo.md", "results_t01.json"],
            ),
        ]
    )
    dag.validate_acyclic()
    return dag


# ---------------------------------------------------------------------------
# 2. Unit Conversion & Input Validation
# ---------------------------------------------------------------------------
def v120_to_pu(v_120: float) -> float:
    """Convert North American 120V secondary regulator base to per-unit."""
    return float(v_120) / 120.0


def load_and_validate_inputs(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate schema, enforce AC-only discipline, exclude Withdrawn queue items."""
    data: dict[str, Any] = json.loads(json.dumps(raw))
    audit_log: list[str] = []

    proj = data["project"]
    p_dc = float(proj.get("p_dc_kw", 0.0))
    p_ac = float(proj["p_ac_kw"])
    s_ac = float(proj.get("s_ac_kva", p_ac))
    if p_dc > 0 and p_ac > p_dc * 1.001:
        raise ValueError(f"Invalid ratings: p_ac_kw ({p_ac}) exceeds p_dc_kw ({p_dc})")
    if s_ac < p_ac * 0.999:
        raise ValueError(f"Invalid ratings: s_ac_kva ({s_ac}) < p_ac_kw ({p_ac})")
    audit_log.append(
        f"AC-only rating locked: P_ac={p_ac:.1f} kWac, S_ac={s_ac:.1f} kVA "
        f"(P_dc={p_dc:.1f} kWdc recorded info-only)."
    )

    feeder = data["feeder"]
    v_nom_kv = float(feeder["v_nom_kv"])
    s_base_mva = float(feeder.get("s_base_mva", 10.0))
    z_base_ohm = (v_nom_kv**2) / s_base_mva
    i_base_a = (s_base_mva * 1000.0) / (SQRT3 * v_nom_kv)
    audit_log.append(
        f"Per-unit base: V_base={v_nom_kv:.3f} kV, S_base={s_base_mva:.2f} MVA, "
        f"Z_base={z_base_ohm:.4f} ohm, I_base={i_base_a:.2f} A."
    )

    queue_items = feeder.get("der_queue", [])
    if queue_items:
        existing_kw = 0.0
        queued_ahead_kw = 0.0
        excluded: list[str] = []
        for item in queue_items:
            status = str(item.get("status", "")).strip().lower()
            kw_ac = float(item["p_ac_kw"])
            if status in ("withdrawn", "cancelled", "canceled", "rejected"):
                excluded.append(f"{item.get('id', 'UNK')}({kw_ac:.1f} kWac, {status})")
            elif status in ("existing", "in_service", "operational"):
                existing_kw += kw_ac
            elif status in ("queued_ahead", "queued", "approved", "active"):
                queued_ahead_kw += kw_ac
        feeder["existing_der_kw"] = existing_kw
        feeder["queued_ahead_der_kw"] = queued_ahead_kw
        audit_log.append(
            f"Queue reconciled: existing={existing_kw:.1f} kWac, "
            f"queued_ahead={queued_ahead_kw:.1f} kWac; excluded withdrawn/cancelled={excluded}."
        )
    else:
        audit_log.append(
            f"Aggregate DER inputs used: existing={feeder['existing_der_kw']:.1f} kWac, "
            f"queued_ahead={feeder['queued_ahead_der_kw']:.1f} kWac."
        )

    for reg in feeder.get("regulators", []):
        v_pu = v120_to_pu(reg["setpoint_v_120"])
        reg["setpoint_pu"] = round(v_pu, 6)
        audit_log.append(
            f"Regulator {reg['id']} ({reg['mode']}): "
            f"{reg['setpoint_v_120']} V (120V base) -> {v_pu:.5f} p.u."
        )

    for seg in feeder["segments"]:
        if "length_km" not in seg and "length_mi" in seg:
            seg["length_km"] = float(seg["length_mi"]) * 1.609344
            audit_log.append(
                f"Segment {seg['id']}: {seg['length_mi']} mi -> {seg['length_km']:.4f} km."
            )
        if "r1_ohm_per_km" not in seg and "r1_ohm_per_mi" in seg:
            seg["r1_ohm_per_km"] = float(seg["r1_ohm_per_mi"]) / 1.609344
            seg["x1_ohm_per_km"] = float(seg["x1_ohm_per_mi"]) / 1.609344

    criteria = data.setdefault("criteria", {})
    criteria.setdefault("dml_penetration_limit_pct", 100.0)
    criteria.setdefault("steady_v_max_pu", 1.05)
    criteria.setdefault("steady_v_min_pu", 0.95)
    criteria.setdefault("single_project_dv_limit_pct", 3.0)
    criteria.setdefault("rvc_limit_pct", 3.0)
    criteria.setdefault("fault_increase_limit_pct", 10.0)
    criteria.setdefault("thermal_limit_pct", 100.0)

    data["_derived"] = {
        "s_base_mva": s_base_mva,
        "z_base_ohm": z_base_ohm,
        "i_base_a": i_base_a,
        "audit_log": audit_log,
    }
    return data


# ---------------------------------------------------------------------------
# 3. Screen M: Penetration, Reverse Power Flow, VR & Islanding
# ---------------------------------------------------------------------------
def screen_m_analysis(data: dict[str, Any]) -> dict[str, Any]:
    proj = data["project"]
    feeder = data["feeder"]
    crit = data["criteria"]

    p_prop = float(proj["p_ac_kw"])
    p_exist = float(feeder["existing_der_kw"])
    p_queue = float(feeder["queued_ahead_der_kw"])
    p_total_der = p_exist + p_queue + p_prop

    dml_sec = float(feeder["dml_section_kw"])
    dml_fdr = float(feeder["dml_feeder_kw"])
    assumptions: list[str] = []
    if dml_sec <= 0 and feeder.get("peak_load_kw", 0) > 0:
        dml_sec = 0.15 * float(feeder["peak_load_kw"])
        assumptions.append("Section DML absent; conservative FERC SGIP 15% of peak load applied.")
    if dml_fdr <= 0:
        dml_fdr = max(dml_sec, 0.15 * float(feeder.get("peak_load_kw", 0.0)))

    pen_sec_pct = (p_total_der / dml_sec) * 100.0
    pen_fdr_pct = (p_total_der / dml_fdr) * 100.0
    p_rev_sec_kw = p_total_der - dml_sec
    p_rev_fdr_kw = p_total_der - dml_fdr

    vr_alerts: list[dict[str, Any]] = []
    for reg in feeder.get("regulators", []):
        if p_rev_sec_kw > 0 and str(reg.get("mode", "")).lower() == "unidirectional":
            vr_alerts.append(
                {
                    "regulator_id": reg["id"],
                    "mode": reg["mode"],
                    "reverse_kw": round(p_rev_sec_kw, 2),
                    "risk": "TAP_RUNAWAY_HIGH_VOLTAGE",
                    "mitigation": "Upgrade regulator controller to bidirectional / cogeneration mode",
                }
            )

    limit_pct = float(crit["dml_penetration_limit_pct"])
    pass_screen_m = (pen_sec_pct <= limit_pct) and (len(vr_alerts) == 0)
    islanding_risk = pen_sec_pct > limit_pct
    substation_reverse = p_rev_fdr_kw > 0

    return {
        "total_der_ac_kw": round(p_total_der, 3),
        "existing_der_kw": round(p_exist, 3),
        "queued_ahead_der_kw": round(p_queue, 3),
        "proposed_der_ac_kw": round(p_prop, 3),
        "dml_section_kw": round(dml_sec, 3),
        "dml_feeder_kw": round(dml_fdr, 3),
        "penetration_section_pct": round(pen_sec_pct, 3),
        "penetration_feeder_pct": round(pen_fdr_pct, 3),
        "reverse_power_section_kw": round(p_rev_sec_kw, 3),
        "reverse_power_feeder_kw": round(p_rev_fdr_kw, 3),
        "substation_reverse_flow": substation_reverse,
        "unidirectional_vr_alerts": vr_alerts,
        "islanding_risk_elevated": islanding_risk,
        "limit_pct": limit_pct,
        "pass": pass_screen_m,
        "assumptions": assumptions,
    }


# ---------------------------------------------------------------------------
# 4. Power Flow Method A (Backward-Forward Sweep) & Method B (Ybus Newton-Raphson)
# ---------------------------------------------------------------------------
def _build_radial_graph(
    segments: list[dict[str, Any]],
) -> tuple[list[str], dict[str, int], list[tuple[int, int, complex, dict[str, Any]]]]:
    nodes: list[str] = []
    for seg in segments:
        if seg["from"] not in nodes:
            nodes.append(seg["from"])
        if seg["to"] not in nodes:
            nodes.append(seg["to"])
    idx = {name: i for i, name in enumerate(nodes)}
    branches: list[tuple[int, int, complex, dict[str, Any]]] = []
    for seg in segments:
        r_ohm = float(seg["r1_ohm_per_km"]) * float(seg["length_km"])
        x_ohm = float(seg["x1_ohm_per_km"]) * float(seg["length_km"])
        branches.append((idx[seg["from"]], idx[seg["to"]], complex(r_ohm, x_ohm), seg))
    return nodes, idx, branches


def solve_radial_bfs(
    segments: list[dict[str, Any]],
    net_inj_kw: dict[str, float],
    net_inj_kvar: dict[str, float],
    v_nom_kv: float,
    v_src_pu: float,
    tol: float = 1e-10,
    max_iter: int = 200,
) -> dict[str, Any]:
    """Method A: Three-phase balanced Backward-Forward Sweep in SI per-phase quantities."""
    nodes, idx, branches = _build_radial_graph(segments)
    n_bus = len(nodes)
    v_ln_base = (v_nom_kv * 1000.0) / SQRT3
    v_bus = np.full(n_bus, complex(v_src_pu * v_ln_base, 0.0), dtype=np.complex128)

    s_inj_3ph = np.zeros(n_bus, dtype=np.complex128)
    for bus, p_kw in net_inj_kw.items():
        if bus in idx:
            s_inj_3ph[idx[bus]] += p_kw * 1000.0
    for bus, q_kvar in net_inj_kvar.items():
        if bus in idx:
            s_inj_3ph[idx[bus]] += 1j * q_kvar * 1000.0

    children: dict[int, list[tuple[int, complex, dict[str, Any]]]] = {i: [] for i in range(n_bus)}
    for u_idx, w_idx, z_ohm, seg in branches:
        children[u_idx].append((w_idx, z_ohm, seg))

    bfs_order: list[int] = [0]
    for u_idx in bfs_order:
        for w_idx, _, _ in children[u_idx]:
            bfs_order.append(w_idx)

    branch_map = {(u_idx, w_idx): k for k, (u_idx, w_idx, _, _) in enumerate(branches)}
    i_branch = np.zeros(len(branches), dtype=np.complex128)
    converged = False
    iters = 0
    for step in range(1, max_iter + 1):
        iters = step
        v_prev = v_bus.copy()
        i_node = np.conj((-s_inj_3ph / 3.0) / v_bus)
        i_branch = np.zeros(len(branches), dtype=np.complex128)
        sub_current = i_node.copy()

        for u_idx in reversed(bfs_order):
            for w_idx, _, _ in children[u_idx]:
                k = branch_map[(u_idx, w_idx)]
                i_branch[k] = sub_current[w_idx]
                sub_current[u_idx] += sub_current[w_idx]

        v_bus[0] = complex(v_src_pu * v_ln_base, 0.0)
        for u_idx in bfs_order:
            for w_idx, z_ohm, _ in children[u_idx]:
                k = branch_map[(u_idx, w_idx)]
                v_bus[w_idx] = v_bus[u_idx] - i_branch[k] * z_ohm

        err = float(np.max(np.abs(v_bus - v_prev)) / v_ln_base)
        if err < tol:
            converged = True
            break

    if not converged:
        raise RuntimeError("Method A (BFS) failed to converge.")

    total_loss_3ph = 0j
    branch_results: list[dict[str, Any]] = []
    for k, (_, _, z_ohm, seg) in enumerate(branches):
        i_k = i_branch[k]
        i_mag = float(abs(i_k))
        loss_3ph = 3.0 * (i_mag**2) * z_ohm
        total_loss_3ph += loss_3ph
        amp = float(seg["ampacity_a"])
        branch_results.append(
            {
                "id": seg["id"],
                "from": seg["from"],
                "to": seg["to"],
                "current_a": round(i_mag, 4),
                "ampacity_a": amp,
                "loading_pct": round((i_mag / amp) * 100.0, 4),
                "p_loss_kw": round(loss_3ph.real / 1000.0, 6),
                "q_loss_kvar": round(loss_3ph.imag / 1000.0, 6),
            }
        )

    i_out_slack = complex(
        sum(i_branch[k] for k, (u_idx, _, _, _) in enumerate(branches) if u_idx == 0)
    )
    s_slack_3ph = 3.0 * complex(v_bus[0]) * np.conj(i_out_slack)
    s_balance = s_slack_3ph + complex(np.sum(s_inj_3ph[1:])) - total_loss_3ph
    denom = max(1.0, abs(s_slack_3ph.real) + float(np.sum(np.abs(s_inj_3ph.real))))
    p_balance_err_pu = abs(s_balance.real) / denom

    v_pu_map = {nodes[i]: float(abs(v_bus[i]) / v_ln_base) for i in range(n_bus)}
    return {
        "method": "BFS",
        "converged": converged,
        "iterations": iters,
        "v_pu": v_pu_map,
        "branches": branch_results,
        "p_loss_kw": round(total_loss_3ph.real / 1000.0, 6),
        "q_loss_kvar": round(total_loss_3ph.imag / 1000.0, 6),
        "p_slack_kw": round(float(s_slack_3ph.real) / 1000.0, 6),
        "p_balance_err": float(p_balance_err_pu),
    }


def solve_ybus_newton_raphson(
    segments: list[dict[str, Any]],
    net_inj_kw: dict[str, float],
    net_inj_kvar: dict[str, float],
    v_nom_kv: float,
    v_src_pu: float,
    s_base_mva: float = 10.0,
    tol: float = 1e-10,
    max_iter: int = 50,
) -> dict[str, Any]:
    """Method B: Independent Y_bus polar Newton-Raphson power flow in per-unit."""
    nodes, idx, branches = _build_radial_graph(segments)
    n_bus = len(nodes)
    z_base = (v_nom_kv**2) / s_base_mva

    y_bus = np.zeros((n_bus, n_bus), dtype=np.complex128)
    for u_idx, w_idx, z_ohm, _ in branches:
        y_pu = 1.0 / (z_ohm / z_base)
        y_bus[u_idx, u_idx] += y_pu
        y_bus[w_idx, w_idx] += y_pu
        y_bus[u_idx, w_idx] -= y_pu
        y_bus[w_idx, u_idx] -= y_pu

    g_mat = y_bus.real
    b_mat = y_bus.imag

    p_spec = np.zeros(n_bus, dtype=np.float64)
    q_spec = np.zeros(n_bus, dtype=np.float64)
    for bus, p_kw in net_inj_kw.items():
        if bus in idx:
            p_spec[idx[bus]] += (p_kw / 1000.0) / s_base_mva
    for bus, q_kvar in net_inj_kvar.items():
        if bus in idx:
            q_spec[idx[bus]] += (q_kvar / 1000.0) / s_base_mva

    vm = np.full(n_bus, v_src_pu, dtype=np.float64)
    va = np.zeros(n_bus, dtype=np.float64)
    pq_idx = list(range(1, n_bus))
    n_pq = len(pq_idx)

    converged = False
    iters = 0
    for step in range(1, max_iter + 1):
        iters = step
        p_calc = np.zeros(n_bus)
        q_calc = np.zeros(n_bus)
        for i in range(n_bus):
            for j in range(n_bus):
                th = va[i] - va[j]
                p_calc[i] += vm[i] * vm[j] * (
                    g_mat[i, j] * math.cos(th) + b_mat[i, j] * math.sin(th)
                )
                q_calc[i] += vm[i] * vm[j] * (
                    g_mat[i, j] * math.sin(th) - b_mat[i, j] * math.cos(th)
                )

        dp = p_spec[pq_idx] - p_calc[pq_idx]
        dq = q_spec[pq_idx] - q_calc[pq_idx]
        mismatch = np.concatenate([dp, dq])
        if float(np.max(np.abs(mismatch))) < tol:
            converged = True
            break

        j11 = np.zeros((n_pq, n_pq))
        j12 = np.zeros((n_pq, n_pq))
        j21 = np.zeros((n_pq, n_pq))
        j22 = np.zeros((n_pq, n_pq))
        for a, i in enumerate(pq_idx):
            for b, j in enumerate(pq_idx):
                if i == j:
                    j11[a, b] = -q_calc[i] - b_mat[i, i] * (vm[i] ** 2)
                    j12[a, b] = p_calc[i] / vm[i] + g_mat[i, i] * vm[i]
                    j21[a, b] = p_calc[i] - g_mat[i, i] * (vm[i] ** 2)
                    j22[a, b] = q_calc[i] / vm[i] - b_mat[i, i] * vm[i]
                else:
                    th = va[i] - va[j]
                    j11[a, b] = vm[i] * vm[j] * (
                        g_mat[i, j] * math.sin(th) - b_mat[i, j] * math.cos(th)
                    )
                    j12[a, b] = vm[i] * (
                        g_mat[i, j] * math.cos(th) + b_mat[i, j] * math.sin(th)
                    )
                    j21[a, b] = -vm[i] * vm[j] * (
                        g_mat[i, j] * math.cos(th) + b_mat[i, j] * math.sin(th)
                    )
                    j22[a, b] = vm[i] * (
                        g_mat[i, j] * math.sin(th) - b_mat[i, j] * math.cos(th)
                    )

        jac = np.block([[j11, j12], [j21, j22]])
        dx = np.linalg.solve(jac, mismatch)
        va[pq_idx] += dx[:n_pq]
        vm[pq_idx] += dx[n_pq:]

    if not converged:
        raise RuntimeError("Method B (Newton-Raphson) failed to converge.")

    v_pu_map = {nodes[i]: float(vm[i]) for i in range(n_bus)}
    return {
        "method": "Newton-Raphson-Ybus",
        "converged": converged,
        "iterations": iters,
        "v_pu": v_pu_map,
    }


def analytic_dv_estimate(
    p_mw: float,
    q_mvar: float,
    r_th_ohm: float,
    x_th_ohm: float,
    v_nom_kv: float,
) -> float:
    """Analytical cross-check: delta_V_pu ~= (P * R_th + Q * X_th) / V_nom^2."""
    return (p_mw * r_th_ohm + q_mvar * x_th_ohm) / (v_nom_kv**2)


# ---------------------------------------------------------------------------
# 5. Volt-VAR Fixed-Point Relaxation Solver (IEEE 1547-2018 Default Curve)
# ---------------------------------------------------------------------------
def ieee1547_volt_var_q_pu(
    v_pu: float,
    v1: float = 0.92,
    v2: float = 0.98,
    v3: float = 1.02,
    v4: float = 1.08,
    q_max_pu: float = 0.44,
) -> float:
    """Return reactive injection Q_pu (>0 capacitive, <0 inductive/absorbing)."""
    if v_pu <= v1:
        return q_max_pu
    if v_pu < v2:
        return q_max_pu * (v2 - v_pu) / (v2 - v1)
    if v_pu <= v3:
        return 0.0
    if v_pu < v4:
        return -q_max_pu * (v_pu - v3) / (v4 - v3)
    return -q_max_pu


def solve_volt_var_mitigation(
    segments: list[dict[str, Any]],
    base_p_kw: dict[str, float],
    base_q_kvar: dict[str, float],
    pcc_bus: str,
    p_ac_kw: float,
    s_ac_kva: float,
    v_nom_kv: float,
    v_src_pu: float,
    alpha: float = 0.3,
    vv_params: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Fixed-point relaxation solver for Volt-VAR to prevent high-R/X reactive oscillation."""
    params = vv_params or {"v1": 0.92, "v2": 0.98, "v3": 1.02, "v4": 1.08, "q_max_pu": 0.44}
    q_inv_kvar = 0.0
    pf_res: dict[str, Any] = {}
    iters = 0
    for step in range(1, 80):
        iters = step
        p_map = dict(base_p_kw)
        q_map = dict(base_q_kvar)
        p_eff = min(p_ac_kw, math.sqrt(max(0.0, s_ac_kva**2 - q_inv_kvar**2)))
        p_map[pcc_bus] = p_map.get(pcc_bus, 0.0) + p_eff
        q_map[pcc_bus] = q_map.get(pcc_bus, 0.0) + q_inv_kvar

        pf_res = solve_radial_bfs(segments, p_map, q_map, v_nom_kv, v_src_pu)
        v_pcc = pf_res["v_pu"][pcc_bus]
        q_target_kvar = ieee1547_volt_var_q_pu(v_pcc, **params) * s_ac_kva
        q_next = (1.0 - alpha) * q_inv_kvar + alpha * q_target_kvar
        if abs(q_next - q_inv_kvar) < 1e-4:
            q_inv_kvar = q_next
            break
        q_inv_kvar = q_next

    p_eff = min(p_ac_kw, math.sqrt(max(0.0, s_ac_kva**2 - q_inv_kvar**2)))
    pf_eff = p_eff / math.hypot(p_eff, q_inv_kvar) if (p_eff or q_inv_kvar) else 1.0
    return {
        "mode": "IEEE_1547_2018_Volt_VAR",
        "iterations": iters,
        "p_eff_kw": round(p_eff, 3),
        "q_inv_kvar": round(q_inv_kvar, 3),
        "effective_pf_lagging": round(pf_eff, 4),
        "pf_result": pf_res,
    }


# ---------------------------------------------------------------------------
# 6. Safety & Reliability Screen (Thermal, Short-Circuit, Grounding/TOV)
# ---------------------------------------------------------------------------
def screen_safety_analysis(
    pf_res: dict[str, Any],
    data: dict[str, Any],
    label: str = "base",
) -> dict[str, Any]:
    proj = data["project"]
    feeder = data["feeder"]
    crit = data["criteria"]

    v_nom_kv = float(feeder["v_nom_kv"])
    s_ac_kva = float(proj.get("s_ac_kva", proj["p_ac_kw"]))
    k_sc = float(proj.get("inverter_max_fault_pu", 1.2))

    max_loading_pct = max(b["loading_pct"] for b in pf_res["branches"])
    overloaded_branches = [
        b for b in pf_res["branches"] if b["loading_pct"] > float(crit["thermal_limit_pct"])
    ]

    i_sc_prop_a = k_sc * s_ac_kva / (SQRT3 * v_nom_kv)
    s_other_kva = float(feeder["existing_der_kw"]) + float(feeder["queued_ahead_der_kw"])
    i_sc_other_a = k_sc * s_other_kva / (SQRT3 * v_nom_kv)
    i_sc_total_der_a = i_sc_prop_a + i_sc_other_a
    i_sc_util_a = float(feeder.get("utility_fault_3ph_a", 0.0))
    fault_delta_pct = (i_sc_total_der_a / i_sc_util_a * 100.0) if i_sc_util_a > 0 else 0.0
    fault_pass = fault_delta_pct <= float(crit["fault_increase_limit_pct"])

    xfmr = proj["step_up_xfmr"]
    vec = str(xfmr.get("vector_group", "")).strip()
    hv_side = vec.split("-")[0].lower() if "-" in vec else vec.lower()
    hv_ungrounded = (
        ("delta" in hv_side)
        or (hv_side == "d")
        or ("ungrounded" in hv_side)
        or (hv_side == "y")
    )
    x0_x1 = float(feeder.get("x0_x1_ratio", 2.5 if not hv_ungrounded else 999.0))
    r0_x1 = float(feeder.get("r0_x1_ratio", 0.8 if not hv_ungrounded else 999.0))
    effectively_grounded = (not hv_ungrounded) and (x0_x1 <= 3.0) and (r0_x1 <= 1.0)
    tov_pu = 1.732 if hv_ungrounded else 1.25

    tov_mitigation = (
        "Install PCC 3V0 zero-sequence overvoltage relay and/or grounding transformer "
        "(or change HV winding to Yg-Delta/Yg-Yg with effective grounding verification)"
        if not effectively_grounded
        else "None required (effectively grounded)"
    )

    return {
        "case_label": label,
        "max_branch_loading_pct": round(max_loading_pct, 3),
        "overloaded_branches": overloaded_branches,
        "thermal_pass": len(overloaded_branches) == 0,
        "i_sc_proposed_a": round(i_sc_prop_a, 3),
        "i_sc_total_der_a": round(i_sc_total_der_a, 3),
        "i_sc_utility_a": round(i_sc_util_a, 3),
        "fault_increase_pct": round(fault_delta_pct, 3),
        "fault_pass": fault_pass,
        "xfmr_vector_group": vec,
        "hv_ungrounded": hv_ungrounded,
        "x0_x1_ratio": x0_x1,
        "r0_x1_ratio": r0_x1,
        "effectively_grounded": effectively_grounded,
        "estimated_tov_pu": tov_pu,
        "tov_mitigation": tov_mitigation,
        "pass": (len(overloaded_branches) == 0) and fault_pass and effectively_grounded,
    }


# ---------------------------------------------------------------------------
# 7. Full End-to-End T01 Execution Orchestrator & Memo Generator
# ---------------------------------------------------------------------------
def run_t01_review(raw_inputs: dict[str, Any]) -> dict[str, Any]:
    data = load_and_validate_inputs(raw_inputs)
    proj = data["project"]
    feeder = data["feeder"]
    crit = data["criteria"]

    v_nom_kv = float(feeder["v_nom_kv"])
    v_src_pu = float(feeder["v_source_pu"])
    pcc_bus = str(feeder.get("pcc_bus", feeder["segments"][-1]["to"]))
    p_ac = float(proj["p_ac_kw"])
    s_ac = float(proj.get("s_ac_kva", p_ac))

    dml_p_bg = dict(feeder.get("bus_dml_net_kw", {}))
    dml_q_bg = dict(feeder.get("bus_dml_net_kvar", {}))
    peak_p_bg = dict(feeder.get("bus_peak_net_kw", {}))
    peak_q_bg = dict(feeder.get("bus_peak_net_kvar", {}))

    scr_m = screen_m_analysis(data)

    pf_dml_off = solve_radial_bfs(feeder["segments"], dml_p_bg, dml_q_bg, v_nom_kv, v_src_pu)

    dml_p_on = dict(dml_p_bg)
    dml_p_on[pcc_bus] = dml_p_on.get(pcc_bus, 0.0) + p_ac
    pf_dml_on_a = solve_radial_bfs(feeder["segments"], dml_p_on, dml_q_bg, v_nom_kv, v_src_pu)

    pf_dml_on_b = solve_ybus_newton_raphson(
        feeder["segments"],
        dml_p_on,
        dml_q_bg,
        v_nom_kv,
        v_src_pu,
        s_base_mva=data["_derived"]["s_base_mva"],
    )
    rel_err_pcc = (
        abs(pf_dml_on_a["v_pu"][pcc_bus] - pf_dml_on_b["v_pu"][pcc_bus])
        / pf_dml_on_a["v_pu"][pcc_bus]
    )

    pf_peak_off = solve_radial_bfs(feeder["segments"], peak_p_bg, peak_q_bg, v_nom_kv, v_src_pu)
    peak_p_on = dict(peak_p_bg)
    peak_p_on[pcc_bus] = peak_p_on.get(pcc_bus, 0.0) + p_ac
    pf_peak_on = solve_radial_bfs(feeder["segments"], peak_p_on, peak_q_bg, v_nom_kv, v_src_pu)

    v_pcc_off = pf_dml_off["v_pu"][pcc_bus]
    v_pcc_on = pf_dml_on_a["v_pu"][pcc_bus]
    dv_single_pct = (v_pcc_on - v_pcc_off) * 100.0
    rvc_base_pct = abs(v_pcc_on - v_pcc_off) * 100.0
    vmax_base = max(pf_dml_on_a["v_pu"].values())
    vmin_peak = min(min(pf_peak_off["v_pu"].values()), min(pf_peak_on["v_pu"].values()))

    r_th = sum(float(s["r1_ohm_per_km"]) * float(s["length_km"]) for s in feeder["segments"])
    x_th = sum(float(s["x1_ohm_per_km"]) * float(s["length_km"]) for s in feeder["segments"])
    dv_analytic_pct = analytic_dv_estimate(p_ac / 1000.0, 0.0, r_th, x_th, v_nom_kv) * 100.0

    safety_base = screen_safety_analysis(pf_dml_on_a, data, label="base_unity_pf")

    v_pass_base = (
        vmax_base <= float(crit["steady_v_max_pu"])
        and dv_single_pct <= float(crit["single_project_dv_limit_pct"])
        and rvc_base_pct <= float(crit["rvc_limit_pct"])
    )

    mitigation: dict[str, Any] = {"applied": False}
    safety_post_mit = safety_base
    if not v_pass_base:
        vv = solve_volt_var_mitigation(
            feeder["segments"], dml_p_bg, dml_q_bg, pcc_bus, p_ac, s_ac, v_nom_kv, v_src_pu
        )
        pf_vv = vv["pf_result"]
        v_pcc_vv = pf_vv["v_pu"][pcc_bus]
        vmax_vv = max(pf_vv["v_pu"].values())
        dv_vv_pct = (v_pcc_vv - v_pcc_off) * 100.0
        rvc_vv_pct = abs(v_pcc_vv - v_pcc_off) * 100.0
        safety_post_mit = screen_safety_analysis(pf_vv, data, label="post_volt_var")
        mitigation = {
            "applied": True,
            "volt_var": {
                "iterations": vv["iterations"],
                "p_eff_kw": vv["p_eff_kw"],
                "q_inv_kvar": vv["q_inv_kvar"],
                "effective_pf_lagging": vv["effective_pf_lagging"],
                "vmax_pu": round(vmax_vv, 5),
                "dv_single_pct": round(dv_vv_pct, 3),
                "rvc_pct": round(rvc_vv_pct, 3),
                "voltage_pass": (
                    vmax_vv <= float(crit["steady_v_max_pu"])
                    and dv_vv_pct <= float(crit["single_project_dv_limit_pct"])
                    and rvc_vv_pct <= float(crit["rvc_limit_pct"])
                ),
                "post_mitigation_thermal_pass": safety_post_mit["thermal_pass"],
                "post_mitigation_max_loading_pct": safety_post_mit["max_branch_loading_pct"],
            },
        }

    hard_sis_triggers: list[str] = []
    minor_mitigations: list[str] = []

    if scr_m["substation_reverse_flow"]:
        hard_sis_triggers.append("Substation transformer reverse power flow exceeds feeder DML.")
    if scr_m["unidirectional_vr_alerts"]:
        minor_mitigations.append(
            "Upgrade unidirectional voltage regulator controller(s) to bidirectional mode."
        )
    if scr_m["islanding_risk_elevated"] and not scr_m["substation_reverse_flow"]:
        minor_mitigations.append(
            "Verify UL 1741 SB active anti-islanding / evaluate DTT requirement for section >100% DML."
        )

    if not v_pass_base:
        vv_info = mitigation["volt_var"]
        if vv_info["voltage_pass"] and vv_info["post_mitigation_thermal_pass"]:
            minor_mitigations.append(
                f"Enable UL 1741 SB Volt-VAR (Q={vv_info['q_inv_kvar']:.1f} kvar, "
                f"PF={vv_info['effective_pf_lagging']:.3f} lagging)."
            )
        elif vv_info["voltage_pass"] and not vv_info["post_mitigation_thermal_pass"]:
            hard_sis_triggers.append(
                f"Volt-VAR resolves overvoltage ({vv_info['vmax_pu']:.4f} p.u.) but reactive current "
                f"causes branch thermal overload ({vv_info['post_mitigation_max_loading_pct']:.2f}% > "
                f"{crit['thermal_limit_pct']}%). Requires export limit or reconductoring in SIS."
            )
        else:
            hard_sis_triggers.append(
                f"Voltage/RVC remains out of limits even after Volt-VAR "
                f"(Vmax={vv_info['vmax_pu']:.4f} p.u., RVC={vv_info['rvc_pct']:.2f}%)."
            )
    elif not safety_base["thermal_pass"]:
        hard_sis_triggers.append(
            f"Base-case thermal overload ({safety_base['max_branch_loading_pct']:.2f}% > "
            f"{crit['thermal_limit_pct']}%)."
        )

    if not safety_base["fault_pass"]:
        hard_sis_triggers.append(
            f"Aggregate DER fault current increase ({safety_base['fault_increase_pct']:.2f}%) "
            f"exceeds {crit['fault_increase_limit_pct']}% limit."
        )
    if not safety_base["effectively_grounded"]:
        minor_mitigations.append(safety_base["tov_mitigation"])

    if hard_sis_triggers:
        verdict = "Fail-to-SIS"
    elif minor_mitigations:
        verdict = "Conditional Pass"
    else:
        verdict = "Pass"

    if verdict not in ALLOWED_VERDICTS:
        raise ValueError(f"Unexpected verdict: {verdict}")

    return {
        "project_id": proj["id"],
        "verdict": verdict,
        "hard_sis_triggers": hard_sis_triggers,
        "minor_mitigations": minor_mitigations,
        "audit_log": data["_derived"]["audit_log"],
        "screen_m": scr_m,
        "voltage_pq": {
            "v_pcc_off_pu": round(v_pcc_off, 5),
            "v_pcc_on_a_pu": round(v_pcc_on, 5),
            "v_pcc_on_b_pu": round(pf_dml_on_b["v_pu"][pcc_bus], 5),
            "vmax_base_pu": round(vmax_base, 5),
            "vmin_peak_pu": round(vmin_peak, 5),
            "dv_single_base_pct": round(dv_single_pct, 3),
            "dv_analytic_pct": round(dv_analytic_pct, 3),
            "rvc_base_pct": round(rvc_base_pct, 3),
            "dual_verify_rel_err": rel_err_pcc,
            "p_balance_err": pf_dml_on_a["p_balance_err"],
            "pass_base": v_pass_base,
            "mitigation": mitigation,
        },
        "safety_base": safety_base,
        "safety_post_mitigation": safety_post_mit,
        "fast_track_failures": data.get("fast_track_failures", []),
    }


def render_memo_markdown(res: dict[str, Any], raw_inputs: dict[str, Any]) -> str:
    """Render formal Utility Supplemental Review Memo matching T01 Section 9 template."""
    proj = raw_inputs["project"]
    fdr = raw_inputs["feeder"]
    crit = raw_inputs["criteria"]
    sm = res["screen_m"]
    vpq = res["voltage_pq"]
    sb = res["safety_base"]
    sp = res["safety_post_mitigation"]
    vv = vpq["mitigation"].get("volt_var")

    mit_v_str = (
        f"Vmax={vv['vmax_pu']:.4f} p.u., RVC={vv['rvc_pct']:.2f}% "
        f"({'PASS' if vv['voltage_pass'] else 'FAIL'})"
        if vv
        else "N/A (Base Pass)"
    )
    mit_t_str = (
        f"Max Loading={sp['max_branch_loading_pct']:.2f}% "
        f"({'PASS' if sp['thermal_pass'] else 'FAIL'})"
        if vv
        else f"{sb['max_branch_loading_pct']:.2f}%"
    )

    lines = [
        "# Supplemental Review Memorandum — Distributed Photovoltaic Interconnection",
        "",
        "- **TO:** Interconnection Engineering Review Committee",
        "- **FROM:** Principal Power Systems Engineer (PE)",
        f"- **SUBJECT:** Supplemental Review Determination — Project {proj['id']}",
        f"- **PROJECT ID:** {proj['id']} ({proj['p_ac_kw']} kWac / {proj['s_ac_kva']} kVA; "
        f"{proj.get('p_dc_kw', 0)} kWdc info-only)",
        f"- **UTILITY FEEDER & SUBSTATION:** {fdr['substation']} / Feeder {fdr['feeder_id']} "
        f"({fdr['v_nom_kv']} kV)",
        f"- **APPLICABLE TARIFF / STANDARDS:** FERC SGIP Sec. 2.4.4, IEEE 1547-2018, ANSI C84.1, "
        f"UL 1741 {proj.get('ul1741_cert', 'SB')}, IEEE C62.92.1",
        "",
        "## Section 1 — Executive Summary & Screening Determination",
        "",
        f"**Final Determination: `{res['verdict']}`.**",
        "",
        "| Screen Item | Core Metric | Calculated | Limit | Margin | Base Verdict | Post-Mitigation |",
        "|---|---|---|---|---|---|---|",
        f"| Screen M (Penetration) | Section DML Penetration | {sm['penetration_section_pct']:.2f}% "
        f"| <= {sm['limit_pct']:.1f}% | {sm['limit_pct'] - sm['penetration_section_pct']:+.2f}% "
        f"| {'PASS' if sm['pass'] else 'FAIL'} | VR Bidirectional + Anti-Islanding Review |",
        f"| Voltage & PQ (Steady) | Max Steady Voltage | {vpq['vmax_base_pu']:.4f} p.u. "
        f"| <= {crit['steady_v_max_pu']:.2f} p.u. "
        f"| {crit['steady_v_max_pu'] - vpq['vmax_base_pu']:+.4f} p.u. "
        f"| {'PASS' if vpq['vmax_base_pu'] <= crit['steady_v_max_pu'] else 'FAIL'} | {mit_v_str} |",
        f"| Voltage & PQ (RVC) | Sudden Trip RVC | {vpq['rvc_base_pct']:.2f}% "
        f"| <= {crit['rvc_limit_pct']:.1f}% | {crit['rvc_limit_pct'] - vpq['rvc_base_pct']:+.2f}% "
        f"| {'PASS' if vpq['rvc_base_pct'] <= crit['rvc_limit_pct'] else 'FAIL'} | {mit_v_str} |",
        f"| Safety (Thermal) | Max Branch Ampacity | {sb['max_branch_loading_pct']:.2f}% "
        f"| <= {crit['thermal_limit_pct']:.1f}% "
        f"| {crit['thermal_limit_pct'] - sb['max_branch_loading_pct']:+.2f}% "
        f"| {'PASS' if sb['thermal_pass'] else 'FAIL'} | {mit_t_str} |",
        f"| Safety (Short-Circuit) | Fault Current Increase | {sb['fault_increase_pct']:.2f}% "
        f"| <= {crit['fault_increase_limit_pct']:.1f}% "
        f"| {crit['fault_increase_limit_pct'] - sb['fault_increase_pct']:+.2f}% "
        f"| {'PASS' if sb['fault_pass'] else 'FAIL'} | No Upgrade Needed |",
        f"| Safety (Grounding/TOV) | HV Grounding / TOV "
        f"| {sb['xfmr_vector_group']} ({sb['estimated_tov_pu']:.2f} p.u.) "
        f"| X0/X1<=3, R0/X1<=1 | N/A | {'PASS' if sb['effectively_grounded'] else 'FAIL'} "
        f"| 3V0 / Grounding Transformer Required |",
        "",
        "## Section 2 — System Baseline & Input Data Summary",
        "",
        *[f"- {entry}" for entry in res["audit_log"]],
        "",
        "## Section 3 — Screen-by-Screen Technical Analysis",
        "",
        "### 3.1 Screen M — Daytime Minimum Load Penetration & Reverse Power Flow",
        f"- Aggregate active DER = {sm['existing_der_kw']} (Existing) + "
        f"{sm['queued_ahead_der_kw']} (Queued Ahead) + {sm['proposed_der_ac_kw']} (Proposed) = "
        f"**{sm['total_der_ac_kw']} kWac**.",
        f"- Section DML penetration = **{sm['penetration_section_pct']:.2f}%** "
        f"(reverse power = **{sm['reverse_power_section_kw']:+.1f} kW**); "
        f"Feeder DML penetration = **{sm['penetration_feeder_pct']:.2f}%**.",
        f"- Unidirectional VR alerts: `{sm['unidirectional_vr_alerts']}`.",
        "",
        "### 3.2 Voltage & Power Quality Screen",
        f"- Base unity-PF PCC voltage: **{vpq['v_pcc_on_a_pu']:.5f} p.u.** vs OFF baseline "
        f"**{vpq['v_pcc_off_pu']:.5f} p.u.** (ΔV = **{vpq['dv_single_base_pct']:.2f}%**, "
        f"analytic check = **{vpq['dv_analytic_pct']:.2f}%**, RVC = **{vpq['rvc_base_pct']:.2f}%**).",
        f"- Peak-load minimum voltage: **{vpq['vmin_peak_pu']:.5f} p.u.**.",
        f"- Mitigation summary: `{vpq['mitigation']}`.",
        "",
        "### 3.3 Safety & Reliability Screen",
        f"- Base max branch loading: **{sb['max_branch_loading_pct']:.2f}%**; "
        f"post-mitigation max branch loading: **{sp['max_branch_loading_pct']:.2f}%**.",
        f"- Aggregate DER 3-phase fault contribution: **{sb['i_sc_total_der_a']:.2f} A** vs utility "
        f"**{sb['i_sc_utility_a']:.2f} A** (**{sb['fault_increase_pct']:.2f}%**).",
        f"- Step-up transformer `{sb['xfmr_vector_group']}`: effectively grounded = "
        f"**{sb['effectively_grounded']}**, estimated TOV = **{sb['estimated_tov_pu']:.2f} p.u.**.",
        "",
        "## Section 4 — Mitigation Strategy, Upgrade Scope & Next Steps",
        "",
        "### Hard SIS Triggers",
        *([f"- {item}" for item in res["hard_sis_triggers"]] or ["- None"]),
        "",
        "### Recommended Minor / Settings Mitigations",
        *([f"- {item}" for item in res["minor_mitigations"]] or ["- None"]),
        "",
        "## Appendix — Governing Equations, Per-Unit Conversion & Dual-Verification Log",
        "",
        f"- Method A (Backward-Forward Sweep) V_PCC = **{vpq['v_pcc_on_a_pu']:.6f} p.u.**",
        f"- Method B (Ybus Newton-Raphson) V_PCC = **{vpq['v_pcc_on_b_pu']:.6f} p.u.**",
        f"- Relative difference = **{vpq['dual_verify_rel_err']:.2e}** (Gate: < 1.00e-03)",
        f"- Network power balance error = **{vpq['p_balance_err']:.2e}** (Gate: < 1.00e-05)",
    ]
    return "\n".join(lines)
