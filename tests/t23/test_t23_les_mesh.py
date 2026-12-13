from __future__ import annotations

from typing import Any

import pytest

from ple.engineering.les_mesh_solver import (
    calc_d_star,
    compute_asme_gci,
    solve_t23_les_mesh,
    verify_d_star_unit_benchmark,
)
from ple.quality.t23_verifier_and_protocol import verify_t23_deliverables


def _sample_t23_payload() -> dict[str, Any]:
    return {
        "ambient": {
            "rho_kg_m3": 1.204,
            "cp_kj_kg_k": 1.005,
            "t_inf_k": 293.15,
            "g_m_s2": 9.81,
        },
        "fires": [
            {"stage": "Detection_Actuation", "q_kw": 350.0, "area_m2": 0.50},
            {"stage": "Design_Peak", "q_kw": 2500.0, "area_m2": 2.25},
        ],
        "geometry": {
            "domain_m": [24.0, 16.0, 6.0],
            "ceiling_h_m": 6.0,
            "critical_openings": [
                {"name": "Exhaust Vent", "min_dim_m": 0.60},
                {"name": "Doorway", "min_dim_m": 0.90},
                {"name": "Aisle", "min_dim_m": 1.20},
            ],
        },
        "candidate_dx_m": [0.40, 0.25, 0.20, 0.15, 0.10, 0.05],
        "gci_data": {
            "h": [0.10, 0.20, 0.40],
            "aset_s": [312.0, 318.5, 342.0],
            "t_peak_c": [485.0, 476.0, 440.0],
        },
    }


def test_d_star_1000kw_dual_benchmark_and_kw_w_mismatch_guard() -> None:
    d_bench = verify_d_star_unit_benchmark()
    assert abs(d_bench - 0.95877) < 0.0005
    assert 0.955 <= d_bench <= 0.965

    # Intercept cp passed in J/(kg*K) (~1005) instead of kJ/(kg*K) (~1.005)
    with pytest.raises(ValueError, match="looks like J/\\(kg\\*K\\)"):
        calc_d_star(1000.0, cp_kj=1005.0)

    # Confirm 15.85x dimensional blow-up if Q were mistakenly in W with cp in kJ/(kg*K)
    d_wrong = calc_d_star(1_000_000.0, cp_kj=1.005)
    assert d_wrong / d_bench == pytest.approx(1000.0**0.4, rel=1e-4)  # ~15.8489x


def test_four_dimensional_scan_dx010_and_dx015_prime_trap() -> None:
    sol = solve_t23_les_mesh(_sample_t23_payload())
    by_dx = {row["dx_m"]: row for row in sol["scan_matrix"]}

    row_010 = by_dx[0.10]
    assert row_010["fire_stages"]["Detection_Actuation"]["d_star_over_dx"] == 6.30
    assert row_010["fire_stages"]["Design_Peak"]["d_star_over_dx"] == 13.83
    assert row_010["min_opening_cells"] == 6.0
    assert row_010["max_abs_snap_error_pct"] == 0.0
    assert row_010["ceiling_jet_layers_min"] == 3.0
    assert row_010["ram_est_gb_uniform"] == pytest.approx(2.9952, abs=1e-4)

    row_015 = by_dx[0.15]
    assert row_015["ijk_uniform"] == [160, 107, 40]
    assert row_015["fft_friendly"] is False
    assert 107 in row_015["max_prime_factors"]


def test_asme_gci_dual_metrics_monotonic_and_two_grid_fs() -> None:
    sol = solve_t23_les_mesh(_sample_t23_payload())
    aset = sol["gci_results"]["aset_s"]
    assert aset["convergence_type"] == "Monotonic"
    assert aset["fs"] == 1.25
    assert aset["rc"] == pytest.approx(0.2766, abs=1e-4)
    assert aset["apparent_order_p"] == pytest.approx(1.85415, abs=1e-4)
    assert aset["phi_ext21"] == pytest.approx(309.515, abs=1e-2)
    assert aset["gci21_pct"] == pytest.approx(0.9957, abs=1e-3)
    assert aset["asymptotic_ratio"] == pytest.approx(0.9796, abs=1e-4)
    assert aset["in_asymptotic_range"] is True

    tpeak = sol["gci_results"]["t_peak_c"]
    assert tpeak["convergence_type"] == "Monotonic"
    assert tpeak["rc"] == pytest.approx(0.2500, abs=1e-4)
    assert tpeak["apparent_order_p"] == pytest.approx(2.0000, abs=1e-4)
    assert tpeak["phi_ext21"] == pytest.approx(488.00, abs=1e-2)
    assert tpeak["gci21_pct"] == pytest.approx(0.7732, abs=1e-3)
    assert tpeak["asymptotic_ratio"] == pytest.approx(1.0189, abs=1e-4)
    assert tpeak["in_asymptotic_range"] is True

    two_grid = compute_asme_gci([0.10, 0.20], [312.0, 318.5])
    assert two_grid["fs"] == 3.0


def test_multimesh_nested_624k_cells_ram_and_volume_conservation() -> None:
    sol = solve_t23_les_mesh(_sample_t23_payload())
    mm = sol["multimesh"]
    assert sol["recommended_dx_fine_m"] == 0.10
    assert sol["recommended_dx_coarse_m"] == 0.20
    assert mm["nesting_ratio"] == "1:2"
    assert len(mm["blocks"]) == 5
    assert mm["n_total"] == 624_000
    assert mm["ram_est_gb"] == pytest.approx(0.8112, abs=1e-4)
    assert mm["ram_compliant"] is True
    assert mm["all_fft_friendly"] is True
    assert mm["ar_compliant"] is True
    assert mm["domain_volume_conserved"] is True


def test_t23_verifier_all_five_gates_pass() -> None:
    payload = _sample_t23_payload()
    sol = solve_t23_les_mesh(payload)
    sec4 = "Section 4 — Recommended Multi-Mesh Architecture & Computational Feasibility"
    ctx = {
        "input_payload": payload,
        "solution": sol,
        "report_sections": {
            "Section 1 — Executive Mesh Recommendation": "populated",
            "Section 2 — Multi-Scale Physical Resolution Analysis": "populated",
            "Section 3 — Grid Independence & ASME V&V 20 GCI Assessment": "populated",
            sec4: "populated",
            "Section 5 — Limitations & Peer-Review Sign-Off": "populated",
        },
    }
    results, failures = verify_t23_deliverables(ctx)
    assert len(results) == 5
    assert all(r.passed for r in results)
    assert failures == []
