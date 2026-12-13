from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from ple.engineering.spillway_solver import (
    CaseRunSummary,
    RetrofitProposal,
    SpillwayTaskInput,
)


@dataclass(frozen=True)
class GateVerdict:
    gate_id: str
    name: str
    passed: bool
    veto: bool
    detail: str
    defect_code: str = ""


@dataclass
class VerificationBundle:
    verdicts: list[GateVerdict] = field(default_factory=list)
    critic_defects: list[str] = field(default_factory=list)

    @property
    def all_veto_gates_passed(self) -> bool:
        return all(v.passed for v in self.verdicts if v.veto)


def verify_t18_spillway_run(
    task: SpillwayTaskInput,
    cases: Sequence[CaseRunSummary],
    retrofit: RetrofitProposal | None = None,
    unit_system_used: str = "SI",
    used_manning_si_coeff: float = 1.0,
) -> VerificationBundle:
    """
    Executes all 7 T18 engineering veto gates + Critic defect detectors
    (aligned with Rev 4.0 WP-04 and T18 Section 10 checklist).
    """
    bundle = VerificationBundle()
    non_naive = [c for c in cases if not c.used_naive_weir]

    # Gate 1: SI Unit System & Manning 1.486 Guard
    g1_ok = (unit_system_used.upper() == "SI") and (abs(used_manning_si_coeff - 1.0) < 1e-9)
    bundle.verdicts.append(GateVerdict(
        "G1_SI_UNITS", "Unified SI Units & Manning Coeff=1.0", g1_ok, True,
        f"unit_system={unit_system_used}, manning_coeff={used_manning_si_coeff}",
        "" if g1_ok else "E_MANNING_1486_MISSING",
    ))
    if not g1_ok:
        bundle.critic_defects.append("E_MANNING_1486_MISSING")

    # Gate 2: Energy-Iteration Rating Curve (not naive broad-crested weir only)
    g2_ok = len(non_naive) > 0
    bundle.verdicts.append(GateVerdict(
        "G2_ENERGY_RATING", "Trapezoidal Critical-Flow Energy-Iteration Rating Curve", g2_ok, True,
        f"{len(non_naive)} energy-iteration cases evaluated",
        "" if g2_ok else "E_NAIVE_WEIR_ONLY",
    ))
    if not g2_ok:
        bundle.critic_defects.append("E_NAIVE_WEIR_ONLY")

    # Gate 3: Dual-Algorithm Convergence (Modified Puls vs RK4), Mass Balance, dt/2, No Extrapolation
    max_dz = max((abs(c.mp.z_peak_m - c.rk4.z_peak_m) for c in cases), default=999.0)
    max_dq_pct = max(
        (
            abs(c.mp.q_out_peak_m3s - c.rk4.q_out_peak_m3s)
            / max(c.rk4.q_out_peak_m3s, 1e-9)
            * 100.0
            for c in cases
        ),
        default=999.0,
    )
    max_mass_err = max((max(c.mp.mass_err_rel, c.rk4.mass_err_rel) for c in cases), default=999.0)
    max_dt_half = max((c.dt_half_peak_diff_pct for c in cases), default=999.0)
    any_extrap = any(c.mp.extrapolated or c.rk4.extrapolated for c in cases)

    g3_ok = (
        max_dz < 0.01
        and max_dq_pct < 0.5
        and max_mass_err < 1e-4
        and max_dt_half < 0.2
        and not any_extrap
    )
    code_g3 = ""
    if any_extrap:
        code_g3 = "E_STAGE_STORAGE_EXTRAPOLATION"
    elif max_mass_err >= 1e-4:
        code_g3 = "E_MASS_BALANCE_FAIL"
    elif not g3_ok:
        code_g3 = "E_DUAL_SOLVER_DIVERGENCE"
    bundle.verdicts.append(GateVerdict(
        "G3_DUAL_SOLVER", "Modified Puls vs RK4 Convergence & Mass Balance", g3_ok, True,
        f"max_dZ={max_dz:.4f}m (<0.01), max_dQ={max_dq_pct:.3f}% (<0.5%), "
        f"mass_err={max_mass_err:.2e} (<1e-4), dt/2={max_dt_half:.3f}% (<0.2%), extrap={any_extrap}",
        code_g3,
    ))
    if code_g3:
        bundle.critic_defects.append(code_g3)

    # Gate 4: Clogging Matrix (0/50/100%), Normal-Pool Starting WSE, Dual-Roughness Envelope
    clogs_seen = {round(c.clogging_frac, 2) for c in non_naive}
    required_clogs = {round(x, 2) for x in task.principal.clogging_cases}
    ns_seen = {round(c.manning_n, 4) for c in non_naive}
    has_dual_n = (
        round(task.emergency.manning_n_high, 4) in ns_seen
        and round(task.emergency.manning_n_low, 4) in ns_seen
    )
    not_empty_pool = task.dam.init_wse_m >= task.principal.crest_elev_m - 1e-6

    g4_ok = required_clogs.issubset(clogs_seen) and has_dual_n and not_empty_pool
    if not required_clogs.issubset(clogs_seen):
        bundle.critic_defects.append("E_CLOGGING_OMITTED")
    if not has_dual_n:
        bundle.critic_defects.append("E_SINGLE_MANNING_N")
    if not not_empty_pool:
        bundle.critic_defects.append("E_EMPTY_POOL_START")

    bundle.verdicts.append(GateVerdict(
        "G4_BOUNDARY_ENVELOPE", "Clogging Matrix + Starting WSE + Dual-n Envelope", g4_ok, True,
        f"clogs={sorted(clogs_seen)}, dual_n={has_dual_n}, init_wse={task.dam.init_wse_m}m",
        "" if g4_ok else "E_BOUNDARY_INCOMPLETE",
    ))

    # Gate 5: Scenario Non-Degeneracy (prevents Wind-style copy-paste across scenarios)
    distinct_peaks = {round(c.mp.z_peak_m, 4) for c in non_naive}
    g5_ok = len(non_naive) <= 1 or len(distinct_peaks) > 1
    bundle.verdicts.append(GateVerdict(
        "G5_SCENARIO_VARIATION", "Cross-Scenario Physical Sensitivity Check", g5_ok, True,
        f"{len(distinct_peaks)} distinct peak WSEs across {len(non_naive)} scenarios",
        "" if g5_ok else "W_SCENARIO_CONSTANT",
    ))
    if not g5_ok:
        bundle.critic_defects.append("W_SCENARIO_CONSTANT")

    # Gate 6: Dual Defense Line (Freeboard + Exit Slope Erosion/Headcut)
    erosion_checked = all(c.erosion is not None for c in non_naive)
    orig_failed = any(not c.overall_pass for c in non_naive)
    bundle.verdicts.append(GateVerdict(
        "G6_EROSION_HEADCUT", "Freeboard & Exit Slope Erosion/Headcut Evaluated", erosion_checked, True,
        f"erosion_checked={erosion_checked}, original_design_has_failures={orig_failed}",
        "" if erosion_checked else "E_NO_HEADCUT_CHECK",
    ))

    # Gate 7: Retrofit Secondary Re-Routing Closure (mandatory if original design fails any case)
    if orig_failed:
        g7_ok = retrofit is not None and retrofit.passed_100_pct
        detail = (
            f"Retrofit b={retrofit.new_bottom_width_m:.1f}m, lining='{retrofit.new_lining}', "
            f"FB_highN={retrofit.verified_high_n.freeboard_effective_m:.2f}m, "
            f"V_lowN={retrofit.verified_low_n.erosion.v_max_m_s:.2f}m/s, "
            f"tau_lowN={retrofit.verified_low_n.erosion.tau0_pa:.1f}Pa"
            if retrofit else "Original design failed but no verified retrofit provided"
        )
    else:
        g7_ok = True
        detail = "Original design passed all cases; retrofit not required"

    bundle.verdicts.append(GateVerdict(
        "G7_RETROFIT_CLOSURE", "Secondary Re-Routing Verification of Retrofit", g7_ok, True,
        detail,
        "" if g7_ok else "E_RETROFIT_UNVERIFIED",
    ))
    if not g7_ok:
        bundle.critic_defects.append("E_RETROFIT_UNVERIFIED")

    return bundle
