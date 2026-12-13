"""Tests for T26 G1-G4 quantitative veto gates and 6 pitfall assertions."""

from __future__ import annotations

from typing import Any

from ple.engineering.change_control_verifier import (
    audit_cross_package_icd,
    check_comment_coverage,
    propagate_impact_graph,
    run_t26_verification_gates,
    verify_revised_calcs,
)


def test_g1_coverage_pass_and_anti_deferral_interception() -> None:
    responses: list[dict[str, Any]] = [
        {
            "id": "STR-01",
            "disposition": "Accepted & Revised",
            "delta_tag": "Addendum 1 / Delta 1",
            "response_text": "Increased anchor rods to 4-1.25in F1554 Gr.55.",
        },
        {
            "id": "STR-04",
            "disposition": "Clarification — No Change Required",
            "evidence_refs": ["S-201", "ASCE 7-22 Sec 2.3.6"],
            "response_text": "Verified controlling load combination per ASCE 7.",
        },
    ]
    res = check_comment_coverage(["STR-01", "STR-04"], responses)
    assert res.passed is True
    assert res.metrics["coverage_ratio"] == 1.0

    bad: list[dict[str, Any]] = [
        {
            "id": "STR-08",
            "disposition": "Accepted & Revised",
            "delta_tag": "Addendum 1 / Delta 1",
            "response_text": "Embed projection to be verified by contractor on shop drawings.",
        }
    ]
    res_bad = check_comment_coverage(["STR-08"], bad)
    assert res_bad.passed is False
    assert any(d.code == "ERR_FORBIDDEN_DEFERRAL" for d in res_bad.veto_defects)


def test_g2_impact_propagation_closure_and_four_way_delta_indexing() -> None:
    comments: list[dict[str, Any]] = [
        {
            "id": "STR-01",
            "disposition": "Accepted & Revised",
            "seed_nodes": ["S-201/B-4"],
        }
    ]
    edges = [
        ("S-201/B-4", "S-105/AR-2"),
        ("S-105/AR-2", "Div_03/Sec_033000"),
    ]
    four_way = {"plan": True, "schedule": True, "detail": True, "spec": True}
    incomplete_logs: dict[str, list[dict[str, Any]]] = {
        "BP-2": [
            {
                "node_id": "S-201/B-4",
                "sheet": "S-201",
                "grid": "B-4",
                "delta_tag": "D1",
                "four_way_check": four_way,
            }
        ],
        "BP-1": [
            {
                "node_id": "S-105/AR-2",
                "sheet": "S-105",
                "grid": "B-4",
                "delta_tag": "D1",
                "four_way_check": four_way,
            }
        ],
    }
    fail_res = propagate_impact_graph(comments, edges, incomplete_logs)
    assert fail_res.passed is False
    assert any(d.code == "ERR_MISSED_CASCADED_NODE" for d in fail_res.veto_defects)

    complete_logs: dict[str, list[dict[str, Any]]] = {
        "BP-2": incomplete_logs["BP-2"],
        "BP-1": [
            *incomplete_logs["BP-1"],
            {
                "node_id": "Div_03/Sec_033000",
                "sheet": "Div 03",
                "grid": "B-4",
                "delta_tag": "D1",
                "four_way_check": four_way,
            },
        ],
    }
    pass_res = propagate_impact_graph(comments, edges, complete_logs)
    assert pass_res.passed is True


def test_g3_icd_elevation_anchor_reaction_material_and_poured_foundation() -> None:
    good_ifaces: list[dict[str, Any]] = [
        {
            "grid": "B-4",
            "toc_elev_m": -0.325,
            "grout_mm": 50.0,
            "bob_elev_m": -0.275,
            "anchor_spec_bp1": "4-1.25in F1554 Gr.55, 16x16in, 600mm embed",
            "anchor_spec_bp2": "4-1.25in F1554 Gr.55, 16x16in, 600mm embed",
            "max_uplift_kn_bp1": 420.0,
            "max_uplift_kn_bp2": 420.0,
        },
        {
            "grid": "D-2",
            "toc_elev_m": -0.350,
            "grout_mm": 50.0,
            "bob_elev_m": -0.300,
            "anchor_spec_bp1": "4-1.00in F1554 Gr.55",
            "anchor_spec_bp2": "4-1.00in F1554 Gr.55",
            "foundation_already_poured": True,
            "retrofit_scheme": "Post-installed epoxy anchors + RC pedestal collar",
        },
    ]
    materials: list[dict[str, Any]] = [
        {
            "material_id": "Footing Concrete",
            "notes": "5000 psi",
            "specs": "5000 psi",
            "schedules": "5000 psi",
            "calcs": "5000 psi",
        }
    ]
    assert audit_cross_package_icd(good_ifaces, materials).passed is True

    bad_ifaces: list[dict[str, Any]] = [
        {
            "grid": "B-4",
            "toc_elev_m": -0.350,
            "grout_mm": 50.0,
            "bob_elev_m": -0.275,
            "anchor_spec_bp1": "4-1.25in F1554 Gr.55",
            "anchor_spec_bp2": "4-1.00in F1554 Gr.36",
            "max_uplift_kn_bp1": 400.0,
            "max_uplift_kn_bp2": 420.0,
            "foundation_already_poured": True,
            "retrofit_scheme": "",
        }
    ]
    bad_res = audit_cross_package_icd(bad_ifaces)
    codes = {d.code for d in bad_res.veto_defects}
    assert "ERR_ELEVATION_MISMATCH" in codes
    assert "ERR_ANCHOR_SPEC_MISMATCH" in codes
    assert "ERR_REACTION_MISMATCH" in codes
    assert "ERR_POURED_FOUNDATION_NO_RETROFIT" in codes


def test_g4_calcs_aci318_cracked_concrete_sdc_interaction_and_aisc_dg1() -> None:
    valid_calcs: list[dict[str, Any]] = [
        {
            "calc_id": "STR-01-ANCHOR",
            "element_type": "anchor_group",
            "dcr_post": 0.84,
            "cracked_concrete": True,
            "seismic_design_category": "D",
            "seismic_ductility_or_omega0_checked": True,
            "n_ua_kn": 420.0,
            "phi_nn_kn": 560.0,
            "v_ua_kn": 120.0,
            "phi_vn_kn": 320.0,
        },
        {
            "calc_id": "STR-02-BP",
            "element_type": "base_plate",
            "dcr_post": 0.78,
            "oversized_holes": True,
            "plate_washer_weld_checked": True,
        },
    ]
    assert verify_revised_calcs(valid_calcs).passed is True

    bad_calcs: list[dict[str, Any]] = [
        {
            "calc_id": "STR-07-BAD",
            "element_type": "anchor_group",
            "dcr_post": 0.90,
            "cracked_concrete": False,
            "seismic_design_category": "D",
            "seismic_ductility_or_omega0_checked": False,
            "n_ua_kn": 480.0,
            "phi_nn_kn": 500.0,
            "v_ua_kn": 250.0,
            "phi_vn_kn": 300.0,
        },
        {
            "calc_id": "STR-02-BAD-BP",
            "element_type": "base_plate",
            "dcr_post": 1.08,
            "oversized_holes": True,
            "plate_washer_weld_checked": False,
        },
    ]
    bad_res = verify_revised_calcs(bad_calcs)
    codes = {d.code for d in bad_res.veto_defects}
    assert "ERR_UNCRACKED_CONCRETE_ASSUMED" in codes
    assert "ERR_SEISMIC_ANCHOR_UNCHECKED" in codes
    assert "ERR_ANCHOR_INTERACTION_FAIL" in codes
    assert "ERR_DCR_EXCEEDS_UNITY" in codes
    assert "ERR_OVERSIZED_HOLE_NO_WASHER_WELD" in codes


def test_master_run_t26_verification_gates_aggregates_all_four() -> None:
    four_way = {"plan": True, "schedule": True, "detail": True, "spec": True}
    cc: dict[str, Any] = {
        "comments": [
            {
                "id": "STR-01",
                "disposition": "Accepted & Revised",
                "delta_tag": "Addendum 1 / Delta 1",
                "seed_nodes": ["S-201/B-4"],
                "response_text": "Upgraded anchor rods and footing top steel.",
            }
        ],
        "shared_interfaces": [
            {
                "grid": "B-4",
                "toc_elev_m": -0.350,
                "grout_mm": 50.0,
                "bob_elev_m": -0.300,
                "anchor_spec_bp1": "4-1.25in F1554 Gr.55",
                "anchor_spec_bp2": "4-1.25in F1554 Gr.55",
                "max_uplift_kn_bp1": 420.0,
                "max_uplift_kn_bp2": 420.0,
            }
        ],
        "material_sources": [],
    }
    logs: dict[str, list[dict[str, Any]]] = {
        "BP-2": [
            {
                "node_id": "S-201/B-4",
                "sheet": "S-201",
                "grid": "B-4",
                "delta_tag": "D1",
                "four_way_check": four_way,
            }
        ]
    }
    calcs = [{"calc_id": "STR-01", "element_type": "footing", "dcr_post": 0.82}]
    summary = run_t26_verification_gates(["STR-01"], cc, [], logs, calcs)
    assert summary.passed is True
    assert summary.metrics["veto_count"] == 0
