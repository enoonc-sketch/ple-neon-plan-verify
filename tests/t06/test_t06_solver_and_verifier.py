"""Real end-to-end tests for T06 solver and verifier (zero mocks, exact numerical checks)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.t06_verifier import verify_t06_deliverables
from ple.solvers.t06_preapp_report_builder import (
    NOT_AVAILABLE,
    aggregate_hierarchy,
    build_ferc_13_items,
    compute_screening_indicators,
    parse_and_clean_queue,
    render_preapp_report_markdown,
    run_t06_pipeline,
)


def _sample_t06_input() -> dict[str, Any]:
    return {
        "request": {
            "applicant_ref": "PREAPP-2026-0418",
            "lat": 42.1015,
            "lon": -72.5898,
            "proposed_kw_ac": 250.0,
            "bess_max_charging_kw": 150.0,
            "tech": "Hybrid (Solar PV + BESS)",
            "requested_phases": 3,
        },
        "substation": {
            "name": "Oakridge Substation",
            "bank_id": "BANK-2",
            "rating_mva": 20.0,
            "peak_load_mw": 14.5,
            "min_load_mw": 4.2,
        },
        "feeder": {
            "id": "FDR-204",
            "v_nom_kv": 12.47,
            "thermal_rating_mva": 8.0,
            "poi_phases": 1,
            "poi_conductor_rating_a": 100.0,
            "dist_to_sub_km": 5.6327,
            "dist_to_3ph_km": None,
            "nearest_3ph_lat": 42.1060,
            "nearest_3ph_lon": -72.5840,
            "peak_load_mw": 5.0,
            "dml_mw": None,
            "in_network_area": False,
            "series_devices": [
                "Regulator VR-204A (Unidirectional)",
                "Recloser REC-12 (Bidirectional)",
            ],
            "known_constraints": [],
        },
        "der_queue": [
            {
                "queue_id": "Q-101",
                "feeder": "FDR-204",
                "bank": "BANK-2",
                "kw_ac": 400.0,
                "status": "Connected",
                "customer_name": "SunPeak LLC",
            },
            {
                "queue_id": "Q-102",
                "feeder": "FDR-204",
                "bank": "BANK-2",
                "kw_ac": 350.0,
                "status": "Active",
                "customer_name": "GreenGrid Solar",
            },
            {
                "queue_id": "Q-103",
                "feeder": "FDR-204",
                "bank": "BANK-2",
                "kw_ac": 200.0,
                "status": "Suspended",
                "customer_name": "Valley Storage Inc",
            },
            {
                "queue_id": "Q-104",
                "feeder": "FDR-204",
                "bank": "BANK-2",
                "kw_ac": 1500.0,
                "status": "Withdrawn",
                "customer_name": "Apex Renewables",
            },
            {
                "queue_id": "Q-104",
                "feeder": "FDR-204",
                "bank": "BANK-2",
                "kw_ac": 1500.0,
                "status": "Withdrawn",
                "customer_name": "Apex Renewables",
            },
            {
                "queue_id": "Q-201",
                "feeder": "FDR-201",
                "bank": "BANK-2",
                "kw_ac": 9500.0,
                "status": "In-Service",
                "customer_name": "Metro Solar Partners",
            },
            {
                "queue_id": "Q-202",
                "feeder": "FDR-202",
                "bank": "BANK-2",
                "kw_ac": 11200.0,
                "status": "Under Study",
                "customer_name": "Pioneer Wind & PV",
            },
            {
                "queue_id": "Q-203",
                "feeder": "FDR-203",
                "bank": "BANK-2",
                "kw_ac": 3000.0,
                "status": "Cancelled",
                "customer_name": "Canceled Corp",
            },
        ],
    }


def test_queue_cleaning_dedup_and_withdrawn_exclusion() -> None:
    data = _sample_t06_input()
    clean = parse_and_clean_queue(data["der_queue"])
    assert clean.duplicate_ids == ["Q-104"]
    assert len(clean.dropped_records) == 2
    assert sum(r.kw_ac for r in clean.dropped_records) == pytest.approx(4500.0)
    assert {r.queue_id for r in clean.dropped_records} == {"Q-104", "Q-203"}
    assert "GreenGrid Solar" in clean.stripped_third_party_names
    assert len(clean.stripped_third_party_names) == 7


def test_dual_level_feeder_and_bank_aggregation() -> None:
    data = _sample_t06_input()
    clean = parse_and_clean_queue(data["der_queue"])
    f_agg, b_agg = aggregate_hierarchy(
        clean=clean,
        target_feeder="FDR-204",
        target_bank="BANK-2",
        proposed_kw=250.0,
    )
    assert f_agg.existing_kw == pytest.approx(400.0)
    assert f_agg.queued_active_kw == pytest.approx(350.0)
    assert f_agg.suspended_kw == pytest.approx(200.0)
    assert f_agg.total_existing_and_queued_kw == pytest.approx(950.0)
    assert f_agg.total_with_proposed_kw == pytest.approx(1200.0)

    assert b_agg.existing_kw == pytest.approx(9900.0)
    assert b_agg.queued_active_kw == pytest.approx(11550.0)
    assert b_agg.suspended_kw == pytest.approx(200.0)
    assert b_agg.total_existing_and_queued_kw == pytest.approx(21650.0)
    assert b_agg.total_with_proposed_kw == pytest.approx(21900.0)


def test_screening_peak_dml_bank_margin_1ph_haversine_and_bess() -> None:
    data = _sample_t06_input()
    clean = parse_and_clean_queue(data["der_queue"])
    f_agg, b_agg = aggregate_hierarchy(clean, "FDR-204", "BANK-2", 250.0)
    ind = compute_screening_indicators(data, f_agg, b_agg)

    assert ind.eta_peak_pct == pytest.approx(24.00)
    assert ind.eta_peak_excl_suspended_pct == pytest.approx(20.00)
    assert ind.exceeds_15pct_screen is True
    assert ind.dml_penetration_pct is None

    assert ind.bank_reverse_flow_kw == pytest.approx(17700.00)
    assert ind.bank_reverse_thermal_margin_kw == pytest.approx(2300.00)
    assert ind.bank_reverse_loading_pct == pytest.approx(88.50)

    assert ind.single_phase_current_a == pytest.approx(34.72)
    assert ind.single_phase_loading_pct == pytest.approx(34.72)
    assert ind.requires_3ph_extension is True

    assert ind.dist_to_3ph.method == "Haversine Straight-Line"
    assert ind.dist_to_3ph.km == pytest.approx(0.6923, abs=1e-3)
    assert ind.dist_to_3ph.routing_low_km == pytest.approx(0.831, abs=1e-3)
    assert ind.dist_to_3ph.routing_high_km == pytest.approx(0.969, abs=1e-3)

    assert ind.bess_charging_kw == pytest.approx(150.0)
    assert ind.feeder_charging_peak_kw == pytest.approx(5150.0)
    assert ind.feeder_charging_margin_kw == pytest.approx(2850.0)
    assert ind.bank_charging_peak_kw == pytest.approx(14650.0)
    assert ind.bank_charging_margin_kw == pytest.approx(5350.0)


def test_end_to_end_pipeline_ceii_and_g1_g7_all_pass(tmp_path: Path) -> None:
    data = _sample_t06_input()
    in_path = tmp_path / "inputs_t06.json"
    out_dir = tmp_path / "out"
    in_path.write_text(json.dumps(data), encoding="utf-8")

    summary = run_t06_pipeline(in_path, out_dir, snapshot_date="2026-12-09")
    report_text = (out_dir / "pre_application_report.md").read_text(encoding="utf-8")

    assert NOT_AVAILABLE in report_text
    for leaked_name in summary["stripped_third_party_names"]:
        assert leaked_name not in report_text

    res = verify_t06_deliverables(data, summary, report_text)
    assert res.passed is True
    assert res.veto_codes == []
    assert res.recalc_deltas_kw == {"feeder_delta_kw": 0.0, "bank_delta_kw": 0.0}
    assert len(res.verification_results) == 7
    assert all(r.passed for r in res.verification_results)


def test_verifier_catches_veto_defects() -> None:
    data = _sample_t06_input()
    clean = parse_and_clean_queue(data["der_queue"])
    f_agg, b_agg = aggregate_hierarchy(clean, "FDR-204", "BANK-2", 250.0)
    ind = compute_screening_indicators(data, f_agg, b_agg)
    ferc_items = build_ferc_13_items(data, f_agg, b_agg, ind)
    report = render_preapp_report_markdown(
        data, clean, f_agg, b_agg, ind, ferc_items, snapshot_date="2026-12-09"
    )
    summary: dict[str, Any] = {
        "feeder_agg": {"total_with_proposed_kw": 2700.0},
        "bank_agg": {"total_with_proposed_kw": 21900.0},
        "stripped_third_party_names": sorted(clean.stripped_third_party_names),
    }
    bad_report = (
        report.replace(NOT_AVAILABLE, "1.500 MW")
        + "\nLeaked developer: GreenGrid Solar\nProject is approved for interconnection.\n"
    )
    res = verify_t06_deliverables(data, summary, bad_report)
    assert res.passed is False
    assert "G1_QUEUE_CLEAN_ZERO_DELTA" in res.veto_codes
    assert "G4_MISSING_DATA_NO_FABRICATION" in res.veto_codes
    assert "G6_CEII_ZERO_NAME_LEAK" in res.veto_codes
    assert "G7_LEGAL_DISCLAIMER_AND_NO_APPROVAL" in res.veto_codes


def test_shared_critic_52_samples_precision_recall_one() -> None:
    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == pytest.approx(1.0)
    assert report.recall == pytest.approx(1.0)
    assert report.f1 == pytest.approx(1.0)
    assert report.mismatches == ()
