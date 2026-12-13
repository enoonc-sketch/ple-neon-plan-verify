"""ple/quality/t09_lv_cable_verifier.py
Independent dual-calculation auditor for PLE T09 (lv-cable-sizing).
Enforces all five veto gates, NEC 110.14(C), NEC 240.4(B) 800A boundary,
NEC 250.122(B)/(F), Ch.9 <=40% conduit fill, Kennelly thermal re-check,
and <0.1% cross-script discrepancy tolerance.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ple.engineering.t09_lv_cable_schedule_engine import (
    AMPACITY_CU_310_16,
    CONDUCTOR_AREA_SQIN_XHHW2,
    CONDUIT_TOTAL_AREA_SQIN,
    KCMIL_TABLE,
    CircuitSpec,
    DuctBankSpec,
    calc_voltage_drop_dual,
    conduit_impedance_group,
    evaluate_duct_bank_temperatures,
    lookup_base_egc,
    ocpd_rule_satisfied,
)


@dataclass(frozen=True)
class GateCheck:
    circuit_id: str
    gate: str
    passed: bool
    veto: bool
    message: str


def audit_lv_cable_schedule(
    bank: DuctBankSpec,
    circuits: list[CircuitSpec],
    solver_output: dict[str, Any],
) -> dict[str, Any]:
    """Run independent verification across every circuit and duct-bank constraint."""
    spec_map = {c.id: c for c in circuits}
    rows: list[dict[str, Any]] = list(solver_output["schedule"])
    checks: list[GateCheck] = []

    occupied: dict[tuple[int, int], dict[str, Any]] = {}
    duplicate_ducts: list[tuple[int, int]] = []
    for r in rows:
        cid = str(r["circuit_id"])
        c = spec_map[cid]
        for pos_raw in r["assigned_ducts"]:
            pos = (int(pos_raw[0]), int(pos_raw[1]))
            if pos in occupied:
                duplicate_ducts.append(pos)
            has_n = "N" in c.wires.upper()
            n_ccc = (
                4
                if (c.phases == 3 and has_n and c.neutral_current_carrying)
                else (3 if c.phases == 3 else 2)
            )
            occupied[pos] = {
                "circuit_id": cid,
                "phase_size": str(r["phase_size"]),
                "conduit_type": str(r["conduit_type"]),
                "n_ccc": n_ccc,
                "i_per_set_a": float(r["i_design_a"]) / int(r["n_sets"]),
            }

    total_ducts = bank.rows * bank.cols
    spare_avail = total_ducts - len(occupied)
    checks.append(
        GateCheck(
            circuit_id="DUCT_BANK",
            gate="G0_DUCT_CAPACITY_AND_SPARES",
            passed=(not duplicate_ducts) and (spare_avail >= bank.spare_ducts_required),
            veto=True,
            message=(
                f"used={len(occupied)}/{total_ducts}, spare={spare_avail} "
                f"(req>={bank.spare_ducts_required}), dup={duplicate_ducts}"
            ),
        )
    )

    recheck_thermal = evaluate_duct_bank_temperatures(bank, occupied)
    recheck_rho120 = evaluate_duct_bank_temperatures(bank, occupied, rho_soil_override=120.0)

    for r in rows:
        cid = str(r["circuit_id"])
        c = spec_map[cid]
        n_sets = int(r["n_sets"])
        p_sz = str(r["phase_size"])
        min_sz = str(r["min_ampacity_phase_size"])
        egc_sz = str(r["egc_size"])
        ctype = str(r["conduit_type"])
        t_term = int(r["terminal_rating_c"])

        term_idx = 0 if t_term == 60 else 1
        indep_term_amp = AMPACITY_CU_310_16[p_sz][term_idx] * n_sets
        eff_amp = min(indep_term_amp, float(r["duct_derated_ampacity_total_a"]))
        g1_ok = (
            (t_term == 60 if (c.ocpd_a <= 100 and c.terminal_rating_c is None) else True)
            and (eff_amp <= indep_term_amp + 1e-6)
            and (eff_amp >= float(r["i_design_a"]) - 1e-6)
            and ocpd_rule_satisfied(eff_amp, c.ocpd_a)
            and (c.ocpd_a <= 800 or eff_amp >= float(c.ocpd_a))
        )
        checks.append(
            GateCheck(
                circuit_id=cid,
                gate="G1_TERMINAL_AND_800A_OCPD",
                passed=g1_ok,
                veto=True,
                message=(
                    f"eff={eff_amp:.1f}A, term({t_term}C)={indep_term_amp:.1f}A, "
                    f"I_des={r['i_design_a']}A, OCPD={c.ocpd_a}A"
                ),
            )
        )

        if r["assigned_ducts"]:
            pos_list = [(int(p[0]), int(p[1])) for p in r["assigned_ducts"]]
            indep_t = max(recheck_thermal[p]["t_cond_c"] for p in pos_list)
            indep_t120 = max(recheck_rho120[p]["t_cond_c"] for p in pos_list)
            indep_duct_amp = (
                min(recheck_thermal[p]["i_thermal_set_a"] for p in pos_list) * n_sets
            )
            rel_err = abs(
                indep_duct_amp - float(r["duct_derated_ampacity_total_a"])
            ) / max(1e-6, indep_duct_amp)
            g2_ok = (
                (indep_t <= 90.0)
                and (indep_duct_amp >= float(r["i_design_a"]))
                and (rel_err < 0.001)
            )
            checks.append(
                GateCheck(
                    circuit_id=cid,
                    gate="G2_NEHER_MCGRATH_THERMAL",
                    passed=g2_ok,
                    veto=True,
                    message=(
                        f"T_c={indep_t:.2f}C (<=90C), T_rho120={indep_t120:.2f}C, "
                        f"amp={indep_duct_amp:.1f}A, delta={rel_err * 100:.4f}%"
                    ),
                )
            )
            margin_note = "margin OK" if indep_t120 <= 90.0 else "exceeds 90C under dry soil"
            checks.append(
                GateCheck(
                    circuit_id=cid,
                    gate="G2B_RHO120_SENSITIVITY_ADVISORY",
                    passed=indep_t120 <= 90.0,
                    veto=False,
                    message=f"RHO=120 conductor temp={indep_t120:.2f}C ({margin_note})",
                )
            )

        _, indep_vd_pct, indep_exact_pct = calc_voltage_drop_dual(
            float(r["i_fla_a"]),
            c.length_m,
            n_sets,
            p_sz,
            ctype,
            c.pf,
            c.v_ll_v,
            c.phases,
            t_cond_c=min(75.0, float(r["conductor_temp_c"])),
        )
        vd_err = abs(indep_vd_pct - float(r["vd_pct"]))
        lra_ok = True
        lra_msg = ""
        if c.load_type == "motor" and c.lra_multiplier:
            _, indep_lra, _ = calc_voltage_drop_dual(
                float(r["i_fla_a"]) * c.lra_multiplier,
                c.length_m,
                n_sets,
                p_sz,
                ctype,
                c.lra_pf,
                c.v_ll_v,
                c.phases,
                t_cond_c=75.0,
            )
            lra_ok = indep_lra <= c.max_start_vd_pct
            lra_msg = f", LRA_VD={indep_lra:.2f}% (<={c.max_start_vd_pct}%)"
        g3_ok = (
            (indep_vd_pct <= c.max_vd_pct)
            and (indep_exact_pct <= c.max_vd_pct)
            and (vd_err < 0.01)
            and lra_ok
        )
        checks.append(
            GateCheck(
                circuit_id=cid,
                gate="G3_AC_VOLTAGE_DROP_AND_LRA",
                passed=g3_ok,
                veto=True,
                message=(
                    f"VD={indep_vd_pct:.3f}%, exact={indep_exact_pct:.3f}% "
                    f"(<={c.max_vd_pct}%), diff={vd_err:.4f}%{lra_msg}"
                ),
            )
        )

        base_egc = lookup_base_egc(c.ocpd_a)
        req_egc_kcmil = min(
            KCMIL_TABLE[p_sz],
            KCMIL_TABLE[base_egc] * max(1.0, KCMIL_TABLE[p_sz] / KCMIL_TABLE[min_sz]),
        )
        spec_str = str(r["spec_string"])
        egc_per_conduit_tagged = (
            f"1-#{egc_sz} EGC" in spec_str and f"{n_sets} Set(s)" in spec_str
        )
        g4_ok = (KCMIL_TABLE[egc_sz] >= req_egc_kcmil - 1e-6) and egc_per_conduit_tagged
        checks.append(
            GateCheck(
                circuit_id=cid,
                gate="G4_EGC_250_122B_AND_250_122F",
                passed=g4_ok,
                veto=True,
                message=(
                    f"EGC=#{egc_sz} ({KCMIL_TABLE[egc_sz]} kcmil >= "
                    f"req {req_egc_kcmil:.1f} kcmil), "
                    f"per-conduit={egc_per_conduit_tagged}"
                ),
            )
        )

        n_ph = 3 if c.phases == 3 else 2
        area = n_ph * CONDUCTOR_AREA_SQIN_XHHW2[p_sz] + CONDUCTOR_AREA_SQIN_XHHW2[egc_sz]
        if r["neutral_size"]:
            area += CONDUCTOR_AREA_SQIN_XHHW2[str(r["neutral_size"])]
        tkey = "RMC_Steel" if conduit_impedance_group(ctype) == "Steel" else "PVC_Sch40"
        trade_sz = str(r["conduit_trade_size"])
        indep_fill = (area / CONDUIT_TOTAL_AREA_SQIN[tkey][trade_sz]) * 100.0
        fill_err = abs(indep_fill - float(r["conduit_fill_pct"]))
        g5_ok = (indep_fill <= 40.0 + 1e-6) and (fill_err < 0.05)
        checks.append(
            GateCheck(
                circuit_id=cid,
                gate="G5_CONDUIT_FILL_40PCT",
                passed=g5_ok,
                veto=True,
                message=(
                    f"fill={indep_fill:.2f}% (<=40.0%), trade={trade_sz} {tkey}, "
                    f"diff={fill_err:.4f}%"
                ),
            )
        )

    veto_failures = [ck for ck in checks if ck.veto and not ck.passed]
    advisory_warnings = [ck for ck in checks if (not ck.veto) and not ck.passed]
    return {
        "veto_pass": len(veto_failures) == 0,
        "total_checks": len(checks),
        "veto_failure_count": len(veto_failures),
        "advisory_warning_count": len(advisory_warnings),
        "veto_failures": [ck.__dict__ for ck in veto_failures],
        "advisory_warnings": [ck.__dict__ for ck in advisory_warnings],
        "all_checks": [ck.__dict__ for ck in checks],
    }
