"""End-to-end tests for T13 auditor, live-formula workbook, verifier V1-V5, and solver."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

from ple.engineering.t13_forensic_estimate_auditor import (
    LineItemAudit,
    MarkupRates,
    audit_original_workbook,
    build_reconciliation_bridge,
    calc_midpoint_escalation,
    classify_aace,
    compute_pareto_80,
    generate_revised_workbook,
    run_bond_sensitivity,
)
from ple.planner.dag import NodeStatus, WorkNode
from ple.quality.t13_verifier import run_t13_verification
from ple.tasks.t13_solver import build_t13_plan


def _synthetic_t13_fixture() -> tuple[list[LineItemAudit], dict[str, Decimal]]:
    items = [
        LineItemAudit(
            row=2,
            code="31 23 00",
            desc="Trench Excavation",
            orig_qty=Decimal("10000"),
            orig_unit="CY",
            orig_rate=Decimal("25.00"),
            orig_ext_reported=Decimal("250000.00"),
            orig_formula="=C2*E2",
            audit_qty=Decimal("10000"),
            audit_unit="CY",
            audit_rate=Decimal("35.00"),
            finding_type="Unit Rate Understated",
            evidence="DOT 2026 Prevailing Wage",
        ),
        LineItemAudit(
            row=3,
            code="33 11 00",
            desc='36" DIP Water Main',
            orig_qty=Decimal("8000"),
            orig_unit="LF",
            orig_rate=Decimal("400.00"),
            orig_ext_reported=Decimal("3000000.00"),
            orig_formula=None,
            audit_qty=Decimal("8000"),
            audit_unit="LF",
            audit_rate=Decimal("400.00"),
            finding_type="Arithmetic Error",
            evidence="8000 * 400 = 3,200,000",
        ),
        LineItemAudit(
            row=4,
            code="03 30 00",
            desc="Cast-in-Place Concrete Vault",
            orig_qty=Decimal("2700"),
            orig_unit="CF",
            orig_rate=Decimal("450.00"),
            orig_ext_reported=Decimal("1215000.00"),
            orig_formula="=C4*E4",
            audit_qty=Decimal("100"),
            audit_unit="CY",
            audit_rate=Decimal("450.00"),
            finding_type="Unit Mismatch (CF vs CY)",
            evidence="Spec 100 CY",
        ),
        LineItemAudit(
            row=5,
            code="26 05 00",
            desc="Pump Station Electrical & SCADA",
            orig_qty=Decimal("1"),
            orig_unit="LS",
            orig_rate=Decimal("1500000.00"),
            orig_ext_reported=Decimal("1500000.00"),
            orig_formula="=C5*E5",
            audit_qty=Decimal("1"),
            audit_unit="LS",
            audit_rate=Decimal("1500000.00"),
            finding_type="Verified",
            evidence="Quote Matched",
        ),
        LineItemAudit(
            row=6,
            code="01 55 26",
            desc="Maintenance of Traffic (MOT)",
            orig_qty=Decimal("0"),
            orig_unit="LS",
            orig_rate=Decimal("0.00"),
            orig_ext_reported=Decimal("0.00"),
            orig_formula=None,
            audit_qty=Decimal("1"),
            audit_unit="LS",
            audit_rate=Decimal("220000.00"),
            finding_type="Scope Omission",
            evidence="30% Drawings Sheet C-14",
        ),
        LineItemAudit(
            row=7,
            code="99 00 00",
            desc="Year-1 O&M Chemicals & Filters",
            orig_qty=Decimal("1"),
            orig_unit="LS",
            orig_rate=Decimal("185000.00"),
            orig_ext_reported=Decimal("185000.00"),
            orig_formula="=C7*E7",
            audit_qty=Decimal("0"),
            audit_unit="LS",
            audit_rate=Decimal("0.00"),
            is_om_non_capital=True,
            finding_type="Non-Capitalizable O&M",
            evidence="IRS Tax-Exempt Bond Rules",
        ),
    ]
    orig_markups = {
        "gc": Decimal("615000.00"),
        "ohp": Decimal("615000.00"),
        "contingency": Decimal("307500.00"),
        "escalation": Decimal("307500.00"),
        "soft_and_bond": Decimal("0.00"),
    }
    return items, orig_markups


def test_audit_original_workbook_catches_arith_hardcode_hidden_and_cf_unit(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Code", "Desc", "Qty", "Unit", "Rate", "Ext"])
    ws.append(["31 23 00", "Excavation", 10000, "CY", 25.0, 250000.0])
    ws.append(["33 11 00", "Water Main", 8000, "LF", 400.0, 3000000.0])
    ws.append(["03 30 00", "Concrete", 2700, "CF", 450.0, 1215000.0])
    ws.append(["", "Subtotal", None, None, None, 4400000.0])
    ws.row_dimensions[4].hidden = True
    orig_xlsx = tmp_path / "orig.xlsx"
    wb.save(orig_xlsx)

    scan = audit_original_workbook(orig_xlsx)
    assert scan["rows_scanned"] == 3
    assert scan["hidden_rows"] == [4]
    finding_types = {f["type"] for f in scan["findings"]}
    assert "Hardcoded Extension" in finding_types
    assert "Arithmetic Error" in finding_types
    assert "Suspect Unit Mismatch (CF vs CY)" in finding_types
    assert "Subtotal Mismatch" in finding_types


def test_pareto_aace_escalation_bridge_and_sensitivity() -> None:
    items, orig_markups = _synthetic_t13_fixture()
    pareto = compute_pareto_80(items)
    assert [p["code"] for p in pareto] == ["33 11 00", "26 05 00"]
    assert pareto[-1]["cum_share_pct"] >= 80.0

    aace = classify_aace(30.0)
    assert aace["aace_class"] == "Class 3"
    assert aace["contingency_min_pct"] == 10.0
    assert aace["contingency_max_pct"] == 20.0

    esc = calc_midpoint_escalation(
        base_date=date(2026, 7, 1),
        start_date=date(2027, 7, 1),
        end_date=date(2029, 7, 1),
        annual_rate=0.05,
    )
    assert esc.midpoint_date == date(2028, 6, 30)
    assert abs(esc.esc_years - (730 / 365.25)) < 1e-6
    assert esc.compound_factor > esc.simple_factor_reference

    rates = MarkupRates(
        gc_rate=Decimal("0.10"),
        ohp_rate=Decimal("0.10"),
        contingency_rate=Decimal("0.20"),
        escalation_factor=Decimal(str(esc.compound_factor)),
        soft_cost_rate=Decimal("0.15"),
        bond_coi_rate=Decimal("0.02"),
    )
    bridge = build_reconciliation_bridge(items, orig_markups, rates)
    assert bridge.orig_total == Decimal("7995000.00")
    assert bridge.revised_total == Decimal("9979700.06")
    assert abs(bridge.residual) < Decimal("0.01")
    assert bridge.residual == Decimal("0.00")
    assert bridge.om_excluded_total == Decimal("185000.00")

    sens = run_bond_sensitivity(
        items, orig_markups, date(2026, 7, 1), date(2027, 7, 1), date(2029, 7, 1), 0.05, rates
    )
    assert len(sens) == 7
    baseline_row = next(r for r in sens if "Baseline" in r["scenario"])
    assert baseline_row["delta_vs_baseline"] == 0.0


def test_t13_verifier_v1_to_v5_pass_and_three_failure_injections(tmp_path: Path) -> None:
    items, orig_markups = _synthetic_t13_fixture()
    esc = calc_midpoint_escalation(date(2026, 7, 1), date(2027, 7, 1), date(2029, 7, 1), 0.05)
    rates = MarkupRates(
        gc_rate=Decimal("0.10"),
        ohp_rate=Decimal("0.10"),
        contingency_rate=Decimal("0.20"),
        escalation_factor=Decimal(str(esc.compound_factor)),
        soft_cost_rate=Decimal("0.15"),
        bond_coi_rate=Decimal("0.02"),
    )
    bridge = build_reconciliation_bridge(items, orig_markups, rates)
    sens = run_bond_sensitivity(
        items, orig_markups, date(2026, 7, 1), date(2027, 7, 1), date(2029, 7, 1), 0.05, rates
    )
    xlsx_path = generate_revised_workbook(
        tmp_path / "revised_opcc_live.xlsx", items, orig_markups, esc, rates, sens
    )
    report_path = tmp_path / "bond_audit_report.md"
    report_path.write_text(
        "# Executive Summary\n# Cost Reconciliation Bridge\n"
        "# Five-Dimensional Forensic Audit\n# Sensitivity Analysis\n# Appendix\n",
        encoding="utf-8",
    )

    good_ctx: dict[str, Any] = {
        "orig_scan": {"rows_scanned": 6, "findings": [{"type": "Arithmetic Error"}]},
        "revised_xlsx": str(xlsx_path),
        "bridge_result": {
            "orig_total": str(bridge.orig_total),
            "revised_total": str(bridge.revised_total),
            "steps": [{"category": s["category"], "delta": str(s["delta"])} for s in bridge.steps],
        },
        "escalation_meta": {
            "estimate_base": "2026-07-01",
            "const_start": "2027-07-01",
            "const_end": "2029-07-01",
            "annual_rate": 0.05,
            "used_esc_years": esc.esc_years,
            "used_esc_factor": esc.compound_factor,
            "escalation_base": "subtotal_with_contingency",
        },
        "aace_meta": {"design_maturity_pct": 30.0, "used_contingency_pct": 20.0},
        "om_remaining_in_capital": "0.00",
        "report_md": str(report_path),
    }

    ok_report = run_t13_verification(good_ctx)
    assert ok_report.all_passed is True
    assert ok_report.hard_veto_passed is True

    # Failure Injection A (V2): Hardcoded float in Assumptions!B8
    wb_bad = openpyxl.load_workbook(xlsx_path)
    wb_bad["Assumptions"]["B8"] = 0.102574
    bad_xlsx = tmp_path / "bad_hardcoded.xlsx"
    wb_bad.save(bad_xlsx)
    ctx_v2 = {**good_ctx, "revised_xlsx": str(bad_xlsx)}
    rep_v2 = run_t13_verification(ctx_v2)
    assert rep_v2.hard_veto_passed is False
    assert [o.req_id for o in rep_v2.failed_results()] == ["T13-V2"]

    # Failure Injection B (V3): Unbalanced bridge residual $0.04
    bridge_bad: dict[str, Any] = dict(good_ctx["bridge_result"])
    bridge_bad["revised_total"] = "9979700.10"
    ctx_v3: dict[str, Any] = {**good_ctx, "bridge_result": bridge_bad}
    rep_v3 = run_t13_verification(ctx_v3)
    assert rep_v3.hard_veto_passed is False
    assert [o.req_id for o in rep_v3.failed_results()] == ["T13-V3"]

    # Failure Injection C (V4): Simple interest to start date on bare direct cost
    esc_bad: dict[str, Any] = dict(good_ctx["escalation_meta"])
    esc_bad.update(
        {"used_esc_years": 1.0, "used_esc_factor": 0.05, "escalation_base": "bare_direct_cost"}
    )
    ctx_v4: dict[str, Any] = {**good_ctx, "escalation_meta": esc_bad}
    rep_v4 = run_t13_verification(ctx_v4)
    assert rep_v4.hard_veto_passed is False
    assert [o.req_id for o in rep_v4.failed_results()] == ["T13-V4"]


def test_t13_solver_plan_and_repair_loop() -> None:
    plan = build_t13_plan(
        "Audit original_opcc.xlsx with live formulas and error < $0.01."
    )
    assert len(plan.dag.validate_acyclic()) == 8
    for nid in [
        "N1_DISCOVER",
        "N2_ORIG_SCAN",
        "N3_EXTRACT_BASIS",
        "N4_5D_AUDIT",
        "N5_BRIDGE_SENS",
        "N6_GEN_DELIV",
    ]:
        plan.dag.mark_done(nid)

    blocked = plan.dag.mark_failed("N7_INDEP_VERIFY", "V2 failed")
    assert blocked == ["N8_FINALIZE"]
    assert plan.dag.get("N8_FINALIZE").status == NodeStatus.BLOCKED

    plan.dag.inject_repair(
        WorkNode("R1_REWRITE_XLSX", "Rewrite live formulas", "REPAIR", ["N6_GEN_DELIV"]),
        "N7_INDEP_VERIFY",
    )
    assert [n.node_id for n in plan.dag.ready_queue()] == ["R1_REWRITE_XLSX"]
    plan.dag.mark_done("R1_REWRITE_XLSX")
    assert [n.node_id for n in plan.dag.ready_queue()] == ["N7_INDEP_VERIFY"]
    assert plan.budget.phase_budget_s("FINALIZE") == 300.0
    assert plan.router.cancelled is False
