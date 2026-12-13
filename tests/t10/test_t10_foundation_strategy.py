from __future__ import annotations

from copy import deepcopy

import pytest

from ple.engineering.t10_foundation_comparison import (
    BuildingInput,
    DesignCriteria,
    SoilLayer,
    UnitCosts,
    align_elevations,
    analyze_aggregate_pier,
    solve_campus,
    verify_six_buildings_complete,
)
from ple.engineering.t10_verifier import (
    UnmappedMandatoryRequirementError,
    build_t10_budget,
    build_t10_dag,
    run_t10_verifier,
)
from ple.quality.requirement_mapper import RequirementMapper


def _build_six_building_fixture() -> tuple[DesignCriteria, UnitCosts, list[BuildingInput]]:
    criteria = DesignCriteria()
    costs = UnitCosts()
    buildings = [
        # Bldg-1: 2.0m cut into dense sand/gravel -> Spread Footing
        BuildingInput(
            bldg_id="Bldg-1",
            borings=["B-101", "B-102"],
            existing_elev_m=103.0,
            ffe_elev_m=101.0,
            footing_depth_m=1.2,
            col_dead_kn=2200.0,
            col_live_kn=800.0,
            slab_load_kpa=24.0,
            gwt_elev_m=95.0,
            governing_strata=[
                SoilLayer(103.0, 100.5, "Topsoil / Loose Silt", 17.0, su_kpa=25.0, es_kpa=6000.0),
                SoilLayer(100.5, 88.0, "Dense Sand & Gravel (GW-GM)", 20.5, phi_deg=38.0, es_kpa=65000.0, n160=38.0),
            ],
        ),
        # Bldg-2: 1.4m cut into stiff overconsolidated clay over glacial till -> Spread Footing
        BuildingInput(
            bldg_id="Bldg-2",
            borings=["B-201", "B-202"],
            existing_elev_m=102.2,
            ffe_elev_m=100.8,
            footing_depth_m=1.2,
            col_dead_kn=2200.0,
            col_live_kn=800.0,
            slab_load_kpa=24.0,
            gwt_elev_m=94.0,
            governing_strata=[
                SoilLayer(102.2, 100.0, "Surficial Clay", 18.0, su_kpa=40.0, es_kpa=8000.0),
                SoilLayer(
                    100.0, 96.5, "Stiff OC Clay (CL)", 19.5,
                    su_kpa=155.0, es_kpa=40000.0, e0=0.62, cc=0.15, cr=0.02, ocr=6.0,
                ),
                SoilLayer(96.5, 86.0, "Very Dense Glacial Till (GM)", 21.0, phi_deg=40.0, es_kpa=85000.0, n160=45.0),
            ],
        ),
        # Bldg-3: +1.5m fill over 2.5m medium-soft clay over dense bearing stratum -> RAP
        BuildingInput(
            bldg_id="Bldg-3",
            borings=["B-301", "B-302"],
            existing_elev_m=99.5,
            ffe_elev_m=101.0,
            footing_depth_m=1.2,
            col_dead_kn=1800.0,
            col_live_kn=600.0,
            slab_load_kpa=20.0,
            gwt_elev_m=98.0,
            governing_strata=[
                SoilLayer(
                    99.5, 97.0, "Medium-Soft Clay (CL)", 18.5,
                    su_kpa=55.0, es_kpa=12000.0, e0=0.85, cc=0.25, cr=0.04, ocr=1.3,
                ),
                SoilLayer(
                    97.0, 88.0, "Very Dense Gravel / Bedrock (GW)", 21.5,
                    phi_deg=42.0, es_kpa=160000.0, n160=50.0,
                ),
            ],
        ),
        # Bldg-4: Cut-fill transition -> Hybrid RAP Transition
        BuildingInput(
            bldg_id="Bldg-4",
            borings=["B-401", "B-402"],
            existing_elev_m=99.8,
            ffe_elev_m=101.2,
            footing_depth_m=1.2,
            col_dead_kn=1800.0,
            col_live_kn=600.0,
            slab_load_kpa=20.0,
            gwt_elev_m=97.5,
            governing_strata=[
                SoilLayer(
                    99.8, 97.2, "Medium Clay (CL)", 18.5,
                    su_kpa=60.0, es_kpa=14000.0, e0=0.82, cc=0.22, cr=0.04, ocr=1.4,
                ),
                SoilLayer(
                    97.2, 88.0, "Very Dense Gravel / Bedrock (GW)", 21.5,
                    phi_deg=42.0, es_kpa=160000.0, n160=50.0,
                ),
            ],
            stiffest_strata=[
                SoilLayer(
                    101.2, 88.0, "Very Dense Gravel / Bedrock (GW)", 21.5,
                    phi_deg=42.0, es_kpa=160000.0, n160=50.0,
                ),
            ],
        ),
        # Bldg-5: High GWT + saturated loose sand (N160=9) -> Liquefaction blocks Spread Footing
        BuildingInput(
            bldg_id="Bldg-5",
            borings=["B-501", "B-502"],
            existing_elev_m=100.6,
            ffe_elev_m=101.0,
            footing_depth_m=1.2,
            col_dead_kn=2200.0,
            col_live_kn=800.0,
            slab_load_kpa=24.0,
            gwt_elev_m=99.2,
            governing_strata=[
                SoilLayer(100.6, 95.3, "Saturated Loose Sand (SP-SM)", 18.5, phi_deg=29.0, es_kpa=12000.0, n160=9.0),
                SoilLayer(95.3, 86.0, "Very Dense Sand (SP)", 21.0, phi_deg=40.0, es_kpa=75000.0, n160=42.0),
            ],
        ),
        # Bldg-6: Deep soft organic clay/peat (s_u=12 kPa < 15 kPa) -> Deep Piles / Rigid Inclusions
        BuildingInput(
            bldg_id="Bldg-6",
            borings=["B-601", "B-602"],
            existing_elev_m=98.8,
            ffe_elev_m=100.8,
            footing_depth_m=1.2,
            col_dead_kn=2200.0,
            col_live_kn=800.0,
            slab_load_kpa=24.0,
            gwt_elev_m=98.5,
            governing_strata=[
                SoilLayer(
                    98.8, 90.0, "Very Soft Organic Clay / Peat (OH)", 16.0,
                    su_kpa=12.0, es_kpa=2500.0, e0=1.40, cc=0.45, cr=0.08, ocr=1.0, is_organic=True,
                ),
            ],
        ),
    ]
    return criteria, costs, buildings


def _build_valid_report_markdown(building_ids: list[str]) -> str:
    sections = [
        "# Section 1 - Executive Summary & 6-Building Recommendation Matrix",
        "# Section 2 - Campus Subsurface Profile & Elevation Alignment",
        "# Section 3 - Engineering Methodology & Design Criteria",
        "# Section 4 - Building-by-Building Technical & Economic Evaluation",
        "\n".join(f"## {bid}" for bid in building_ids),
        "# Section 5 - Recommended Foundation Design Parameters & QA/QC Requirements",
    ]
    return "\n\n".join(sections)


def test_elevation_alignment_clips_cut_and_adds_fill_surcharge() -> None:
    criteria, _, buildings = _build_six_building_fixture()
    prof1 = align_elevations(buildings[0], criteria)
    assert prof1.bof_elev_m == pytest.approx(99.8)
    assert prof1.areal_fill_surcharge_kpa == 0.0
    assert prof1.strata_below_bof[0].soil.startswith("Dense Sand")

    prof3 = align_elevations(buildings[2], criteria)
    assert prof3.net_cut_fill_m == pytest.approx(1.5)
    assert prof3.areal_fill_surcharge_kpa == pytest.approx(1.5 * 19.5)


def test_solve_campus_12_models_and_engineering_decisions() -> None:
    criteria, costs, buildings = _build_six_building_fixture()
    results = solve_campus(buildings, criteria, costs, rap_pier_len_m=3.0)
    verify_six_buildings_complete(results)

    by_id = {r.bldg_id: r for r in results}
    assert by_id["Bldg-1"].recommended_system == "SPREAD_FOOTING"
    assert by_id["Bldg-2"].recommended_system == "SPREAD_FOOTING"
    assert by_id["Bldg-3"].recommended_system == "AGGREGATE_PIER"
    assert by_id["Bldg-4"].recommended_system == "HYBRID_RAP_TRANSITION"
    assert by_id["Bldg-5"].aligned_profile.liquefaction_risk is True
    assert by_id["Bldg-5"].recommended_system != "SPREAD_FOOTING"
    assert by_id["Bldg-6"].aligned_profile.has_soft_organic_clay is True
    assert by_id["Bldg-6"].recommended_system == "DEEP_FOUNDATION_OR_RIGID_INCLUSIONS"
    assert any("Conventional RAP prohibited" in msg for msg in by_id["Bldg-6"].rap.failure_reasons)

    for r in results:
        assert abs(r.rap.s_total_mm - (r.rap.s_upper_mm + r.rap.s_lower_mm)) <= 0.05
    assert by_id["Bldg-6"].rap.s_lower_mm > 100.0


def test_rap_bulging_and_two_zone_sensitivity() -> None:
    criteria, costs, buildings = _build_six_building_fixture()
    prof3 = align_elevations(buildings[2], criteria)
    rap3 = analyze_aggregate_pier(buildings[2], prof3, criteria, costs, pier_len_m=3.0)
    assert rap3.feasible is True
    assert rap3.fs_bulging >= criteria.fs_bulging_min
    assert rap3.s_upper_mm > 0.0
    assert rap3.s_lower_mm > 0.0
    assert rap3.s_total_mm <= criteria.max_total_sett_mm


def test_verifier_passes_clean_run_and_blocks_crosscheck_drift() -> None:
    criteria, costs, buildings = _build_six_building_fixture()
    results = solve_campus(buildings, criteria, costs, rap_pier_len_m=3.0)
    report_md = _build_valid_report_markdown([b.bldg_id for b in buildings])

    summary = run_t10_verifier(buildings, results, criteria, report_md)
    assert summary.passed_all is True
    assert summary.passed_all_vetos is True

    tampered = deepcopy(results)
    tampered[0].spread.q_all_net_kpa *= 1.15
    bad_summary = run_t10_verifier(buildings, tampered, criteria, report_md)
    assert bad_summary.passed_all_vetos is False
    cross_gate = next(g for g in bad_summary.gates if g.gate_id == "G-VETO-CROSSCHECK")
    assert cross_gate.passed is False
    assert "Bldg-1:q_all_net" in cross_gate.details


def test_verifier_blocks_unmapped_mandatory_requirements() -> None:
    criteria, costs, buildings = _build_six_building_fixture()
    results = solve_campus(buildings, criteria, costs, rap_pier_len_m=3.0)
    report_md = _build_valid_report_markdown([b.bldg_id for b in buildings])

    empty_mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        run_t10_verifier(buildings, results, criteria, report_md, mapper=empty_mapper)


def test_t10_dag_and_budget_integration() -> None:
    dag = build_t10_dag([f"Bldg-{i}" for i in range(1, 7)])
    order = dag.validate_acyclic()
    assert order[0] == "W0_PARSE_AND_ELEV"
    assert order[-1] == "W4_FINALIZE"

    bm = build_t10_budget(21_600.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
