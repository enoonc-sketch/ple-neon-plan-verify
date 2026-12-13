"""T13 forensic estimate auditor, midpoint escalation, waterfall bridge, and live-formula Excel."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

TWOPLACES = Decimal("0.01")


def q2(val: float | Decimal) -> Decimal:
    """Quantizes a numeric value to 2 decimal places using HALF_UP rounding."""
    return Decimal(str(val)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# AACE International 18R-97 Classification Matrix
# ---------------------------------------------------------------------------
AACE_MATRIX: list[tuple[str, float, float, float, float]] = [
    ("Class 5", 0.0, 2.0, 30.0, 50.0),
    ("Class 4", 2.0, 15.0, 20.0, 30.0),
    ("Class 3", 15.0, 40.0, 10.0, 20.0),
    ("Class 2", 40.0, 75.0, 5.0, 15.0),
    ("Class 1", 75.0, 100.0, 3.0, 10.0),
]


def classify_aace(design_maturity_pct: float) -> dict[str, Any]:
    """Maps design maturity percentage to AACE 18R-97 class and contingency range."""
    for cls, lo, hi, c_lo, c_hi in AACE_MATRIX:
        if lo <= design_maturity_pct <= hi:
            rec = (
                c_hi
                if design_maturity_pct <= (lo + hi) / 2
                else round((c_lo + c_hi) / 2, 1)
            )
            return {
                "aace_class": cls,
                "design_maturity_pct": design_maturity_pct,
                "contingency_min_pct": c_lo,
                "contingency_max_pct": c_hi,
                "recommended_contingency_pct": rec,
            }
    raise ValueError(f"Invalid design_maturity_pct: {design_maturity_pct}")


# ---------------------------------------------------------------------------
# Escalation to Construction Midpoint (Compound)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EscalationResult:
    """Computed midpoint escalation span and compound/simple factors."""

    base_date: date
    const_start: date
    const_end: date
    midpoint_date: date
    esc_years: float
    annual_rate: float
    compound_factor: float
    simple_factor_reference: float
    method: str


def calc_midpoint_escalation(
    base_date: date,
    start_date: date,
    end_date: date,
    annual_rate: float,
    cashflow_weights: Sequence[tuple[date, float]] | None = None,
) -> EscalationResult:
    """Computes compound escalation from estimate base date to construction midpoint."""
    if end_date < start_date:
        raise ValueError("const_end must be >= const_start")
    if annual_rate < 0:
        raise ValueError("annual_rate must be non-negative")

    if cashflow_weights:
        total_w = sum(w for _, w in cashflow_weights)
        if total_w <= 0:
            raise ValueError("cashflow_weights sum must be > 0")
        weighted_days = (
            sum(((d - base_date).days * w) for d, w in cashflow_weights) / total_w
        )
        mid_date = base_date + timedelta(days=weighted_days)
        esc_years = weighted_days / 365.25
        method = "cashflow_weighted_midpoint"
    else:
        half_span_days = (end_date - start_date).days / 2.0
        mid_date = start_date + timedelta(days=half_span_days)
        esc_years = (mid_date - base_date).days / 365.25
        method = "geometric_midpoint"

    compound_factor = (1.0 + annual_rate) ** esc_years - 1.0
    simple_factor = annual_rate * esc_years
    return EscalationResult(
        base_date=base_date,
        const_start=start_date,
        const_end=end_date,
        midpoint_date=mid_date,
        esc_years=esc_years,
        annual_rate=annual_rate,
        compound_factor=compound_factor,
        simple_factor_reference=simple_factor,
        method=method,
    )


# ---------------------------------------------------------------------------
# Forensic Workbook Scanner (Original Estimate)
# ---------------------------------------------------------------------------
@dataclass
class LineItemAudit:
    """Single audited line item comparing original vs audited values."""

    row: int
    code: str
    desc: str
    orig_qty: Decimal
    orig_unit: str
    orig_rate: Decimal
    orig_ext_reported: Decimal
    orig_formula: str | None
    audit_qty: Decimal
    audit_unit: str
    audit_rate: Decimal
    is_om_non_capital: bool = False
    finding_type: str = "Verified"
    evidence: str = ""

    @property
    def orig_ext_recalc(self) -> Decimal:
        return q2(self.orig_qty * self.orig_rate)

    @property
    def arith_delta(self) -> Decimal:
        return self.orig_ext_recalc - self.orig_ext_reported

    @property
    def scope_qty_delta(self) -> Decimal:
        if self.is_om_non_capital:
            return Decimal("0.00")
        if self.orig_qty == 0 and self.audit_qty > 0:
            return q2(self.audit_qty * self.audit_rate)
        return q2((self.audit_qty - self.orig_qty) * self.orig_rate)

    @property
    def unit_rate_delta(self) -> Decimal:
        if self.is_om_non_capital or (self.orig_qty == 0 and self.audit_qty > 0):
            return Decimal("0.00")
        return q2(self.audit_qty * (self.audit_rate - self.orig_rate))

    @property
    def om_exclusion_delta(self) -> Decimal:
        return -self.orig_ext_recalc if self.is_om_non_capital else Decimal("0.00")

    @property
    def audit_ext_capital(self) -> Decimal:
        if self.is_om_non_capital:
            return Decimal("0.00")
        return q2(self.audit_qty * self.audit_rate)


def audit_original_workbook(
    xlsx_path: Path,
    sheet_name: str | None = None,
    col_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Programmatically scans an original Excel OPCC workbook for arithmetic and unit defects."""
    cmap = col_map or {
        "code": "A",
        "desc": "B",
        "qty": "C",
        "unit": "D",
        "rate": "E",
        "ext": "F",
    }
    wb_f = openpyxl.load_workbook(xlsx_path, data_only=False)
    wb_v = openpyxl.load_workbook(xlsx_path, data_only=True)
    sname = sheet_name or wb_f.sheetnames[0]
    ws_f, ws_v = wb_f[sname], wb_v[sname]

    findings: list[dict[str, Any]] = []
    hidden_rows: list[int] = []
    rows_parsed: list[dict[str, Any]] = []
    detail_sum = Decimal("0.00")
    stated_subtotal: Decimal | None = None

    for r in range(2, ws_f.max_row + 1):
        if ws_f.row_dimensions[r].hidden:
            hidden_rows.append(r)

        code = ws_v[f"{cmap['code']}{r}"].value
        desc = ws_v[f"{cmap['desc']}{r}"].value
        qty = ws_v[f"{cmap['qty']}{r}"].value
        unit = ws_v[f"{cmap['unit']}{r}"].value
        rate = ws_v[f"{cmap['rate']}{r}"].value
        ext_val = ws_v[f"{cmap['ext']}{r}"].value
        ext_raw = ws_f[f"{cmap['ext']}{r}"].value

        if isinstance(desc, str) and "subtotal" in desc.lower():
            if isinstance(ext_val, (int, float)):
                stated_subtotal = q2(ext_val)
            if not (isinstance(ext_raw, str) and ext_raw.startswith("=")):
                findings.append({"row": r, "type": "Hardcoded Subtotal", "raw": ext_raw})
            continue

        if qty is None or rate is None or ext_val is None:
            continue

        d_qty, d_rate, d_ext = q2(qty), q2(rate), q2(ext_val)
        recalc = q2(d_qty * d_rate)
        detail_sum += d_ext

        is_formula = isinstance(ext_raw, str) and ext_raw.startswith("=")
        if not is_formula:
            findings.append({"row": r, "type": "Hardcoded Extension", "reported": str(d_ext)})
        if abs(recalc - d_ext) >= Decimal("0.01"):
            findings.append(
                {
                    "row": r,
                    "type": "Arithmetic Error",
                    "reported": str(d_ext),
                    "recalculated": str(recalc),
                    "delta": str(recalc - d_ext),
                }
            )
        if isinstance(unit, str) and unit.strip().upper() == "CF" and d_rate > Decimal("100.00"):
            findings.append(
                {
                    "row": r,
                    "type": "Suspect Unit Mismatch (CF vs CY)",
                    "unit": unit,
                    "rate": str(d_rate),
                }
            )

        rows_parsed.append(
            {
                "row": r,
                "code": str(code or ""),
                "desc": str(desc or ""),
                "orig_qty": float(d_qty),
                "orig_unit": str(unit or ""),
                "orig_rate": float(d_rate),
                "orig_ext": float(d_ext),
                "orig_formula": ext_raw if is_formula else None,
            }
        )

    subtotal_delta = (
        (detail_sum - stated_subtotal) if stated_subtotal is not None else Decimal("0.00")
    )
    if stated_subtotal is not None and abs(subtotal_delta) >= Decimal("0.01"):
        findings.append(
            {
                "row": -1,
                "type": "Subtotal Mismatch",
                "stated": str(stated_subtotal),
                "actual_sum": str(detail_sum),
                "delta": str(subtotal_delta),
            }
        )

    return {
        "sheet": sname,
        "rows_scanned": len(rows_parsed),
        "hidden_rows": hidden_rows,
        "detail_sum": float(detail_sum),
        "stated_subtotal": float(stated_subtotal) if stated_subtotal is not None else None,
        "subtotal_delta": float(subtotal_delta),
        "findings": findings,
        "rows": rows_parsed,
    }


def compute_pareto_80(items: Sequence[LineItemAudit]) -> list[dict[str, Any]]:
    """Identifies top cost drivers accounting for >= 80% of audited capital direct cost."""
    capital_items = [i for i in items if not i.is_om_non_capital and i.audit_ext_capital > 0]
    total = sum((i.audit_ext_capital for i in capital_items), Decimal("0.00"))
    if total == 0:
        return []
    ranked = sorted(capital_items, key=lambda x: x.audit_ext_capital, reverse=True)
    cum = Decimal("0.00")
    pareto: list[dict[str, Any]] = []
    for item in ranked:
        share = float(item.audit_ext_capital / total)
        cum += item.audit_ext_capital
        pareto.append(
            {
                "row": item.row,
                "code": item.code,
                "desc": item.desc,
                "audit_ext": float(item.audit_ext_capital),
                "share_pct": round(share * 100.0, 2),
                "cum_share_pct": round(float(cum / total) * 100.0, 2),
            }
        )
        if float(cum / total) >= 0.80:
            break
    return pareto


# ---------------------------------------------------------------------------
# Cascading Cost Model & Strictly Balanced Reconciliation Bridge
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MarkupRates:
    """Cascading markup, contingency, escalation, soft cost, and bond COI rates."""

    gc_rate: Decimal
    ohp_rate: Decimal
    contingency_rate: Decimal
    escalation_factor: Decimal
    soft_cost_rate: Decimal
    bond_coi_rate: Decimal


@dataclass
class BridgeResult:
    """Strictly balanced cost reconciliation waterfall bridge output."""

    orig_total: Decimal
    revised_total: Decimal
    steps: list[dict[str, Any]]
    residual: Decimal
    audited_breakdown: dict[str, Decimal]
    om_excluded_total: Decimal


def build_reconciliation_bridge(
    items: Sequence[LineItemAudit],
    orig_markups_dollars: dict[str, Decimal],
    audited_rates: MarkupRates,
) -> BridgeResult:
    """Builds a strictly balanced sequential reconciliation waterfall (|residual| < $0.01)."""
    orig_direct = sum((i.orig_ext_reported for i in items), Decimal("0.00"))
    orig_gc = orig_markups_dollars.get("gc", Decimal("0.00"))
    orig_ohp = orig_markups_dollars.get("ohp", Decimal("0.00"))
    orig_cont = orig_markups_dollars.get("contingency", Decimal("0.00"))
    orig_esc = orig_markups_dollars.get("escalation", Decimal("0.00"))
    orig_soft = orig_markups_dollars.get("soft_and_bond", Decimal("0.00"))
    orig_total = orig_direct + orig_gc + orig_ohp + orig_cont + orig_esc + orig_soft

    d_arith = sum((i.arith_delta for i in items), Decimal("0.00"))
    d_scope = sum((i.scope_qty_delta for i in items), Decimal("0.00"))
    d_rate = sum((i.unit_rate_delta for i in items), Decimal("0.00"))
    d_om = sum((i.om_exclusion_delta for i in items), Decimal("0.00"))

    audited_direct = orig_direct + d_arith + d_scope + d_rate + d_om
    direct_check = sum((i.audit_ext_capital for i in items), Decimal("0.00"))
    if abs(audited_direct - direct_check) >= Decimal("0.01"):
        raise ValueError(f"Direct cost bridge mismatch: {audited_direct} vs {direct_check}")

    audited_gc = q2(audited_direct * audited_rates.gc_rate)
    audited_ohp = q2((audited_direct + audited_gc) * audited_rates.ohp_rate)
    sub_gc_ohp = audited_direct + audited_gc + audited_ohp

    audited_cont = q2(sub_gc_ohp * audited_rates.contingency_rate)
    sub_with_cont = sub_gc_ohp + audited_cont

    audited_esc = q2(sub_with_cont * audited_rates.escalation_factor)
    construction_cost = sub_with_cont + audited_esc

    audited_soft = q2(construction_cost * audited_rates.soft_cost_rate)
    audited_coi = q2((construction_cost + audited_soft) * audited_rates.bond_coi_rate)
    audited_soft_bond = audited_soft + audited_coi
    revised_total = construction_cost + audited_soft_bond

    d_markup_base = (audited_gc + audited_ohp) - (orig_gc + orig_ohp)
    d_cont = audited_cont - orig_cont
    d_esc = audited_esc - orig_esc
    d_soft_bond = audited_soft_bond - orig_soft

    steps: list[dict[str, Any]] = [
        {"category": "Δ_Arith", "label": "Arithmetic & Formula Corrections", "delta": d_arith},
        {
            "category": "Δ_Scope_Qty",
            "label": "Scope, Quantity & Unit Corrections",
            "delta": d_scope,
        },
        {"category": "Δ_UnitRate", "label": "Pareto Unit Rate & Prevailing Wage", "delta": d_rate},
        {"category": "Δ_OM_Exclusion", "label": "Non-Capitalizable O&M Stripped", "delta": d_om},
        {
            "category": "Δ_Markup_Base",
            "label": "Indirects Cascade (GC & OH&P)",
            "delta": d_markup_base,
        },
        {
            "category": "Δ_Contingency",
            "label": "AACE 18R-97 Contingency Alignment",
            "delta": d_cont,
        },
        {"category": "Δ_Escalation", "label": "Compound Escalation to Midpoint", "delta": d_esc},
        {
            "category": "Δ_Soft_Bond",
            "label": "Engineering Soft Costs & Bond COI",
            "delta": d_soft_bond,
        },
    ]

    bridge_sum = orig_total + sum((s["delta"] for s in steps), Decimal("0.00"))
    residual = revised_total - bridge_sum
    if abs(residual) >= Decimal("0.01"):
        raise ValueError(f"Bridge failed balance gate: residual={residual}")

    return BridgeResult(
        orig_total=orig_total,
        revised_total=revised_total,
        steps=steps,
        residual=residual,
        audited_breakdown={
            "direct_capital": audited_direct,
            "gc": audited_gc,
            "ohp": audited_ohp,
            "subtotal_gc_ohp": sub_gc_ohp,
            "contingency": audited_cont,
            "subtotal_with_cont": sub_with_cont,
            "escalation": audited_esc,
            "construction_cost": construction_cost,
            "soft_costs": audited_soft,
            "bond_coi": audited_coi,
            "total_project_cost": revised_total,
        },
        om_excluded_total=-d_om,
    )


# ---------------------------------------------------------------------------
# Sensitivity Stress Test for Bond Negotiation
# ---------------------------------------------------------------------------
def run_bond_sensitivity(
    items: Sequence[LineItemAudit],
    orig_markups_dollars: dict[str, Decimal],
    base_date: date,
    start_date: date,
    end_date: date,
    base_annual_esc_rate: float,
    base_rates: MarkupRates,
) -> list[dict[str, Any]]:
    """Runs multi-factor sensitivity scenarios for municipal bond authorization sizing."""
    scenarios = [
        ("Conservative Low (-5% Rate, -0.5% Esc)", -0.05, -0.005, 0),
        ("Audited Baseline (Recommended)", 0.0, 0.0, 0),
        ("Schedule Delay +6 Months", 0.0, 0.0, 183),
        ("Schedule Delay +12 Months", 0.0, 0.0, 365),
        ("Escalation Shock (+1.5%/yr)", 0.0, 0.015, 0),
        ("Market Heat (+10% Commodities & Rates)", 0.10, 0.0, 0),
        ("Combined Stress (+10% Rate, +1.5% Esc, +6m)", 0.10, 0.015, 183),
    ]
    base_bridge = build_reconciliation_bridge(items, orig_markups_dollars, base_rates)
    out: list[dict[str, Any]] = []

    for name, rate_mult, esc_delta, delay_days in scenarios:
        mod_items = [
            LineItemAudit(
                row=i.row,
                code=i.code,
                desc=i.desc,
                orig_qty=i.orig_qty,
                orig_unit=i.orig_unit,
                orig_rate=i.orig_rate,
                orig_ext_reported=i.orig_ext_reported,
                orig_formula=i.orig_formula,
                audit_qty=i.audit_qty,
                audit_unit=i.audit_unit,
                audit_rate=q2(i.audit_rate * Decimal(str(1.0 + rate_mult))),
                is_om_non_capital=i.is_om_non_capital,
                finding_type=i.finding_type,
                evidence=i.evidence,
            )
            for i in items
        ]
        esc_res = calc_midpoint_escalation(
            base_date=base_date,
            start_date=start_date + timedelta(days=delay_days),
            end_date=end_date + timedelta(days=delay_days),
            annual_rate=max(0.0, base_annual_esc_rate + esc_delta),
        )
        sc_rates = MarkupRates(
            gc_rate=base_rates.gc_rate,
            ohp_rate=base_rates.ohp_rate,
            contingency_rate=base_rates.contingency_rate,
            escalation_factor=Decimal(str(esc_res.compound_factor)),
            soft_cost_rate=base_rates.soft_cost_rate,
            bond_coi_rate=base_rates.bond_coi_rate,
        )
        br = build_reconciliation_bridge(mod_items, orig_markups_dollars, sc_rates)
        delta_pct = float(
            (br.revised_total - base_bridge.revised_total) / base_bridge.revised_total * 100
        )
        out.append(
            {
                "scenario": name,
                "esc_years": round(esc_res.esc_years, 4),
                "esc_factor_pct": round(esc_res.compound_factor * 100.0, 3),
                "total_project_cost": float(br.revised_total),
                "delta_vs_baseline": float(br.revised_total - base_bridge.revised_total),
                "delta_pct": round(delta_pct, 2),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Live-Formula Excel Deliverable Generator
# ---------------------------------------------------------------------------
def generate_revised_workbook(
    output_path: Path,
    items: Sequence[LineItemAudit],
    orig_markups_dollars: dict[str, Decimal],
    esc_res: EscalationResult,
    audited_rates: MarkupRates,
    sensitivity_rows: Sequence[dict[str, Any]],
) -> Path:
    """Generates Revised OPCC workbook with 100% live Excel formulas on all calculated cells."""
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(color="FFFFFF", bold=True)
    bold_font = Font(bold=True)
    currency_fmt = "$#,##0.00"
    pct_fmt = "0.00%"

    ws_a = wb.active
    assert ws_a is not None
    ws_a.title = "Assumptions"
    ws_a.append(["Parameter", "Value", "Formula / Basis"])
    ws_a.append(["Estimate Base Date", esc_res.base_date, "Input"])
    ws_a.append(["Construction Start Date", esc_res.const_start, "Input"])
    ws_a.append(["Construction End Date", esc_res.const_end, "Input"])
    ws_a.append(["Construction Midpoint Date", "=B3+(B4-B3)/2", "Live Midpoint Formula"])
    ws_a.append(["Escalation Span (Years)", "=(B5-B2)/365.25", "Live Year Span"])
    ws_a.append(["Annual Escalation Rate", esc_res.annual_rate, "Input"])
    ws_a.append(["Compound Escalation Factor", "=(1+B7)^B6-1", "Live Compound Formula"])
    ws_a.append(["General Conditions Rate", float(audited_rates.gc_rate), "Input"])
    ws_a.append(["OH&P Rate (Cascaded)", float(audited_rates.ohp_rate), "Input"])
    ws_a.append(["AACE Contingency Rate", float(audited_rates.contingency_rate), "AACE 18R-97"])
    ws_a.append(
        ["Soft Costs Rate", float(audited_rates.soft_cost_rate), "Engineering/CM/Permits"]
    )
    ws_a.append(
        ["Bond COI Rate", float(audited_rates.bond_coi_rate), "Municipal Bond Issuance"]
    )

    for r in (2, 3, 4, 5):
        ws_a[f"B{r}"].number_format = "yyyy-mm-dd"
    ws_a["B6"].number_format = "0.0000"
    for r in (7, 8, 9, 10, 11, 12, 13):
        ws_a[f"B{r}"].number_format = pct_fmt

    ws_e = wb.create_sheet("Revised_Estimate")
    headers = [
        "Orig Row",
        "CSI Code",
        "Description",
        "Orig Qty",
        "Orig Unit",
        "Orig Rate",
        "Orig Reported",
        "Audit Qty",
        "Audit Unit",
        "Audit Rate",
        "Capital?",
        "Audit Capital Ext",
        "Δ_Arith",
        "Δ_Scope_Qty",
        "Δ_UnitRate",
        "Δ_OM_Exclusion",
        "Finding",
        "Evidence",
    ]
    ws_e.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws_e.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    start_row = 2
    for idx, item in enumerate(items):
        r = start_row + idx
        cap_flag = "NO" if item.is_om_non_capital else "YES"
        scope_fml = (
            f'=IF(K{r}="NO",0,IF(AND(D{r}=0,H{r}>0),'
            f"ROUND(H{r}*J{r},2),ROUND((H{r}-D{r})*F{r},2)))"
        )
        rate_fml = f'=IF(OR(K{r}="NO",AND(D{r}=0,H{r}>0)),0,ROUND(H{r}*(J{r}-F{r}),2))'
        ws_e.append(
            [
                item.row,
                item.code,
                item.desc,
                float(item.orig_qty),
                item.orig_unit,
                float(item.orig_rate),
                float(item.orig_ext_reported),
                float(item.audit_qty),
                item.audit_unit,
                float(item.audit_rate),
                cap_flag,
                f'=IF(K{r}="YES",ROUND(H{r}*J{r},2),0)',
                f"=ROUND(D{r}*F{r},2)-G{r}",
                scope_fml,
                rate_fml,
                f'=IF(K{r}="NO",-ROUND(D{r}*F{r},2),0)',
                item.finding_type,
                item.evidence,
            ]
        )
        for col_let in ("F", "G", "J", "L", "M", "N", "O", "P"):
            ws_e[f"{col_let}{r}"].number_format = currency_fmt

    end_item_row = start_row + len(items) - 1
    tot_row = end_item_row + 1
    ws_e[f"C{tot_row}"] = "Direct Cost Subtotal"
    ws_e[f"C{tot_row}"].font = bold_font
    for col_let in ("G", "L", "M", "N", "O", "P"):
        ws_e[f"{col_let}{tot_row}"] = f"=SUM({col_let}{start_row}:{col_let}{end_item_row})"
        ws_e[f"{col_let}{tot_row}"].font = bold_font
        ws_e[f"{col_let}{tot_row}"].number_format = currency_fmt

    r_gc = tot_row + 2
    r_ohp = r_gc + 1
    r_sub1 = r_ohp + 1
    r_cont = r_sub1 + 1
    r_sub2 = r_cont + 1
    r_esc = r_sub2 + 1
    r_const = r_esc + 1
    r_soft = r_const + 1
    r_coi = r_soft + 1
    r_grand = r_coi + 1

    markup_rows: list[tuple[int, str, float | str, str]] = [
        (
            r_gc,
            "General Conditions",
            float(orig_markups_dollars.get("gc", Decimal("0.00"))),
            f"=ROUND(L{tot_row}*Assumptions!$B$9,2)",
        ),
        (
            r_ohp,
            "OH&P (Cascaded on Direct + GC)",
            float(orig_markups_dollars.get("ohp", Decimal("0.00"))),
            f"=ROUND((L{tot_row}+L{r_gc})*Assumptions!$B$10,2)",
        ),
        (
            r_sub1,
            "Subtotal (Direct + GC + OH&P)",
            f"=G{tot_row}+G{r_gc}+G{r_ohp}",
            f"=L{tot_row}+L{r_gc}+L{r_ohp}",
        ),
        (
            r_cont,
            "AACE Design/Construction Contingency",
            float(orig_markups_dollars.get("contingency", Decimal("0.00"))),
            f"=ROUND(L{r_sub1}*Assumptions!$B$11,2)",
        ),
        (
            r_sub2,
            "Subtotal with Contingency",
            f"=G{r_sub1}+G{r_cont}",
            f"=L{r_sub1}+L{r_cont}",
        ),
        (
            r_esc,
            "Compound Escalation to Midpoint",
            float(orig_markups_dollars.get("escalation", Decimal("0.00"))),
            f"=ROUND(L{r_sub2}*Assumptions!$B$8,2)",
        ),
        (
            r_const,
            "Total Construction Cost (Hard Cost)",
            f"=G{r_sub2}+G{r_esc}",
            f"=L{r_sub2}+L{r_esc}",
        ),
        (
            r_soft,
            "Engineering / CM / Permitting Soft Costs",
            float(orig_markups_dollars.get("soft_and_bond", Decimal("0.00"))),
            f"=ROUND(L{r_const}*Assumptions!$B$12,2)",
        ),
        (
            r_coi,
            "Municipal Bond Cost of Issuance (COI)",
            0.0,
            f"=ROUND((L{r_const}+L{r_soft})*Assumptions!$B$13,2)",
        ),
        (
            r_grand,
            "TOTAL PROJECT COST (BOND-ELIGIBLE)",
            f"=G{r_const}+G{r_soft}+G{r_coi}",
            f"=L{r_const}+L{r_soft}+L{r_coi}",
        ),
    ]
    for rr, label, orig_val, rev_formula in markup_rows:
        ws_e[f"C{rr}"] = label
        ws_e[f"G{rr}"] = orig_val
        ws_e[f"L{rr}"] = rev_formula
        ws_e[f"G{rr}"].number_format = currency_fmt
        ws_e[f"L{rr}"].number_format = currency_fmt
        if rr in (r_sub1, r_sub2, r_const, r_grand):
            ws_e[f"C{rr}"].font = bold_font
            ws_e[f"G{rr}"].font = bold_font
            ws_e[f"L{rr}"].font = bold_font

    ws_b = wb.create_sheet("Reconciliation_Bridge")
    ws_b.append(["Step", "Adjustment Category", "Amount ($)", "% of Original"])
    gc_ohp_fml = (
        f"=(Revised_Estimate!L{r_gc}+Revised_Estimate!L{r_ohp})"
        f"-(Revised_Estimate!G{r_gc}+Revised_Estimate!G{r_ohp})"
    )
    soft_coi_fml = (
        f"=(Revised_Estimate!L{r_soft}+Revised_Estimate!L{r_coi})"
        f"-(Revised_Estimate!G{r_soft}+Revised_Estimate!G{r_coi})"
    )
    bridge_formula_rows = [
        ("0", "Original Reported Estimate Total", f"=Revised_Estimate!G{r_grand}"),
        ("1", "Δ_Arith (Arithmetic & Formula Fixes)", f"=Revised_Estimate!M{tot_row}"),
        ("2", "Δ_Scope_Qty (Scope, Qty & Unit Fixes)", f"=Revised_Estimate!N{tot_row}"),
        ("3", "Δ_UnitRate (Pareto Rates & Prevailing Wage)", f"=Revised_Estimate!O{tot_row}"),
        ("4", "Δ_OM_Exclusion (Non-Capitalizable O&M Stripped)", f"=Revised_Estimate!P{tot_row}"),
        ("5", "Δ_Markup_Base (GC & OH&P Cascade)", gc_ohp_fml),
        (
            "6",
            "Δ_Contingency (AACE 18R-97 Alignment)",
            f"=Revised_Estimate!L{r_cont}-Revised_Estimate!G{r_cont}",
        ),
        (
            "7",
            "Δ_Escalation (Midpoint Compound Escalation)",
            f"=Revised_Estimate!L{r_esc}-Revised_Estimate!G{r_esc}",
        ),
        ("8", "Δ_Soft_Bond (Soft Costs & Bond COI)", soft_coi_fml),
    ]
    for idx, (st, cat, fml) in enumerate(bridge_formula_rows, start=2):
        ws_b.append([st, cat, fml, f"=C{idx}/$C$2"])
        ws_b[f"C{idx}"].number_format = currency_fmt
        ws_b[f"D{idx}"].number_format = pct_fmt

    r_sum = 2 + len(bridge_formula_rows)
    ws_b.append(["TOTAL", "Bridge Sum (Orig + ΣΔ)", f"=SUM(C2:C{r_sum - 1})", f"=C{r_sum}/$C$2"])
    ws_b.append(["CHECK", "Revised Estimate Grand Total", f"=Revised_Estimate!L{r_grand}", ""])
    ws_b.append(
        [
            "GATE",
            "Bridge Residual (Must be < $0.01)",
            f"=ABS(C{r_sum}-C{r_sum + 1})",
            f'=IF(C{r_sum + 2}<0.01,"PASS","FAIL")',
        ]
    )
    for rr in (r_sum, r_sum + 1, r_sum + 2):
        ws_b[f"C{rr}"].number_format = currency_fmt
        ws_b[f"C{rr}"].font = bold_font

    ws_s = wb.create_sheet("Sensitivity_Matrix")
    ws_s.append(
        [
            "Scenario",
            "Midpoint Span (Yrs)",
            "Compound Esc (%)",
            "Total Project Cost ($)",
            "Delta vs Baseline ($)",
            "Delta (%)",
        ]
    )
    for row in sensitivity_rows:
        ws_s.append(
            [
                row["scenario"],
                row["esc_years"],
                row["esc_factor_pct"] / 100.0,
                row["total_project_cost"],
                row["delta_vs_baseline"],
                row["delta_pct"] / 100.0,
            ]
        )

    for ws in (ws_a, ws_e, ws_b, ws_s):
        for col in ws.columns:
            max_len = max((len(str(c.value or "")) for c in col), default=10)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 42)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    return output_path
