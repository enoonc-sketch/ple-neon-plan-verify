from __future__ import annotations

from dataclasses import replace

import pytest

from ple.engineering.spillway_solver import (
    DamSpec,
    EmergencySpillwaySpec,
    InflowHydrograph,
    PrincipalSpillwaySpec,
    SpillwayTaskInput,
    build_rating_curve,
    check_exit_erosion,
    optimize_and_verify_retrofit,
    run_single_case,
    villemonte_submergence_factor,
)
from ple.quality.spillway_verifier import verify_t18_spillway_run


def _build_t18_sample_task() -> SpillwayTaskInput:
    """Build deterministic T18 test fixture matching the T18 schema structure."""
    dt_s = 60.0  # 1 min
    t_list = [i * dt_s for i in range(241)]  # 4 hours
    # Triangular/SCS-like synthetic flood peaking at 32.0 m^3/s at t=1.5h
    q_list: list[float] = []
    t_peak = 5400.0
    t_end = 14400.0
    q_peak = 32.0
    for t in t_list:
        if t <= t_peak:
            q_list.append(q_peak * (t / t_peak))
        else:
            q_list.append(max(0.0, q_peak * (1.0 - (t - t_peak) / (t_end - t_peak))))

    return SpillwayTaskInput(
        dam=DamSpec(
            hazard_class="Significant",
            top_elev_m=110.0,
            min_freeboard_m=0.60,
            init_wse_m=107.0,
            tailwater_elev_m=106.0,
        ),
        stage_storage=(
            (105.0, 12000.0),
            (107.0, 28000.0),
            (108.5, 45000.0),
            (110.0, 68000.0),
        ),
        principal=PrincipalSpillwaySpec(
            crest_elev_m=107.0,
            kind="riser_pipe",
            dia_m=0.90,
            clogging_cases=(0.0, 0.5, 1.0),
        ),
        emergency=EmergencySpillwaySpec(
            crest_elev_m=108.2,
            bottom_width_m=12.0,
            side_slope_z=3.0,
            control_len_m=10.0,
            exit_slope=0.08,
            manning_n_nominal=0.035,
            manning_n_high=0.048,
            manning_n_low=0.028,
            lining="Bermuda Grass",
            v_allow_m_s=1.83,
            tau_allow_pa=100.0,
        ),
        inflow=InflowHydrograph(t_s=tuple(t_list), q_m3s=tuple(q_list)),
    )


def test_rating_curve_energy_iteration_and_villemonte() -> None:
    task = _build_t18_sample_task()
    rows_high = build_rating_curve([108.5, 109.0, 109.5], task.emergency, task.emergency.manning_n_high)
    rows_low = build_rating_curve([108.5, 109.0, 109.5], task.emergency, task.emergency.manning_n_low)
    for rh, rl in zip(rows_high, rows_low, strict=True):
        assert rh.q_energy_m3s > 0.0
        assert rl.q_energy_m3s > rh.q_energy_m3s  # Lower n yields higher discharge

    # Villemonte submergence check
    assert villemonte_submergence_factor(1.0, 0.0) == pytest.approx(1.0)
    sub_half = villemonte_submergence_factor(1.0, 0.5)
    assert 0.5 < sub_half < 1.0
    assert villemonte_submergence_factor(1.0, 1.0) == 0.0


def test_dual_routing_convergence_erosion_and_retrofit_g1_to_g7_pass() -> None:
    task = _build_t18_sample_task()
    cases = [
        run_single_case(task, "Case_0", "Naive baseline", 0.0, 0.035, use_naive_weir=True),
        run_single_case(task, "Case_1", "Corrected 0% clog n_high", 0.0, 0.048),
        run_single_case(task, "Case_2a", "50% clog n_high", 0.5, 0.048),
        run_single_case(task, "Case_2b", "100% clog n_high", 1.0, 0.048),
        run_single_case(task, "Case_2c", "100% clog n_low", 1.0, 0.028),
    ]
    # Verify dual-roughness paradox: n_high gives higher Z_peak; n_low gives higher exit V_max
    c_high = cases[3]
    c_low = cases[4]
    assert c_high.mp.z_peak_m > c_low.mp.z_peak_m
    assert c_low.erosion.v_max_m_s > c_high.erosion.v_max_m_s

    retrofit = optimize_and_verify_retrofit(task, governing_clogging=1.0)
    assert retrofit.passed_100_pct is True
    assert retrofit.verified_high_n.freeboard_effective_m >= task.dam.min_freeboard_m

    bundle = verify_t18_spillway_run(task, cases, retrofit=retrofit)
    assert bundle.all_veto_gates_passed is True
    assert bundle.critic_defects == []
    assert len(bundle.verdicts) == 7


def test_exit_erosion_headcut_and_riprap_sizing() -> None:
    task = _build_t18_sample_task()
    er = check_exit_erosion(25.0, task.emergency, task.emergency.manning_n_low, duration_hr=1.5)
    assert er.v_max_m_s > task.emergency.v_allow_m_s
    assert er.tau0_pa > task.emergency.tau_allow_pa
    assert er.headcut_risk == "HIGH_BREACH_RISK"
    assert er.riprap_d50_m > 0.20
    assert er.riprap_thickness_m >= 2.0 * er.riprap_d50_m


def test_verifier_critic_catches_all_injected_defects() -> None:
    task = _build_t18_sample_task()
    # 1. Naive weir only + wrong Manning coeff + missing clogging/dual-n + unverified retrofit
    naive_only = [run_single_case(task, "Bad_0", "Naive only", 0.0, 0.035, use_naive_weir=True)]
    b1 = verify_t18_spillway_run(
        task, naive_only, retrofit=None, unit_system_used="IMPERIAL", used_manning_si_coeff=1.486
    )
    assert b1.all_veto_gates_passed is False
    assert "E_MANNING_1486_MISSING" in b1.critic_defects
    assert "E_NAIVE_WEIR_ONLY" in b1.critic_defects
    assert "E_CLOGGING_OMITTED" in b1.critic_defects
    assert "E_SINGLE_MANNING_N" in b1.critic_defects

    # 2. Empty pool start + constant scenario copy-paste + unverified retrofit
    empty_pool_task = replace(task, dam=replace(task.dam, init_wse_m=105.5))
    c1 = run_single_case(empty_pool_task, "Dup_1", "100% clog n_high", 1.0, 0.048)
    c2 = replace(c1, case_id="Dup_2")  # Identical peak WSE simulates copy-paste across scenarios
    b2 = verify_t18_spillway_run(empty_pool_task, [c1, c2], retrofit=None)
    assert "E_EMPTY_POOL_START" in b2.critic_defects
    assert "W_SCENARIO_CONSTANT" in b2.critic_defects
    assert "E_RETROFIT_UNVERIFIED" in b2.critic_defects


def test_shared_critic_52_samples_precision_recall_one() -> None:
    from ple.quality.critic import build_default_critic, measure_precision_recall

    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.fp == 0
    assert report.fn == 0
    assert report.mismatches == ()
