"""Consolidated offline Critic sample bank (44 defect samples + 8 clean controls = 52 total)."""

from __future__ import annotations

from ple.quality.critic import CriticSample

T24_SAMPLES: list[CriticSample] = [
    CriticSample(
        "T24-D01", "T24", "unbalanced_load_path", True,
        {"t24_load_balance_err": 0.035}, ("T24_LOAD_BALANCE_ERR",),
    ),
    CriticSample(
        "T24-D02", "T24", "unit_mismatch_kpa_psf", True,
        {"t24_unit_mismatch": True}, ("T24_UNIT_MISMATCH",),
    ),
    CriticSample(
        "T24-D03", "T24", "summary_detail_cost_drift", True,
        {"t24_summary_total": 120000.0, "t24_detail_sum": 185000.0},
        ("T24_SUMMARY_DETAIL_MISMATCH",),
    ),
    CriticSample(
        "T24-D04", "T24", "missing_required_section", True,
        {"t24_missing_sections": 2}, ("T24_MISSING_SECTION",),
    ),
    CriticSample(
        "T24-D05", "T24", "placeholder_text_leak", True,
        {"t24_has_placeholder": True}, ("T24_PLACEHOLDER_TEXT",),
    ),
    CriticSample(
        "T24-D06", "T24", "empty_pdf_deliverable", True,
        {"t24_pdf_pages": 0}, ("T24_EMPTY_PDF",),
    ),
    CriticSample(
        "T24-D07", "T24", "constraint_out_of_bounds", True,
        {"t24_constraint_violated": True}, ("T24_CONSTRAINT_VIOLATION",),
    ),
    CriticSample(
        "T24-C01", "T24", "clean_t24_valid", False,
        {
            "t24_load_balance_err": 0.0, "t24_unit_mismatch": False,
            "t24_summary_total": 185000.0, "t24_detail_sum": 185000.0,
            "t24_missing_sections": 0, "t24_has_placeholder": False,
            "t24_pdf_pages": 8, "t24_constraint_violated": False,
        },
    ),
]

T25_SAMPLES: list[CriticSample] = [
    CriticSample(
        "T25-D01", "T25", "missing_load_combination", True,
        {"t25_required_combos_missing": 3}, ("T25_MISSING_LOAD_COMBO",),
    ),
    CriticSample(
        "T25-D02", "T25", "wrong_phi_factor", True,
        {"t25_phi_used": 0.90, "t25_phi_code": 0.75}, ("T25_PHI_FACTOR_ERR",),
    ),
    CriticSample(
        "T25-D03", "T25", "material_strength_unit_err", True,
        {"t25_material_unit_err": True}, ("T25_MATERIAL_UNIT_ERR",),
    ),
    CriticSample(
        "T25-D04", "T25", "slenderness_unreduced", True,
        {
            "t25_slenderness_ratio": 145.0,
            "t25_slenderness_limit": 120.0,
            "t25_slenderness_reduced": False,
        },
        ("T25_SLENDERNESS_UNREDUCED",),
    ),
    CriticSample(
        "T25-D05", "T25", "connection_under_capacity", True,
        {"t25_conn_demand_kn": 240.0, "t25_conn_capacity_kn": 195.0},
        ("T25_CONN_CAPACITY_FAIL",),
    ),
    CriticSample(
        "T25-D06", "T25", "drift_ratio_exceeded", True,
        {"t25_drift_ratio": 0.028, "t25_drift_limit": 0.020},
        ("T25_DRIFT_LIMIT_EXCEEDED",),
    ),
    CriticSample(
        "T25-D07", "T25", "section_property_mismatch", True,
        {"t25_section_prop_rel_err": 0.14}, ("T25_SECTION_PROP_MISMATCH",),
    ),
    CriticSample(
        "T25-D08", "T25", "code_edition_conflict", True,
        {"t25_code_edition_claimed": "AISC 360-10", "t25_code_edition_required": "AISC 360-22"},
        ("T25_CODE_EDITION_CONFLICT",),
    ),
    CriticSample(
        "T25-C01", "T25", "clean_t25_steel_valid", False,
        {
            "t25_required_combos_missing": 0, "t25_phi_used": 0.90, "t25_phi_code": 0.90,
            "t25_material_unit_err": False, "t25_slenderness_ratio": 85.0, "t25_slenderness_limit": 120.0,
            "t25_slenderness_reduced": True, "t25_conn_demand_kn": 180.0, "t25_conn_capacity_kn": 225.0,
            "t25_drift_ratio": 0.012, "t25_drift_limit": 0.020, "t25_section_prop_rel_err": 0.001,
            "t25_code_edition_claimed": "AISC 360-22", "t25_code_edition_required": "AISC 360-22",
        },
    ),
    CriticSample(
        "T25-C02", "T25", "clean_t25_concrete_valid", False,
        {
            "t25_required_combos_missing": 0, "t25_phi_used": 0.75, "t25_phi_code": 0.75,
            "t25_material_unit_err": False, "t25_conn_demand_kn": 110.0, "t25_conn_capacity_kn": 150.0,
        },
    ),
]

T27_SAMPLES: list[CriticSample] = [
    CriticSample(
        "WC-01", "T27", "constant_paste", True,
        {"case_max_shears": [312.4] * 12}, ("W_SCENARIO_CONSTANT",),
    ),
    CriticSample(
        "WC-02", "T27", "parapet_omitted", True,
        {"parapet_h_m": 1.2, "w_parapet": 0.0}, ("W_PARAPET_OMITTED",),
    ),
    CriticSample(
        "WC-03", "T27", "double_06_factor", True,
        {"w_lrfd": 9.18, "w_asd": 3.305}, ("W_LRFD_ASD_RATIO_ERR",),
    ),
    CriticSample(
        "WC-04", "T27", "seismic_07_confusion", True,
        {"w_lrfd": 9.18, "w_asd": 6.426}, ("W_LRFD_ASD_RATIO_ERR",),
    ),
    CriticSample(
        "WC-05", "T27", "dxf_placeholder", True,
        {"dxf_placeholder": True, "dxf_entities": 4}, ("W_DXF_PLACEHOLDER",),
    ),
    CriticSample(
        "WC-06", "T27", "pdf_zero_pages", True,
        {"pdf_pages": 0}, ("W_PDF_EMPTY",),
    ),
    CriticSample(
        "WC-07", "T27", "neg_torsion_reduction", True,
        {"v_direct": 150.0, "v_total": 122.5}, ("W_NEG_TORSION_REDUCTION",),
    ),
    CriticSample(
        "WC-08", "T27", "equilibrium_breach", True,
        {"eq_rel_residual": 0.042}, ("W_EQUILIBRIUM_BREACH",),
    ),
    CriticSample(
        "WC-09", "T27", "min16_violation", True,
        {"w_final_lrfd": 3.10, "w_min16_lrfd": 3.79}, ("W_MIN16_VIOLATION",),
    ),
    CriticSample(
        "WC-10", "T27", "clean_valid_run", False,
        {
            "case_max_shears": [206.63, 189.40, 101.52, 165.10],
            "parapet_h_m": 1.2, "w_parapet": 4.0158,
            "w_lrfd": 9.1837, "w_asd": 5.5102,
            "dxf_placeholder": False, "dxf_entities": 148,
            "pdf_pages": 9, "v_direct": 154.97, "v_total": 182.85,
            "eq_rel_residual": 0.0, "w_final_lrfd": 9.1837, "w_min16_lrfd": 3.7921,
        },
    ),
]

T29_SAMPLES: list[CriticSample] = [
    CriticSample(
        "T29-D01", "T29", "zone_shear_over_capacity", True,
        {"t29_v_demand_lrfd": 8.61, "t29_phi_sn_lrfd": 6.80},
        ("T29_R1_ZONE_SHEAR_CAPACITY",),
    ),
    CriticSample(
        "T29-D02", "T29", "fastener_pattern_unupgraded", True,
        {
            "t29_fastener_spacing_in": 12.0,
            "t29_max_spacing_in": 6.0,
            "t29_high_shear_zone": True,
            "t29_pattern_upgraded": False,
        },
        ("T29_R2_FASTENER_PATTERN_MISMATCH",),
    ),
    CriticSample(
        "T29-D03", "T29", "diaphragm_drift_exceeded", True,
        {"t29_g_prime_kip_in": 18.5, "t29_deflection_in": 0.72, "t29_deflection_limit_in": 0.55},
        ("T29_R3_STIFFNESS_DRIFT_LIMIT",),
    ),
    CriticSample(
        "T29-D04", "T29", "zone_boundary_early_drop", True,
        {
            "t29_transition_v_demand": 5.40,
            "t29_next_zone_phi_sn": 4.10,
            "t29_zone_lengths_m": [10.0, 20.0, 10.0],
            "t29_roof_span_m": 45.0,
        },
        ("T29_R4_ZONE_BOUNDARY_CONTINUITY",),
    ),
    CriticSample(
        "T29-C01", "T29", "clean_t29_deck_zone_a", False,
        {
            "t29_v_demand_lrfd": 8.61, "t29_phi_sn_lrfd": 10.20,
            "t29_fastener_spacing_in": 4.0, "t29_max_spacing_in": 6.0,
            "t29_high_shear_zone": True, "t29_pattern_upgraded": True,
            "t29_g_prime_kip_in": 28.0, "t29_deflection_in": 0.41, "t29_deflection_limit_in": 0.55,
            "t29_transition_v_demand": 4.305, "t29_next_zone_phi_sn": 5.50,
            "t29_zone_lengths_m": [11.25, 22.50, 11.25], "t29_roof_span_m": 45.0,
        },
    ),
    CriticSample(
        "T29-C02", "T29", "clean_t29_deck_zone_b", False,
        {
            "t29_v_demand_lrfd": 4.305, "t29_phi_sn_lrfd": 5.50,
            "t29_fastener_spacing_in": 6.0, "t29_max_spacing_in": 6.0,
            "t29_g_prime_kip_in": 22.0, "t29_deflection_in": 0.34, "t29_deflection_limit_in": 0.55,
        },
    ),
]

NEW_SAMPLES: list[CriticSample] = [
    CriticSample(
        "NEW-D01", "NEW", "asce7_10_nonzero_ke", True,
        {"asce7_edition": "7-10", "ke_used": 0.91}, ("GEN_ASCE7_10_KE_ERR",),
    ),
    CriticSample(
        "NEW-D02", "NEW", "leeward_variable_qz_used", True,
        {"leeward_used_variable_qz": True}, ("GEN_LEEWARD_NOT_QH",),
    ),
    CriticSample(
        "NEW-D03", "NEW", "windward_naive_half_height", True,
        {"windward_integral_rel_err": 0.085}, ("GEN_WINDWARD_NAIVE_HALF",),
    ),
    CriticSample(
        "NEW-D04", "NEW", "collector_end_nonzero", True,
        {"collector_end_residual_kn": 1.25}, ("GEN_COLLECTOR_BOUNDARY_ERR",),
    ),
    CriticSample(
        "NEW-D05", "NEW", "incomplete_check_registry", True,
        {"registered_check_families": 4, "required_check_families": 10},
        ("GEN_INCOMPLETE_REGISTRY",),
    ),
    CriticSample(
        "NEW-D06", "NEW", "cost_recompute_divergence", True,
        {"cost_claimed": 107595.0, "cost_recomputed": 279465.0},
        ("GEN_COST_DIVERGENCE",),
    ),
    CriticSample(
        "NEW-D07", "NEW", "floor_zone_area_understated", True,
        {"zone_area_claimed": 28800.0, "zone_area_true": 39600.0},
        ("GEN_AREA_MISMATCH",),
    ),
    CriticSample(
        "NEW-D08", "NEW", "pier_count_truncated", True,
        {"pier_count_claimed": 17, "pier_count_true": 73},
        ("GEN_PIER_COUNT_MISMATCH",),
    ),
    CriticSample(
        "NEW-D09", "NEW", "stiffness_overestimated", True,
        {"stiffness_claimed": 1450.0, "stiffness_true": 558.0},
        ("GEN_STIFFNESS_DIVERGENCE",),
    ),
    CriticSample(
        "NEW-D10", "NEW", "missing_mandatory_chapters", True,
        {"missing_mandatory_chapters": 7}, ("GEN_MISSING_CHAPTERS",),
    ),
    CriticSample(
        "NEW-D11", "NEW", "schema_missing_required_keys", True,
        {"missing_schema_keys": ["parapet_h_m", "exposure"]},
        ("GEN_SCHEMA_KEYS_MISSING",),
    ),
    CriticSample(
        "NEW-D12", "NEW", "nan_or_inf_output", True,
        {"numeric_outputs": [206.63, float("nan"), 96.86]},
        ("GEN_NON_FINITE_NUMBER",),
    ),
    CriticSample(
        "NEW-D13", "NEW", "negative_wall_stiffness", True,
        {"wall_stiffnesses": [1.0, -0.5, 1.5]}, ("GEN_NEGATIVE_STIFFNESS",),
    ),
    CriticSample(
        "NEW-D14", "NEW", "case4_factor_missing", True,
        {"case4_factor_used": 0.75}, ("GEN_CASE4_FACTOR_ERR",),
    ),
    CriticSample(
        "NEW-D15", "NEW", "template_token_unfilled", True,
        {"report_text_excerpt": "Wall shear = [TBD] REPLACE THIS TEXT"},
        ("GEN_TEMPLATE_TOKEN_LEAK",),
    ),
    CriticSample(
        "NEW-D16", "NEW", "parapet_cantilever_omitted", True,
        {"parapet_cantilever_model": True, "parapet_amplification_used": 1.0},
        ("GEN_PARAPET_CANTILEVER_ERR",),
    ),
    CriticSample(
        "NEW-C01", "NEW", "clean_full_registry_run", False,
        {
            "registered_check_families": 10, "required_check_families": 10,
            "cost_claimed": 279465.0, "cost_recomputed": 279465.0,
            "zone_area_claimed": 39600.0, "zone_area_true": 39600.0,
            "pier_count_claimed": 73, "pier_count_true": 73,
            "stiffness_claimed": 558.0, "stiffness_true": 558.0,
            "missing_mandatory_chapters": 0, "missing_schema_keys": [],
            "numeric_outputs": [206.63, 96.86, 1549.75], "wall_stiffnesses": [1.0, 1.0, 1.5, 1.5],
            "case4_factor_used": 0.563, "report_text_excerpt": "Section 1 Executive Summary",
        },
    ),
    CriticSample(
        "NEW-C02", "NEW", "clean_asce7_10_run", False,
        {
            "asce7_edition": "7-10", "ke_used": 1.0, "leeward_used_variable_qz": False,
            "windward_integral_rel_err": 1e-12, "collector_end_residual_kn": 0.0,
            "parapet_cantilever_model": True, "parapet_amplification_used": 1.08,
        },
    ),
]

ALL_CRITIC_SAMPLES: list[CriticSample] = [
    *T24_SAMPLES,
    *T25_SAMPLES,
    *T27_SAMPLES,
    *T29_SAMPLES,
    *NEW_SAMPLES,
]
