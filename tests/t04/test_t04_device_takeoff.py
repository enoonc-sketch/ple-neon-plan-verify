"""Tests for T04 Data Hall 1 solver & verifier (2N, 2000 kW, OFCI, LF/m, live formulas, V1-V5)."""
from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from ple.engineering.t04_bom_reconciler_and_pricer import (
    CostRates,
    D,
    EquipmentItem,
    PowerChainInputs,
    PriceEntry,
    audit_topology_symmetry,
    build_excel_bom,
    check_unit_compatibility,
    compute_cost_model,
    independent_recalc_audit,
    reconcile_three_sources,
)
from ple.quality.t04_verifier_gates import run_t04_verifier_gates

M_TO_LF = Decimal("3.28084")


def _build_price_book() -> dict[str, PriceEntry]:
    return {
        "UPS-1250KVA": PriceEntry("UPS-1250KVA", "26 33 53", "EA", D("180000.00"), D("22000.00")),
        "PDU-1100KW": PriceEntry("PDU-1100KW", "26 24 16", "EA", D("45000.00"), D("8500.00")),
        "BW-400A-CU": PriceEntry("BW-400A-CU", "26 25 00", "LF", D("115.00"), D("28.00")),
        "BW-END-FEED": PriceEntry("BW-END-FEED", "26 25 00", "EA", D("2400.00"), D("450.00")),
        "BW-END-CAP": PriceEntry("BW-END-CAP", "26 25 00", "EA", D("320.00"), D("90.00")),
        "BW-HANGER": PriceEntry("BW-HANGER", "26 05 29", "EA", D("85.00"), D("65.00")),
        "TAP-BOX-60A": PriceEntry("TAP-BOX-60A", "26 25 00", "EA", D("1450.00"), D("260.00")),
    }


def _build_rates() -> CostRates:
    return CostRates(
        currency="USD",
        aace_class="Class 3",
        accuracy_band="-10%/+20%",
        freight_rate=D("0.02"),
        tax_rate=D("0.08"),
        tax_basis="contractor_mat",
        ohp_rate=D("0.12"),
        markup_mode="compounded",
        contingency_rate=D("0.15"),
        it_load_kw=D("2000"),
    )


def _build_power_chain() -> PowerChainInputs:
    return PowerChainInputs(
        total_rack_design_kw=D("2000"),
        pdu_effective_capacity_kw=D("2200"),
        ups_parallel_effective_kw=D("2250"),
        expected_rows=4,
        tapboxes_per_row_per_path=40,
    )


def _build_items(*, repaired: bool) -> list[EquipmentItem]:
    run_len = D("131.23") if repaired else D("40.0")
    run_unit = "LF" if repaired else "m"
    a1_sched = D("118.11") if repaired else D("36.0")
    a1_note = (
        "依据平面图 E-201（含垂直翻弯余量）采信 40.0 m / 131.23 LF，高于设备表 E-501 净长 36.0 m"
        if repaired
        else ""
    )
    end_cap_qty = D("8") if repaired else D("7")
    hanger_qty = D("144") if repaired else D("130")
    tap_qty_per_path = D("160") if repaired else D("40")

    items: list[EquipmentItem] = [
        EquipmentItem(
            "E-001", "26 33 53", "UPS-DH1-A", "Path A", "UPS", "2x1250kVA UPS Path A",
            {"voltage_v": 415, "kva": 1250}, D("2"), D("2"), D("2"), D("2"), "EA",
            "OFCI", "UPS-1250KVA", D("180000.00"), D("22000.00"), D("0.00"), ("E-101", "E-501"),
        ),
        EquipmentItem(
            "E-002", "26 33 53", "UPS-DH1-B", "Path B", "UPS", "2x1250kVA UPS Path B",
            {"voltage_v": 415, "kva": 1250}, D("2"), D("2"), D("2"), D("2"), "EA",
            "OFCI", "UPS-1250KVA", D("180000.00"), D("22000.00"), D("0.00"), ("E-101", "E-501"),
        ),
        EquipmentItem(
            "E-003", "26 24 16", "PDU-DH1-A", "Path A", "PDU", "2x1100kW PDU Path A",
            {"voltage_v": 415, "kw": 1100}, D("2"), D("2"), D("2"), D("2"), "EA",
            "OFCI", "PDU-1100KW", D("45000.00"), D("8500.00"), D("0.00"), ("E-101", "E-501"),
        ),
        EquipmentItem(
            "E-004", "26 24 16", "PDU-DH1-B", "Path B", "PDU", "2x1100kW PDU Path B",
            {"voltage_v": 415, "kw": 1100}, D("2"), D("2"), D("2"), D("2"), "EA",
            "OFCI", "PDU-1100KW", D("45000.00"), D("8500.00"), D("0.00"), ("E-101", "E-501"),
        ),
    ]

    seq = 5
    for path_code, path_name in (("A", "Path A"), ("B", "Path B")):
        for idx in range(1, 5):
            tag = f"BW-DH1-{path_code}{idx}"
            is_a1 = tag == "BW-DH1-A1"
            items.append(
                EquipmentItem(
                    f"E-{seq:03d}", "26 25 00", tag, path_name, "Busway Straight Run",
                    "400A 415/240V 3P4W+G Cu Overhead Busway",
                    {"voltage_v": 415, "amps": 400, "upstream_breaker_amps": 400},
                    run_len, run_len, a1_sched if is_a1 else run_len, run_len, run_unit,
                    "CFCI", "BW-400A-CU", D("115.00"), D("28.00"), D("0.00"),
                    ("E-101", "E-201", "E-501"), a1_note if is_a1 else "",
                )
            )
            seq += 1

    items.extend(
        [
            EquipmentItem(
                "E-013", "26 25 00", "EF-DH1-ALL", "Common", "Busway End Feed",
                "400A End Feed Box", {"voltage_v": 415, "amps": 400},
                D("8"), D("8"), D("8"), D("8"), "EA",
                "CFCI", "BW-END-FEED", D("2400.00"), D("450.00"), D("0.00"), ("E-101", "E-201"),
            ),
            EquipmentItem(
                "E-014", "26 25 00", "EC-DH1-ALL", "Common", "Busway End Cap",
                "400A End Cap", {"voltage_v": 415, "amps": 400},
                end_cap_qty, end_cap_qty, end_cap_qty, end_cap_qty, "EA",
                "CFCI", "BW-END-CAP", D("320.00"), D("90.00"), D("0.00"), ("E-201",),
            ),
            EquipmentItem(
                "E-015", "26 05 29", "HG-DH1-ALL", "Common", "Busway Hanger",
                "Threaded Rod Busway Hanger Set (s_max=2.4m)", {},
                hanger_qty, hanger_qty, hanger_qty, hanger_qty, "EA",
                "CFCI", "BW-HANGER", D("85.00"), D("65.00"), D("0.00"), ("E-201", "Div26"),
            ),
            EquipmentItem(
                "E-016", "26 25 00", "TB-DH1-A", "Path A", "Tap-off Box",
                "60A Metered Tap-off Box Path A (4 rows x 40)", {"voltage_v": 415, "amps": 60},
                tap_qty_per_path, tap_qty_per_path, tap_qty_per_path, tap_qty_per_path, "EA",
                "CFCI", "TAP-BOX-60A", D("1450.00"), D("260.00"), D("0.00"), ("E-201",),
            ),
            EquipmentItem(
                "E-017", "26 25 00", "TB-DH1-B", "Path B", "Tap-off Box",
                "60A Metered Tap-off Box Path B (4 rows x 40)", {"voltage_v": 415, "amps": 60},
                tap_qty_per_path, tap_qty_per_path, tap_qty_per_path, tap_qty_per_path, "EA",
                "CFCI", "TAP-BOX-60A", D("1450.00"), D("260.00"), D("0.00"), ("E-201",),
            ),
        ]
    )
    return items


def test_topology_2n_end_conservation_and_hanger_lower_bound_137() -> None:
    repaired_items = _build_items(repaired=True)
    res = audit_topology_symmetry(
        repaired_items, redundancy="2N", s_max_m=2.4, power_chain=_build_power_chain()
    )
    assert res.passed is True
    assert res.checks["busway_hangers"]["min_required"] == 137
    assert res.checks["busway_hangers"]["actual"] == 144
    assert res.checks["busway_end_conservation"]["passed"] is True
    assert res.checks["2N_symmetry"]["TapBox"] == ("160", "160", True)


def test_unit_conversion_m_to_lf_and_mismatch_guard() -> None:
    converted = (D("40.0") * M_TO_LF).quantize(D("0.01"))
    assert converted == D("131.23")

    unrepaired = _build_items(repaired=False)
    with pytest.raises(AssertionError, match="UNIT MISMATCH"):
        check_unit_compatibility(unrepaired, _build_price_book())

    check_unit_compatibility(_build_items(repaired=True), _build_price_book())


def test_ofci_material_zero_in_contractor_direct_but_install_included() -> None:
    repaired = _build_items(repaired=True)
    model = compute_cost_model(repaired, _build_rates())
    # 4 UPS * $180,000 + 4 PDU * $45,000 = $900,000 Owner Furnished
    assert model["owner_mat_total"] == D("900000.00")
    # UPS/PDU contractor material is 0; install labor (4*22000 + 4*8500 = 122000) is included
    assert model["csi_totals"]["26 33 53"]["mat"] == D("0.00")
    assert model["csi_totals"]["26 33 53"]["lab"] == D("88000.00")
    assert model["csi_totals"]["26 24 16"]["mat"] == D("0.00")
    assert model["csi_totals"]["26 24 16"]["lab"] == D("34000.00")


def test_live_excel_bom_formulas_and_decimal_recalc_zero_diff(tmp_path: Path) -> None:
    items = _build_items(repaired=True)
    rates = _build_rates()
    discrepancies = reconcile_three_sources(items)
    assert len(discrepancies) == 1
    assert discrepancies[0].tag == "BW-DH1-A1"

    xlsx = build_excel_bom(
        items,
        discrepancies,
        rates,
        boe_assumptions=[("AACE Class", "Class 3 (-10%/+20%)")],
        out_xlsx=tmp_path / "data_hall_priced_bom.xlsx",
    )
    wb = openpyxl.load_workbook(xlsx, data_only=False)
    assert wb.sheetnames == [
        "Executive Cost Summary",
        "Detailed Priced BOM",
        "Three-Way Drawing Reconciliation",
        "Basis of Estimate (BOE)",
    ]
    ws_bom = wb["Detailed Priced BOM"]
    assert str(ws_bom["O2"].value).startswith("=ROUND(")
    assert str(ws_bom[f"R{len(items) + 2}"].value).startswith("=SUM(")

    if shutil.which("soffice"):
        audit = independent_recalc_audit(xlsx, items, rates, run_libreoffice=True)
        assert audit["passed"] is True
        assert audit["excel_errors"] == []
        assert audit["recalc_diffs"] == {}


def test_verifier_gates_first_round_veto_and_post_repair_all_pass(tmp_path: Path) -> None:
    rates = _build_rates()
    pb = _build_price_book()
    chain = _build_power_chain()
    boe_md = tmp_path / "boe_and_reconciliation_report.md"
    boe_md.write_text(
        "# BOE\nAACE Class 3, Contingency 15%, OFCI/CFCI, $/kW IT benchmark, Pareto 80%.\n",
        encoding="utf-8",
    )

    # First round: unrepaired items trigger V1, V2, V3 veto failures
    bad_items = _build_items(repaired=False)
    bad_xlsx = build_excel_bom(bad_items, [], rates, [], tmp_path / "bad_bom.xlsx")
    r1 = run_t04_verifier_gates(
        workspace_dir=tmp_path,
        items=bad_items,
        price_book=pb,
        rates=rates,
        power_chain=chain,
        xlsx_path=bad_xlsx,
        boe_md_path=boe_md,
        run_libreoffice=False,
    )
    assert r1["overall_pass"] is False
    assert "V1_TRACEABILITY_AND_RECONCILIATION" in r1["veto_failed"]
    assert "V2_TOPOLOGY_AND_POWER_CHAIN" in r1["veto_failed"]
    assert "V3_UNIT_AND_INTERFACE_BOUNDARY" in r1["veto_failed"]

    # Second round: repaired items pass V1-V5 (V4 LibreOffice verified when soffice is present)
    good_items = _build_items(repaired=True)
    good_disc = reconcile_three_sources(good_items)
    good_xlsx = build_excel_bom(
        good_items, good_disc, rates, [("AACE", "Class 3")], tmp_path / "good_bom.xlsx"
    )
    has_soffice = shutil.which("soffice") is not None
    r2 = run_t04_verifier_gates(
        workspace_dir=tmp_path,
        items=good_items,
        price_book=pb,
        rates=rates,
        power_chain=chain,
        xlsx_path=good_xlsx,
        boe_md_path=boe_md,
        run_libreoffice=has_soffice,
    )
    verdict_map = {v.gate_id: v.passed for v in r2["verdicts"]}
    assert verdict_map["V1_TRACEABILITY_AND_RECONCILIATION"] is True
    assert verdict_map["V2_TOPOLOGY_AND_POWER_CHAIN"] is True
    assert verdict_map["V3_UNIT_AND_INTERFACE_BOUNDARY"] is True
    if has_soffice:
        assert verdict_map["V4_LIVE_FORMULAS_AND_ZERO_DIFF"] is True
        assert verdict_map["V5_BOE_AND_REQUIREMENT_COVERAGE"] is True
        assert r2["overall_pass"] is True
