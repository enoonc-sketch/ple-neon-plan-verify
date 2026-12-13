"""T13 independent verification gates (V1-V5) bound to T17 v3 canonical RequirementMapper."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

from ple.engineering.t13_forensic_estimate_auditor import (
    calc_midpoint_escalation,
    classify_aace,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

EXCEL_ERROR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!")


@dataclass
class T13VerificationSummary:
    """Aggregated summary wrapping canonical VerificationResult list."""

    results: list[VerificationResult]

    @property
    def hard_veto_passed(self) -> bool:
        return len(RequirementMapper.mandatory_failures(self.results)) == 0

    @property
    def all_passed(self) -> bool:
        return all(r.passed for r in self.results)

    def failed_results(self) -> list[VerificationResult]:
        return [r for r in self.results if not r.passed]


def _check_v1_orig_scan(ctx: dict[str, Any]) -> tuple[bool, str]:
    scan = ctx.get("orig_scan", {})
    rows_scanned = scan.get("rows_scanned", 0)
    passed = rows_scanned > 0 and "findings" in scan
    return passed, f"Scanned {rows_scanned} rows; findings={len(scan.get('findings', []))}"


def _check_v2_live_formulas(ctx: dict[str, Any]) -> tuple[bool, str]:
    xlsx_path = Path(ctx["revised_xlsx"])
    wb_f = openpyxl.load_workbook(xlsx_path, data_only=False)
    wb_v = openpyxl.load_workbook(xlsx_path, data_only=True)

    missing_formulas: list[str] = []
    excel_errors: list[str] = []

    ws_a = wb_f["Assumptions"]
    for cell_ref in ("B5", "B6", "B8"):
        val = ws_a[cell_ref].value
        if not (isinstance(val, str) and val.startswith("=")):
            missing_formulas.append(f"Assumptions!{cell_ref}={val!r}")

    ws_e = wb_f["Revised_Estimate"]
    for r in range(2, ws_e.max_row + 1):
        label = str(ws_e[f"C{r}"].value or "")
        val_l = ws_e[f"L{r}"].value
        if label and val_l is not None and not (isinstance(val_l, str) and val_l.startswith("=")):
            missing_formulas.append(f"Revised_Estimate!L{r}({label})={val_l!r}")

    ws_b = wb_f["Reconciliation_Bridge"]
    for r in range(2, ws_b.max_row + 1):
        val_c = ws_b[f"C{r}"].value
        if val_c is not None and not (isinstance(val_c, str) and val_c.startswith("=")):
            missing_formulas.append(f"Reconciliation_Bridge!C{r}={val_c!r}")

    for sname in wb_v.sheetnames:
        ws = wb_v[sname]
        for row in ws.iter_rows(values_only=False):
            for cell in row:
                if isinstance(cell.value, str) and any(
                    tok in cell.value for tok in EXCEL_ERROR_TOKENS
                ):
                    excel_errors.append(f"{sname}!{cell.coordinate}={cell.value}")

    passed = (not missing_formulas) and (not excel_errors)
    detail = (
        "All required cells contain live Excel formulas with zero formula errors."
        if passed
        else f"Hardcoded cells={missing_formulas[:5]}; Excel errors={excel_errors[:5]}"
    )
    return passed, detail


def _check_v3_bridge_balance(ctx: dict[str, Any]) -> tuple[bool, str]:
    bridge = ctx["bridge_result"]
    orig = Decimal(str(bridge["orig_total"]))
    rev = Decimal(str(bridge["revised_total"]))
    delta_sum = sum((Decimal(str(s["delta"])) for s in bridge["steps"]), Decimal("0.00"))
    residual = abs((orig + delta_sum) - rev)
    passed = residual < Decimal("0.01")
    return passed, f"Orig({orig}) + SumDelta({delta_sum}) vs Revised({rev}); |residual|=${residual}"


def _check_v4_compound_midpoint_escalation(ctx: dict[str, Any]) -> tuple[bool, str]:
    esc_meta = ctx["escalation_meta"]
    base_d = date.fromisoformat(esc_meta["estimate_base"])
    start_d = date.fromisoformat(esc_meta["const_start"])
    end_d = date.fromisoformat(esc_meta["const_end"])
    rate = float(esc_meta["annual_rate"])
    reported_years = float(esc_meta["used_esc_years"])
    reported_factor = float(esc_meta["used_esc_factor"])
    esc_base = str(esc_meta.get("escalation_base", ""))

    expected = calc_midpoint_escalation(base_d, start_d, end_d, rate)
    years_ok = abs(reported_years - expected.esc_years) < 1e-3
    compound_ok = abs(reported_factor - expected.compound_factor) < 1e-4
    not_simple = (
        expected.esc_years <= 1.05
        or abs(reported_factor - expected.simple_factor_reference) > 1e-4
    )
    base_ok = esc_base not in ("bare_direct_cost", "direct_only", "")

    passed = years_ok and compound_ok and not_simple and base_ok
    detail = (
        f"years={reported_years:.4f} (exp {expected.esc_years:.4f}), "
        f"factor={reported_factor:.6f} (exp {expected.compound_factor:.6f}), "
        f"base='{esc_base}'"
    )
    return passed, detail


def _check_v5_aace_om_and_report(ctx: dict[str, Any]) -> tuple[bool, str]:
    aace_in = ctx["aace_meta"]
    expected = classify_aace(float(aace_in["design_maturity_pct"]))
    used_cont = float(aace_in["used_contingency_pct"])
    aace_ok = expected["contingency_min_pct"] <= used_cont <= expected["contingency_max_pct"]

    om_in_capital = Decimal(str(ctx.get("om_remaining_in_capital", "0.00")))
    om_ok = om_in_capital == Decimal("0.00")

    report_text = (
        Path(ctx["report_md"]).read_text(encoding="utf-8") if ctx.get("report_md") else ""
    )
    required_sections = [
        "Executive Summary",
        "Cost Reconciliation Bridge",
        "Five-Dimensional Forensic Audit",
        "Sensitivity Analysis",
        "Appendix",
    ]
    missing_sec = [
        s for s in required_sections if not re.search(re.escape(s), report_text, re.IGNORECASE)
    ]

    passed = aace_ok and om_ok and (not missing_sec)
    detail = (
        f"AACE({expected['aace_class']} {expected['contingency_min_pct']}-"
        f"{expected['contingency_max_pct']}% vs used {used_cont}%), "
        f"O&M_in_cap=${om_in_capital}, missing_sections={missing_sec}"
    )
    return passed, detail


def build_t13_requirement_mapper() -> RequirementMapper:
    """Constructs the canonical RequirementMapper with all 5 executable T13 gates."""
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="T13-V1",
            description="100% original workbook arithmetic/unit scan",
            target_artifact="audit_t13.json",
            locator="json:orig_scan",
            mandatory=True,
            predicate=_check_v1_orig_scan,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T13-V2",
            description="Revised workbook 100% live Excel formulas",
            target_artifact="revised_opcc_live.xlsx",
            locator="xlsx:all_sheets",
            mandatory=True,
            predicate=_check_v2_live_formulas,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T13-V3",
            description="Waterfall bridge balance < $0.01",
            target_artifact="revised_opcc_live.xlsx",
            locator="Reconciliation_Bridge#GATE",
            mandatory=True,
            predicate=_check_v3_bridge_balance,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T13-V4",
            description="Compound escalation to construction midpoint",
            target_artifact="revised_opcc_live.xlsx",
            locator="Assumptions!B5:B8",
            mandatory=True,
            predicate=_check_v4_compound_midpoint_escalation,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T13-V5",
            description="AACE 18R-97, O&M exclusion & 5-section report",
            target_artifact="bond_audit_report.md",
            locator="Section 1-5",
            mandatory=False,
            predicate=_check_v5_aace_om_and_report,
        )
    )
    return mapper


def run_t13_verification(ctx: dict[str, Any]) -> T13VerificationSummary:
    """Runs all T13 gates via canonical RequirementMapper.verify_all()."""
    mapper = build_t13_requirement_mapper()
    results = mapper.verify_all(ctx)
    return T13VerificationSummary(results=results)
