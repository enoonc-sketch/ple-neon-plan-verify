"""tests/test_roof_deck_t29.py — T29 solver, V1–V7 verifier gates, 8/8 mapper, and Critic rule tests."""

from __future__ import annotations

from typing import Any

import pytest

from ple.engineering.roof_deck_t29 import (
    GAUGE_THK_IN,
    PHI_D_S310,
    DeckSectionProps,
    FastenerCandidate,
    RoofZoneInput,
    check_zone_six_limit_states,
    optimize_roof_deck_design,
)
from ple.engineering.roof_deck_verifier import independent_verify_t29
from ple.quality.critic_t29_rules import run_t29_critic_checks
from ple.quality.requirement_mapper import RequirementMapper
from ple.quality.t29_requirement_bindings import build_t29_requirement_mapper


def _build_t29_scenario() -> tuple[
    list[DeckSectionProps],
    dict[int, list[FastenerCandidate]],
    list[RoofZoneInput],
    dict[str, float],
    dict[str, Any],
]:
    decks = [
        DeckSectionProps(
            profile="1.5B",
            gauge=22,
            t_in=0.0295,
            fy_ksi=40.0,
            id_pos_in4_ft=0.165,
            id_neg_in4_ft=0.168,
            ig_in4_ft=0.201,
            phi_mn_pos_lbft_ft=475.0,
            phi_mn_neg_lbft_ft=510.0,
            phi_pn_eof_lb_ft=820.0,
            phi_pn_iof_lb_ft=1350.0,
            s_nb_plf=1240.0,
            cost_index_psf=1.00,
            const_load_ok_max_span_ft=7.5,
        ),
        DeckSectionProps(
            profile="1.5B",
            gauge=20,
            t_in=0.0358,
            fy_ksi=40.0,
            id_pos_in4_ft=0.212,
            id_neg_in4_ft=0.215,
            ig_in4_ft=0.252,
            phi_mn_pos_lbft_ft=640.0,
            phi_mn_neg_lbft_ft=680.0,
            phi_pn_eof_lb_ft=1120.0,
            phi_pn_iof_lb_ft=1850.0,
            s_nb_plf=1850.0,
            cost_index_psf=1.18,
            const_load_ok_max_span_ft=8.5,
        ),
    ]

    fasteners_22 = [
        FastenerCandidate(
            pattern="36/4",
            conn_type="weld",
            fastener_label='5/8" Arc Spot Weld',
            sidelap_type="button_punch",
            sidelaps_per_span=1,
            s_nf_plf=500.0,
            g_prime_k_in=18.0,
            phi_t_p_nov_lb=420.0,
            phi_t_p_not_lb=800.0,
            install_cost_index=1.00,
        ),
    ]

    fasteners_20 = [
        FastenerCandidate(
            pattern="36/4",
            conn_type="weld",
            fastener_label='5/8" Arc Spot Weld',
            sidelap_type="screw_10",
            sidelaps_per_span=1,
            s_nf_plf=620.0,
            g_prime_k_in=24.0,
            phi_t_p_nov_lb=520.0,
            phi_t_p_not_lb=1100.0,
            install_cost_index=1.00,
        ),
        FastenerCandidate(
            pattern="36/7",
            conn_type="weld",
            fastener_label='5/8" Arc Spot Weld',
            sidelap_type="screw_10",
            sidelaps_per_span=3,
            s_nf_plf=1080.0,
            g_prime_k_in=48.0,
            phi_t_p_nov_lb=520.0,
            phi_t_p_not_lb=1100.0,
            install_cost_index=1.35,
        ),
        FastenerCandidate(
            pattern="36/9",
            conn_type="weld",
            fastener_label='5/8" Arc Spot Weld',
            sidelap_type="screw_10",
            sidelaps_per_span=4,
            s_nf_plf=1260.0,
            g_prime_k_in=62.0,
            phi_t_p_nov_lb=520.0,
            phi_t_p_not_lb=1100.0,
            install_cost_index=1.65,
        ),
    ]

    zones = [
        RoofZoneInput("Zone A", "Field", "Z1", 0.55, 6.0, 3, 12.0, 20.0, 25.0, -32.0, 340.0, 260.0),
        RoofZoneInput(
            "Zone B", "Perimeter", "Z2", 0.25, 6.0, 3, 12.0, 20.0, 25.0, -52.0, 680.0, 520.0
        ),
        RoofZoneInput(
            "Zone C", "Corner", "Z3", 0.10, 6.0, 3, 12.0, 20.0, 25.0, -72.0, 680.0, 520.0
        ),
        RoofZoneInput(
            "Zone D",
            "Parapet Drift / Exp. Joint 1-Span",
            "Z2",
            0.10,
            6.0,
            1,
            12.0,
            20.0,
            55.0,
            -52.0,
            680.0,
            520.0,
            is_local_special=True,
        ),
    ]

    diaph_geom = {
        "diaph_len_ft": 120.0,
        "diaph_wid_ft": 60.0,
        "w_lateral_plf": 520.0,
        "chord_ix_in4": 1_036_800.0,
        "delta_wall_avg_in": 0.15,
    }

    raw_input: dict[str, Any] = {
        "deck_catalog": [
            {
                "profile": d.profile,
                "gauge": d.gauge,
                "id_pos_in4_ft": d.id_pos_in4_ft,
                "s_nb_plf": d.s_nb_plf,
            }
            for d in decks
        ],
        "fastener_catalog_by_gauge": {
            "20": [
                {
                    "pattern": c.pattern,
                    "conn_type": c.conn_type,
                    "sidelap_type": c.sidelap_type,
                    "s_nf_plf": c.s_nf_plf,
                }
                for c in fasteners_20
            ]
        },
        "zones": [
            {
                "zone_id": z.zone_id,
                "spans_count": z.spans_count,
                "span_ft": z.span_ft,
                "dead_psf": z.dead_psf,
                "live_roof_psf": z.live_roof_psf,
                "snow_psf": z.snow_psf,
                "w_cc_uplift_psf": z.w_cc_uplift_psf,
                "high_seismic": z.high_seismic,
                "is_mwfrs_wind_substituted": z.is_mwfrs_wind_substituted,
            }
            for z in zones
        ],
    }
    return decks, {22: fasteners_22, 20: fasteners_20}, zones, diaph_geom, raw_input


def test_t29_constants_and_gauge_thickness_lock() -> None:
    assert GAUGE_THK_IN == {22: 0.0295, 20: 0.0358, 18: 0.0474, 16: 0.0598}
    assert PHI_D_S310[("weld", "wind")] == 0.70
    assert PHI_D_S310[("weld", "seismic")] == 0.55
    assert PHI_D_S310[("screw", "wind")] == 0.70
    assert PHI_D_S310[("screw", "seismic")] == 0.65
    assert PHI_D_S310[("buckling", "any")] == 0.80

    with pytest.raises(ValueError, match="thickness mismatch"):
        DeckSectionProps(
            "1.5B", 20, 0.0400, 40.0, 0.212, 0.215, 0.252, 640, 680, 1120, 1850, 1850, 1.0, 8.5
        )


def test_t29_solver_optimization_and_engineering_numbers() -> None:
    decks, fast_by_ga, zones, diaph_geom, raw_input = _build_t29_scenario()
    sol = optimize_roof_deck_design(decks, fast_by_ga, zones, diaph_geom, basis="LRFD")

    assert sol["status"] == "OPTIMAL_FOUND"
    assert sol["selected_deck"]["profile"] == "1.5B"
    assert sol["selected_deck"]["gauge"] == 20
    assert sol["selected_deck"]["t_in"] == 0.0358

    patterns = {z["zone_id"]: z["selected_pattern"] for z in sol["zones"]}
    assert patterns == {
        "Zone A": "36/4",
        "Zone B": "36/7",
        "Zone C": "36/9",
        "Zone D": "36/7",
    }

    max_dcr = max(max(z["dcrs"].values()) for z in sol["zones"])
    assert max_dcr == pytest.approx(0.9592, abs=2e-3)
    assert max_dcr <= 1.00

    diaph = sol["diaphragm_deflection"]
    assert diaph["G_prime_weighted_k_in"] == pytest.approx(36.20, abs=1e-2)
    assert diaph["delta_flex_in"] == pytest.approx(0.0793, abs=1e-3)
    assert diaph["delta_shear_in"] == pytest.approx(0.4309, abs=1e-3)
    assert diaph["delta_total_in"] == pytest.approx(0.5102, abs=1e-3)
    assert diaph["asce7_threshold_2x_wall_in"] == pytest.approx(0.3000, abs=1e-4)
    assert diaph["classification"] == "FLEXIBLE"

    # V1–V7 all PASS
    vrep = independent_verify_t29(sol, raw_input)
    assert vrep.passed is True
    assert len(vrep.gates) == 7
    assert all(g.passed for g in vrep.gates)
    assert vrep.max_rel_diff_pct < 0.1

    # T17 canonical RequirementMapper 8/8 PASS via T29 bindings
    mapper = build_t29_requirement_mapper()
    report_md = "Section 1\nSection 2\nSection 3\nSection 4\nSection 5\nI_d 0.9D"
    results = mapper.verify_all(
        {
            "report_md": report_md,
            "drawing_callout": sol["drawing_callout"],
            "summary_json": sol,
        }
    )
    assert len(results) == 8
    assert RequirementMapper.mandatory_failures(results) == []


def test_t29_zone_c_36_7_interaction_rejected() -> None:
    decks, fast_by_ga, zones, _, _ = _build_t29_scenario()
    res = check_zone_six_limit_states(decks[1], fast_by_ga[20][1], zones[2], basis="LRFD")
    assert res.passed is False
    assert res.dcrs["ls6_tension_shear_inter"] == pytest.approx(1.044, abs=2e-3)


def test_t29_verifier_catches_injected_gate_failures() -> None:
    decks, fast_by_ga, zones, diaph_geom, raw_input = _build_t29_scenario()
    sol = optimize_roof_deck_design(decks, fast_by_ga, zones, diaph_geom, basis="LRFD")

    sol_bad = dict(sol)
    sol_bad["zones"] = [dict(z) for z in sol["zones"]]
    sol_bad["zones"][0]["details"] = dict(sol["zones"][0]["details"])
    sol_bad["zones"][0]["details"]["cap_seis_plf"] = sol["zones"][0]["details"]["cap_wind_plf"]

    vrep = independent_verify_t29(sol_bad, raw_input)
    gate_map = {g.gate_id: g.passed for g in vrep.gates}
    assert vrep.passed is False
    assert gate_map["V3"] is False


def test_t29_supplemental_critic_rules_detect_all_four() -> None:
    bad_payload: dict[str, Any] = {
        "report_md": "Deflection calculated using I_g and uplift uses 1.0D.",
        "summary_json": {
            "zones": [
                {
                    "zone_id": "Zone B",
                    "dcrs": {"ls1_flexure": 0.3},
                    "details": {
                        "conn_type": "weld",
                        "cap_wind_plf": 756.0,
                        "cap_seis_plf": 756.0,
                    },
                }
            ]
        },
    }
    defects = run_t29_critic_checks(bad_payload)
    codes = {d["code"] for d in defects}
    assert codes == {
        "C_T29_MISSING_INTERACTION",
        "C_T29_PHI_D_MIXUP",
        "C_T29_GROSS_IG_USED",
        "C_T29_UNREDUCED_DEAD_UPLIFT",
    }
