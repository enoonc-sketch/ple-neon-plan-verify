from __future__ import annotations

import inspect

import pytest

from ple.quality.t14_settlement_verifier import (
    check_v1_no_natural_log,
    check_v2_boussinesq_shallow_and_monotonic,
    check_v3_net_pressure_unloading,
    check_v4_buoyant_unit_weight,
    check_v5_cc_vs_modified_ratio,
    check_v6_sublayer_regimes_and_thickness,
    check_v7_mesh_convergence,
    check_v8_independent_dual_script,
    run_all_t14_gates,
)
from ple.solvers import t14_clay_settlement_verifier as solver
from ple.solvers.t14_clay_settlement_verifier import (
    FootingSpec,
    SettlementConfig,
    SoilLayer,
    boussinesq_center_I,
    boussinesq_rect_corner_I,
    build_t14_neon_dag,
    effective_vertical_stress_kpa,
    resolve_q_net,
    solve_footing_settlement,
)


def _canonical_t14_config() -> SettlementConfig:
    return SettlementConfig(
        footing=FootingSpec(
            B_m=3.0,
            L_m=3.0,
            Df_m=1.5,
            rigid=True,
            p_sustained_kn=1800.0,
            q_gross_kpa=200.0,
            q_net_kpa=None,
        ),
        gwt_depth_m=1.5,
        layers=(
            SoilLayer("Sand Fill", 0.0, 1.5, 18.5, 19.5, False),
            SoilLayer(
                name="Soft-Med Clay",
                z_top_m=1.5,
                z_bot_m=9.5,
                gamma_kpa_m=17.5,
                gamma_sat_kpa_m=18.2,
                compressible=True,
                e0=0.92,
                cc=0.30,
                cr=0.05,
                is_modified_ratio=False,
                ocr_mode="constant_sigma_p",
                sigma_p_kpa=85.0,
                cv_m2_yr=1.8,
                drainage="double",
                eu_kpa=12000.0,
                nu_u=0.5,
            ),
        ),
        max_total_mm=25.4,
        stress_method="Boussinesq_center",
    )


def test_v1_log10_only_and_catches_ln_defect() -> None:
    ok_gate = check_v1_no_natural_log(inspect.getsource(solver))
    assert ok_gate.passed is True
    bad_gate = check_v1_no_natural_log("import math\nx = math.log(2.0)\n")
    assert bad_gate.passed is False


def test_v2_boussinesq_shallow_limit_and_monotonic_decay() -> None:
    assert abs(4.0 * boussinesq_rect_corner_I(100.0, 100.0) - 1.0) < 1e-4
    # Shallow depths (z_b < 0.965 m for 3x3 footing) exercise arctan + pi branch
    assert boussinesq_center_I(3.0, 3.0, 0.25) > 0.99
    assert boussinesq_center_I(3.0, 3.0, 0.75) > 0.92
    gate = check_v2_boussinesq_shallow_and_monotonic()
    assert gate.passed is True


def test_v3_and_v4_qnet_unloading_and_buoyant_weight() -> None:
    cfg = _canonical_t14_config()
    q_gross, sigma_base, q_net = resolve_q_net(cfg)
    assert q_gross == pytest.approx(200.0)
    assert sigma_base == pytest.approx(27.75)
    assert q_net == pytest.approx(172.25)

    # Buoyant unit weight below GWT=1.5m: gamma_sat(18.2) - gamma_w(9.81) = 8.39 kN/m^3
    s_top = effective_vertical_stress_kpa(2.0, cfg.layers, cfg.gwt_depth_m)
    s_bot = effective_vertical_stress_kpa(3.0, cfg.layers, cfg.gwt_depth_m)
    assert (s_bot - s_top) == pytest.approx(8.39, abs=1e-6)

    res = solve_footing_settlement(cfg, dz_m=0.25)
    assert check_v3_net_pressure_unloading(cfg, res).passed is True
    assert check_v4_buoyant_unit_weight(cfg).passed is True
    assert check_v5_cc_vs_modified_ratio(cfg).passed is True


def test_v6_sublayer_oc2_nc_classification_and_settlement_totals() -> None:
    cfg = _canonical_t14_config()
    res = solve_footing_settlement(cfg, dz_m=0.25)
    assert check_v6_sublayer_regimes_and_thickness(cfg, res).passed is True
    regimes = {row.regime for row in res.sublayers}
    assert regimes == {"OC2", "NC"}
    assert res.sc_1d_flex_mm == pytest.approx(209.613, abs=0.01)
    assert res.sc_design_mm == pytest.approx(167.690, abs=0.01)
    assert res.se_mm == pytest.approx(20.559, abs=0.01)
    assert res.ss_mm == pytest.approx(0.0)
    assert res.s_total_mm == pytest.approx(188.250, abs=0.01)
    assert res.verdict == "FAIL"
    assert res.margin_mm < 0.0
    assert len(res.remediation) >= 3


def test_timerate_t50_t90_and_mesh_convergence_and_dual_script() -> None:
    cfg = _canonical_t14_config()
    res = solve_footing_settlement(cfg, dz_m=0.25)
    assert res.time_rate["t_50_yr"] == pytest.approx(1.749, abs=0.005)
    assert res.time_rate["t_90_yr"] == pytest.approx(7.539, abs=0.005)
    assert res.convergence["converged_lt_0_2_pct"] is True
    assert check_v7_mesh_convergence(res).passed is True
    assert check_v8_independent_dual_script(cfg, res).passed is True


def test_v9_full_gate_suite_and_missing_section5_rejection() -> None:
    cfg = _canonical_t14_config()
    res = solve_footing_settlement(cfg, dz_m=0.25)
    full_report = (
        "# Settlement Memo\nSection 1: Verdict FAIL\nSection 2: Profile\n"
        "Section 3: Sublayer Table\nSection 4: Time-Rate\nSection 5: Remediation\n"
    )
    ok_bundle = run_all_t14_gates(cfg, res, full_report)
    assert ok_bundle["all_passed"] is True
    assert ok_bundle["mandatory_failures"] == []

    incomplete_report = (
        "# Settlement Memo\nSection 1: Verdict FAIL\nSection 2: Profile\n"
        "Section 3: Sublayer Table\nSection 4: Time-Rate\n"
    )
    bad_bundle = run_all_t14_gates(cfg, res, incomplete_report)
    assert bad_bundle["all_passed"] is False
    assert [f.req_id for f in bad_bundle["mandatory_failures"]] == ["T14-R3-REPORT-SECTIONS"]


def test_t14_neon_dag_builds_acyclic_six_stage_pipeline() -> None:
    dag = build_t14_neon_dag()
    order = dag.validate_acyclic()
    assert order[0] == "W1_DISCOVER"
    assert order[-1] == "W6_REPORT"
    assert len(order) == 6
