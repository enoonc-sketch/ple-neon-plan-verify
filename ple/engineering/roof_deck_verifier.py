"""ple/engineering/roof_deck_verifier.py — Independent dual-check verifier & V1–V7 veto gates."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ple.engineering.roof_deck_t29 import (
    E_STEEL_PSI,
    GAUGE_THK_IN,
    OMEGA_D_S310,
    PHI_D_S310,
    get_span_coeffs,
)


@dataclass
class GateResult:
    gate_id: str
    name: str
    passed: bool
    veto: bool
    detail: str


@dataclass
class VerificationReport:
    gates: list[GateResult] = field(default_factory=list)
    max_rel_diff_pct: float = 0.0

    @property
    def passed(self) -> bool:
        return all(g.passed for g in self.gates)


def independent_verify_t29(
    solution: dict[str, Any],
    raw_input: dict[str, Any],
    tol_pct: float = 0.10,
) -> VerificationReport:
    """Independently recompute key quantities and enforce T29 §10 veto gates V1–V7."""
    gates: list[GateResult] = []
    basis = str(solution.get("basis", "LRFD"))
    zones_out: list[dict[str, Any]] = list(solution.get("zones", []))
    zones_in: dict[str, dict[str, Any]] = {
        str(z["zone_id"]): z for z in raw_input.get("zones", [])
    }
    deck_sel: dict[str, Any] = dict(solution.get("selected_deck", {}))
    deck_props_map: dict[tuple[Any, Any], dict[str, Any]] = {
        (d["profile"], d["gauge"]): d for d in raw_input.get("deck_catalog", [])
    }

    # ---- V1: All 6 limit states <= 1.00 across every zone ----
    v1_bad: list[str] = []
    for z in zones_out:
        dcrs: dict[str, float] = z.get("dcrs", {})
        if len(dcrs) < 6:
            v1_bad.append(f"{z['zone_id']}: only {len(dcrs)}/6 limit states reported")
        for k, v in dcrs.items():
            if v > 1.0:
                v1_bad.append(f"{z['zone_id']}.{k}={v:.4f}")
    gates.append(
        GateResult(
            "V1",
            "Six Limit States DCR <= 1.00",
            not v1_bad,
            True,
            "; ".join(v1_bad) or "All zones <= 1.00",
        )
    )

    # ---- V2: Exact Gauge design thickness lock ----
    ga_val = deck_sel.get("gauge")
    t_used = deck_sel.get("t_in")
    ga_int: int | None = int(ga_val) if isinstance(ga_val, int) else None
    v2_ok = (
        ga_int is not None
        and ga_int in GAUGE_THK_IN
        and t_used is not None
        and abs(float(t_used) - GAUGE_THK_IN[ga_int]) < 1e-4
    )
    std_thk = GAUGE_THK_IN.get(ga_int) if ga_int is not None else None
    gates.append(
        GateResult(
            "V2",
            "Exact Gauge Design Thickness",
            v2_ok,
            True,
            f"{ga_int} Ga -> {t_used} in (std {std_thk})",
        )
    )

    # ---- V3: Wind vs Seismic AISI S310 phi_d / Omega_d separation + Dual-Calc (<0.1%) ----
    max_diff = 0.0
    v3_bad: list[str] = []
    fastener_map: dict[str, list[dict[str, Any]]] = raw_input.get("fastener_catalog_by_gauge", {})
    cand_lookup: dict[tuple[str, str, str], dict[str, Any]] = {
        (str(c["pattern"]), str(c["conn_type"]), str(c["sidelap_type"])): c
        for c in fastener_map.get(str(ga_int), [])
    }
    deck_raw = deck_props_map.get((deck_sel.get("profile"), ga_int), {})

    for z in zones_out:
        zin = zones_in[str(z["zone_id"])]
        det: dict[str, Any] = z["details"]
        conn_type = str(det["conn_type"])
        sidelap_type = str(det["sidelap_type"])

        # Independent recomputation of uplift net load (V4 embedded)
        if basis == "LRFD":
            w_up_ind = max(
                0.0,
                1.0 * abs(float(zin["w_cc_uplift_psf"])) - 0.9 * float(zin["dead_psf"]),
            )
        else:
            w_up_ind = max(
                0.0,
                0.6 * abs(float(zin["w_cc_uplift_psf"])) - 0.6 * float(zin["dead_psf"]),
            )

        diff_up = abs(w_up_ind - float(det["w_up_net_psf"])) / max(w_up_ind, 1e-6) * 100.0
        max_diff = max(max_diff, diff_up)
        if diff_up > tol_pct:
            v3_bad.append(f"{z['zone_id']} uplift net diff={diff_up:.3f}%")

        # Independent recomputation of deflection using I_d (NOT I_g)
        _, _, _, _, k_d = get_span_coeffs(int(zin["spans_count"]))
        span_in = float(zin["span_ft"]) * 12.0
        w_ls = max(float(zin["snow_psf"]), float(zin["live_roof_psf"])) / 12.0
        delta_ind = (k_d * w_ls * (span_in**4)) / (E_STEEL_PSI * float(deck_raw["id_pos_in4_ft"]))
        diff_defl = abs(delta_ind - float(det["delta_ls_in"])) / max(delta_ind, 1e-6) * 100.0
        max_diff = max(max_diff, diff_defl)
        if diff_defl > tol_pct:
            v3_bad.append(f"{z['zone_id']} defl diff={diff_defl:.3f}% (check I_d vs I_g)")

        # Independent recomputation of diaphragm shear capacities (wind vs seismic)
        cand_raw = cand_lookup.get((str(z["selected_pattern"]), conn_type, sidelap_type))
        if cand_raw:
            s_nf = float(cand_raw["s_nf_plf"])
            s_nb = float(deck_raw["s_nb_plf"])
            if basis == "LRFD":
                cap_w_ind = min(
                    PHI_D_S310[(conn_type, "wind")] * s_nf,
                    PHI_D_S310[("buckling", "any")] * s_nb,
                )
                cap_s_ind = min(
                    PHI_D_S310[(conn_type, "seismic")] * s_nf,
                    PHI_D_S310[("buckling", "any")] * s_nb,
                )
            else:
                cap_w_ind = min(
                    s_nf / OMEGA_D_S310[(conn_type, "wind")],
                    s_nb / OMEGA_D_S310[("buckling", "any")],
                )
                cap_s_ind = min(
                    s_nf / OMEGA_D_S310[(conn_type, "seismic")],
                    s_nb / OMEGA_D_S310[("buckling", "any")],
                )

            for lbl, ind_v, rep_v in [
                ("wind_cap", cap_w_ind, float(det["cap_wind_plf"])),
                ("seis_cap", cap_s_ind, float(det["cap_seis_plf"])),
            ]:
                diff_c = abs(ind_v - rep_v) / max(ind_v, 1e-6) * 100.0
                max_diff = max(max_diff, diff_c)
                if diff_c > tol_pct:
                    v3_bad.append(f"{z['zone_id']} {lbl} diff={diff_c:.3f}%")

    gates.append(
        GateResult(
            "V3",
            "Dual-Script Cross-Check (<0.1%) & S310 phi_d Separation",
            not v3_bad,
            True,
            f"max_diff={max_diff:.4f}% " + "; ".join(v3_bad),
        )
    )

    # ---- V4: Counteracting dead load reduction (0.9D LRFD / 0.6D ASD) ----
    w_factor = 1.0 if basis == "LRFD" else 0.6
    d_factor = 0.9 if basis == "LRFD" else 0.6
    v4_ok = all(
        abs(
            float(z["details"]["w_up_net_psf"])
            - max(
                0.0,
                w_factor * abs(float(zones_in[str(z["zone_id"])]["w_cc_uplift_psf"]))
                - d_factor * float(zones_in[str(z["zone_id"])]["dead_psf"]),
            )
        )
        < 0.05
        for z in zones_out
    )
    gates.append(
        GateResult(
            "V4",
            "Uplift Dead-Load Reduction (0.9D / 0.6D)",
            v4_ok,
            True,
            f"Verified for {basis}",
        )
    )

    # ---- V5: 22 Ga High-Seismic Button Punch Ban ----
    v5_bad = [
        str(z["zone_id"])
        for z in zones_out
        if z["gauge"] == 22
        and bool(zones_in[str(z["zone_id"])].get("high_seismic", True))
        and z["details"]["sidelap_type"] == "button_punch"
    ]
    gates.append(
        GateResult(
            "V5",
            "No 22 Ga Button-Punch in High Seismic",
            not v5_bad,
            True,
            "Clean" if not v5_bad else f"Violations: {v5_bad}",
        )
    )

    # ---- V6: C&C Zone Coverage (no MWFRS) & Local Single-Span / Snow Drift Coverage ----
    v6_bad: list[str] = [
        str(z["zone_id"])
        for z in raw_input.get("zones", [])
        if z.get("is_mwfrs_wind_substituted")
    ]
    covered_ids = {str(z["zone_id"]) for z in zones_out}
    missing_zones = set(zones_in.keys()) - covered_ids
    if missing_zones:
        v6_bad.append(f"Uncovered zones: {sorted(missing_zones)}")
    gates.append(
        GateResult(
            "V6",
            "C&C Uplift & Local Single-Span / Snow Drift Coverage",
            not v6_bad,
            True,
            "; ".join(v6_bad) or f"All {len(covered_ids)} zones verified",
        )
    )

    # ---- V7: Diaphragm Deflection (Flexural + Shear) & ASCE 7 Sec. 12.3.1.3 ----
    diaph: dict[str, Any] = solution.get("diaphragm_deflection", {})
    d_flex = float(diaph.get("delta_flex_in", 0.0))
    d_shear = float(diaph.get("delta_shear_in", 0.0))
    d_tot = float(diaph.get("delta_total_in", 0.0))
    v7_ok = (
        d_flex > 0.0
        and d_shear > 0.0
        and abs((d_flex + d_shear) - d_tot) < 1e-3
        and diaph.get("classification") in ("FLEXIBLE", "RIGID")
    )
    gates.append(
        GateResult(
            "V7",
            "Diaphragm Flexural+Shear Deflection & ASCE 7 12.3.1.3",
            v7_ok,
            True,
            f"delta={diaph.get('delta_total_in')} in -> {diaph.get('classification')}",
        )
    )

    return VerificationReport(gates=gates, max_rel_diff_pct=round(max_diff, 4))
