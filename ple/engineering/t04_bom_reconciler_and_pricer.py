"""T04 Solver: Three-Way Reconciliation, Topology Symmetry, Unit Guard & Live-Formula BOM."""
from __future__ import annotations

import math
import re
import subprocess
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

TWO_DP = Decimal("0.01")
CSI_CODE_RE = re.compile(r"^\d{2}\s\d{2}\s\d{2}$")
EXCEL_ERROR_TOKENS = ("#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#N/A", "#NUM!", "#NULL!")


def D(value: Any) -> Decimal:
    return Decimal(str(value))


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class PriceEntry:
    price_key: str
    csi_code: str
    rate_unit: str
    unit_mat_cost: Decimal
    unit_lab_cost: Decimal
    ancillary_rate: Decimal = Decimal("0.00")
    source_ref: str = ""


@dataclass
class EquipmentItem:
    item_no: str
    csi_code: str
    tag: str
    bus_path: str  # "Path A" | "Path B" | "Common"
    category: str
    description: str
    spec_params: dict[str, Any]
    qty_sld: Decimal | None
    qty_plan: Decimal | None
    qty_sched: Decimal | None
    qty_adopted: Decimal
    unit: str  # "EA" | "m" | "LF" | "Lot"
    responsibility: Literal["CFCI", "OFCI", "OFOI"]
    price_key: str
    unit_mat_cost: Decimal
    unit_lab_cost: Decimal
    ancillary_rate: Decimal = Decimal("0.00")
    source_drawings: tuple[str, ...] = ()
    reconciliation_note: str = ""
    is_allowance: bool = False


@dataclass(frozen=True)
class DiscrepancyRecord:
    item_no: str
    tag: str
    category: str
    qty_sld: str
    qty_plan: str
    qty_sched: str
    qty_adopted: str
    unit: str
    arbitration_basis: str
    source_drawings: str
    note: str


@dataclass(frozen=True)
class CostRates:
    currency: str = "USD"
    aace_class: str = "Class 3"
    accuracy_band: str = "-10%/+20%"
    freight_rate: Decimal = Decimal("0.00")
    tax_rate: Decimal = Decimal("0.00")
    tax_basis: Literal["contractor_mat", "contractor_direct"] = "contractor_mat"
    ohp_rate: Decimal = Decimal("0.00")
    markup_mode: Literal["compounded", "additive"] = "compounded"
    contingency_rate: Decimal = Decimal("0.00")
    it_load_kw: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class PowerChainInputs:
    total_rack_design_kw: Decimal
    pdu_effective_capacity_kw: Decimal
    ups_parallel_effective_kw: Decimal
    expected_rows: int = 0
    tapboxes_per_row_per_path: int = 0


@dataclass(frozen=True)
class TopologyAuditResult:
    passed: bool
    checks: dict[str, dict[str, Any]]
    violations: tuple[str, ...]


# ---------------------------------------------------------------------------
# 1. High-Res 300 DPI PDF Tiling Helper (Prevents B/8, 400A/100A misreads)
# ---------------------------------------------------------------------------
def render_pdf_300dpi_and_tile(
    pdf_path: Path,
    out_dir: Path,
    dpi: int = 300,
    grid_rows: int = 2,
    grid_cols: int = 2,
    overlap_px: int = 120,
) -> list[Path]:
    """Renders vector/raster PDF drawings at >=300 DPI and slices overlapping tiles."""
    if dpi < 300:
        raise ValueError(f"T04 requires dpi >= 300, got {dpi}")
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = out_dir / pdf_path.stem
    subprocess.run(
        ["pdftoppm", "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
        check=True,
        capture_output=True,
        text=True,
    )
    pages = sorted(out_dir.glob(f"{pdf_path.stem}-*.png"))
    if grid_rows == 1 and grid_cols == 1:
        return pages

    from PIL import Image  # local import so pure-math tests don't require Pillow

    tiles: list[Path] = []
    for page_img in pages:
        with Image.open(page_img) as im:
            w, h = im.size
            cw, ch = math.ceil(w / grid_cols), math.ceil(h / grid_rows)
            for r in range(grid_rows):
                for c in range(grid_cols):
                    x0 = max(0, c * cw - overlap_px)
                    y0 = max(0, r * ch - overlap_px)
                    x1 = min(w, (c + 1) * cw + overlap_px)
                    y1 = min(h, (r + 1) * ch + overlap_px)
                    tile_path = out_dir / f"{page_img.stem}_r{r}c{c}.png"
                    im.crop((x0, y0, x1, y1)).save(tile_path)
                    tiles.append(tile_path)
    return tiles


# ---------------------------------------------------------------------------
# 2. Schema, Tag Uniqueness & Traceability Validation
# ---------------------------------------------------------------------------
def validate_items_schema(items: Sequence[EquipmentItem]) -> list[str]:
    errors: list[str] = []
    seen_item_nos: set[str] = set()
    seen_tags: Counter[str] = Counter()

    for item in items:
        if item.item_no in seen_item_nos:
            errors.append(f"Duplicate item_no: {item.item_no}")
        seen_item_nos.add(item.item_no)

        if not item.tag.strip():
            errors.append(f"{item.item_no}: missing equipment tag")
        seen_tags[item.tag] += 1

        if not CSI_CODE_RE.match(item.csi_code):
            errors.append(
                f"{item.item_no} ({item.tag}): invalid 6-digit CSI code '{item.csi_code}'"
            )
        if not item.csi_code.startswith("26 "):
            errors.append(
                f"{item.item_no} ({item.tag}): expected Division 26 CSI code, got '{item.csi_code}'"
            )
        if item.responsibility not in ("CFCI", "OFCI", "OFOI"):
            errors.append(f"{item.item_no}: invalid responsibility '{item.responsibility}'")
        if item.qty_adopted < 0:
            errors.append(f"{item.item_no}: negative qty_adopted {item.qty_adopted}")
        if not item.source_drawings:
            errors.append(f"{item.item_no} ({item.tag}): missing source_drawings traceability")

        # NEC physical sanity check (prevent 400A -> 40A or 100A OCR/vision misread)
        amps = item.spec_params.get("amps")
        upstream_amps = item.spec_params.get("upstream_breaker_amps")
        if amps is not None and upstream_amps is not None:
            if float(amps) < float(upstream_amps) * 0.5:
                errors.append(
                    f"{item.item_no} ({item.tag}): rated amps ({amps}A) < 50% of upstream breaker "
                    f"({upstream_amps}A); check 300 DPI crop"
                )

    dup_tags = [t for t, cnt in seen_tags.items() if cnt > 1]
    if dup_tags:
        errors.append(f"Duplicate equipment tags detected: {sorted(dup_tags)}")
    return errors


# ---------------------------------------------------------------------------
# 3. Three-Way Reconciliation (SLD vs Plan vs Equipment Schedule)
# ---------------------------------------------------------------------------
def reconcile_three_sources(
    items: Sequence[EquipmentItem],
    strategy: Literal["precedence", "conservative_max"] = "precedence",
) -> list[DiscrepancyRecord]:
    """
    Reconciles SLD, Floor Plan, and Equipment Schedule.
    Precedence: Pricing/Spec > Detail/Plan > Schedule > SLD (or conservative_max).
    Every discrepancy MUST be explicitly logged; silent picks are rejected.
    """
    log: list[DiscrepancyRecord] = []
    for item in items:
        sources = {
            "SLD": item.qty_sld,
            "Plan": item.qty_plan,
            "Schedule": item.qty_sched,
        }
        present = {k: v for k, v in sources.items() if v is not None}
        distinct_vals = set(present.values())
        if len(distinct_vals) > 1 or (present and item.qty_adopted not in distinct_vals):
            if strategy == "conservative_max" and present:
                expected_basis = "Conservative max across available drawings/schedules"
            else:
                expected_basis = (
                    "Precedence: Rate/Interface > Div 26 Spec > Detail/Plan > Schedule > SLD"
                )
            note = item.reconciliation_note.strip()
            if not note:
                raise ValueError(
                    f"Silent reconciliation forbidden for {item.item_no} ({item.tag}): "
                    f"SLD={item.qty_sld}, Plan={item.qty_plan}, Sched={item.qty_sched}, "
                    f"Adopted={item.qty_adopted}. Populate reconciliation_note explicitly."
                )
            log.append(
                DiscrepancyRecord(
                    item_no=item.item_no,
                    tag=item.tag,
                    category=item.category,
                    qty_sld=str(item.qty_sld) if item.qty_sld is not None else "N/A",
                    qty_plan=str(item.qty_plan) if item.qty_plan is not None else "N/A",
                    qty_sched=str(item.qty_sched) if item.qty_sched is not None else "N/A",
                    qty_adopted=str(item.qty_adopted),
                    unit=item.unit,
                    arbitration_basis=expected_basis,
                    source_drawings=", ".join(item.source_drawings),
                    note=note,
                )
            )
    return log


# ---------------------------------------------------------------------------
# 4. Topology Conservation & Power Chain Audit
# ---------------------------------------------------------------------------
def audit_topology_symmetry(
    items: Sequence[EquipmentItem],
    redundancy: str = "2N",
    s_max_m: float = 2.4,
    power_chain: PowerChainInputs | None = None,
) -> TopologyAuditResult:
    if not (1.5 <= s_max_m <= 3.0):
        raise ValueError(f"Hanger max spacing s_max_m must be within [1.5, 3.0] m, got {s_max_m}")

    violations: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    def _sum_qty(cat_match: str, path: str | None = None) -> Decimal:
        total = Decimal("0")
        for it in items:
            if it.category.lower() == cat_match.lower():
                if path is None or it.bus_path.lower() == path.lower():
                    total += it.qty_adopted
        return total

    def _count_runs(path: str | None = None) -> int:
        return sum(
            1
            for it in items
            if it.category.lower() == "busway straight run"
            and (path is None or it.bus_path.lower() == path.lower())
        )

    # 4.1 2N Symmetry Identities
    if redundancy.upper() == "2N":
        pdu_a, pdu_b = _sum_qty("PDU", "Path A"), _sum_qty("PDU", "Path B")
        bw_a, bw_b = _count_runs("Path A"), _count_runs("Path B")
        tb_a, tb_b = _sum_qty("Tap-off Box", "Path A"), _sum_qty("Tap-off Box", "Path B")
        checks["2N_symmetry"] = {
            "PDU": (str(pdu_a), str(pdu_b), pdu_a == pdu_b),
            "Busway_Runs": (bw_a, bw_b, bw_a == bw_b),
            "TapBox": (str(tb_a), str(tb_b), tb_a == tb_b),
        }
        if pdu_a != pdu_b:
            violations.append(f"2N asymmetry: N(PDU_A)={pdu_a} != N(PDU_B)={pdu_b}")
        if bw_a != bw_b:
            violations.append(f"2N asymmetry: N(Busway_Run_A)={bw_a} != N(Busway_Run_B)={bw_b}")
        if tb_a != tb_b:
            violations.append(f"2N asymmetry: N(TapBox_A)={tb_a} != N(TapBox_B)={tb_b}")

    # 4.2 Busway End Conservation: N(End Feed) == N(Busway Runs), N(End Cap) == N(Busway Runs)
    total_runs = _count_runs(None)
    end_feeds = _sum_qty("Busway End Feed")
    end_caps = _sum_qty("Busway End Cap")
    checks["busway_end_conservation"] = {
        "busway_runs": total_runs,
        "end_feeds": str(end_feeds),
        "end_caps": str(end_caps),
        "passed": (end_feeds == total_runs and end_caps == total_runs),
    }
    if end_feeds != total_runs:
        violations.append(
            f"Busway end conservation failed: N(End Feed)={end_feeds} != N(Runs)={total_runs}"
        )
    if end_caps != total_runs:
        violations.append(
            f"Busway end conservation failed: N(End Cap)={end_caps} != N(Runs)={total_runs}"
        )

    # 4.3 Busway Hanger Lower Bound: N_hanger >= sum(ceil(L_run_i / s_max_m)) + 1
    run_lengths_m: list[float] = []
    for it in items:
        if it.category.lower() == "busway straight run":
            u = it.unit.lower()
            qty_f = float(it.qty_adopted)
            length_m = qty_f * 0.3048 if u in ("lf", "ft") else qty_f
            run_lengths_m.append(length_m)
    min_hangers = sum(math.ceil(length / s_max_m) for length in run_lengths_m) + (
        1 if run_lengths_m else 0
    )
    actual_hangers = int(_sum_qty("Busway Hanger"))
    checks["busway_hangers"] = {
        "s_max_m": s_max_m,
        "min_required": min_hangers,
        "actual": actual_hangers,
        "passed": actual_hangers >= min_hangers,
    }
    if actual_hangers < min_hangers:
        violations.append(
            f"Busway hanger deficit: N_hanger={actual_hangers} < min_required={min_hangers} "
            f"(s_max={s_max_m}m)"
        )

    # 4.4 IT Load Power Chain & Typical Row Multiplier Check
    if power_chain is not None:
        chain_ok = (
            power_chain.total_rack_design_kw
            <= power_chain.pdu_effective_capacity_kw
            <= power_chain.ups_parallel_effective_kw
        )
        checks["it_power_chain"] = {
            "rack_design_kw": str(power_chain.total_rack_design_kw),
            "pdu_effective_kw": str(power_chain.pdu_effective_capacity_kw),
            "ups_effective_kw": str(power_chain.ups_parallel_effective_kw),
            "passed": chain_ok,
        }
        if not chain_ok:
            violations.append(
                f"IT power chain violated: Racks({power_chain.total_rack_design_kw} kW) <= "
                f"PDU({power_chain.pdu_effective_capacity_kw} kW) <= "
                f"UPS({power_chain.ups_parallel_effective_kw} kW)"
            )
        if power_chain.expected_rows > 0 and power_chain.tapboxes_per_row_per_path > 0:
            expected_per_path = power_chain.expected_rows * power_chain.tapboxes_per_row_per_path
            tb_a = _sum_qty("Tap-off Box", "Path A")
            if tb_a < expected_per_path:
                violations.append(
                    f"Typical-row multiplier suspected missed: Path A Tap-off Boxes={tb_a} < "
                    f"expected {power_chain.expected_rows} rows * "
                    f"{power_chain.tapboxes_per_row_per_path} = {expected_per_path}"
                )

    return TopologyAuditResult(
        passed=(len(violations) == 0),
        checks=checks,
        violations=tuple(violations),
    )


# ---------------------------------------------------------------------------
# 5. Unit Iron Law & Cost Model (Exact Decimal Arithmetic)
# ---------------------------------------------------------------------------
def check_unit_compatibility(
    items: Sequence[EquipmentItem],
    price_book: dict[str, PriceEntry],
) -> None:
    """Enforces assert item.unit == price_entry.rate_unit (blocks LF vs m 3.28x error)."""
    for item in items:
        if item.price_key not in price_book:
            raise KeyError(
                f"Item {item.item_no} ({item.tag}) references unknown price_key '{item.price_key}'"
            )
        entry = price_book[item.price_key]
        assert item.unit == entry.rate_unit, (
            f"UNIT MISMATCH on {item.item_no} ({item.tag}): "
            f"item.qty_unit='{item.unit}' != price_entry.rate_unit='{entry.rate_unit}'"
        )


def compute_cost_model(
    items: Sequence[EquipmentItem],
    rates: CostRates,
) -> dict[str, Any]:
    """Independent reference calculation using exact Decimal arithmetic."""
    c_mat_total = Decimal("0.00")
    c_lab_total = Decimal("0.00")
    c_anc_total = Decimal("0.00")
    c_direct_total = Decimal("0.00")
    owner_mat_total = Decimal("0.00")
    csi_totals: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {
            "mat": Decimal("0.00"),
            "lab": Decimal("0.00"),
            "anc": Decimal("0.00"),
            "direct": Decimal("0.00"),
            "owner_mat": Decimal("0.00"),
        }
    )

    row_breakdown: list[dict[str, Decimal]] = []
    for it in items:
        i_supply = Decimal("1") if it.responsibility == "CFCI" else Decimal("0")
        i_install = Decimal("1") if it.responsibility in ("CFCI", "OFCI") else Decimal("0")

        c_mat = q2(it.qty_adopted * it.unit_mat_cost * i_supply)
        c_lab = q2(it.qty_adopted * it.unit_lab_cost * i_install)
        c_anc = q2((c_mat + c_lab) * it.ancillary_rate)
        c_dir = c_mat + c_lab + c_anc
        c_owner = q2(it.qty_adopted * it.unit_mat_cost * (Decimal("1") - i_supply))

        c_mat_total += c_mat
        c_lab_total += c_lab
        c_anc_total += c_anc
        c_direct_total += c_dir
        owner_mat_total += c_owner

        b = csi_totals[it.csi_code]
        b["mat"] += c_mat
        b["lab"] += c_lab
        b["anc"] += c_anc
        b["direct"] += c_dir
        b["owner_mat"] += c_owner
        row_breakdown.append(
            {"c_mat": c_mat, "c_lab": c_lab, "c_anc": c_anc, "c_dir": c_dir, "c_owner": c_owner}
        )

    c_freight = q2(c_direct_total * rates.freight_rate)
    tax_base = c_mat_total if rates.tax_basis == "contractor_mat" else c_direct_total
    c_tax = q2(tax_base * rates.tax_rate)

    if rates.markup_mode == "compounded":
        c_ohp = q2((c_direct_total + c_freight + c_tax) * rates.ohp_rate)
    else:
        c_ohp = q2(c_direct_total * rates.ohp_rate)

    c_subtotal = c_direct_total + c_freight + c_tax + c_ohp
    c_contingency = q2(c_subtotal * rates.contingency_rate)
    c_total = c_subtotal + c_contingency
    total_project_cost = c_total + owner_mat_total
    cost_per_kw = (
        q2(total_project_cost / rates.it_load_kw) if rates.it_load_kw > 0 else Decimal("0.00")
    )

    return {
        "c_mat_total": c_mat_total,
        "c_lab_total": c_lab_total,
        "c_anc_total": c_anc_total,
        "c_direct": c_direct_total,
        "c_freight": c_freight,
        "c_tax": c_tax,
        "c_ohp": c_ohp,
        "c_subtotal": c_subtotal,
        "c_contingency": c_contingency,
        "c_total": c_total,
        "owner_mat_total": owner_mat_total,
        "total_project_cost": total_project_cost,
        "cost_per_kw": cost_per_kw,
        "csi_totals": dict(csi_totals),
        "rows": row_breakdown,
    }


# ---------------------------------------------------------------------------
# 6. Multi-Sheet Live-Formula Priced BOM Generator (openpyxl)
# ---------------------------------------------------------------------------
def build_excel_bom(
    items: Sequence[EquipmentItem],
    discrepancies: Sequence[DiscrepancyRecord],
    rates: CostRates,
    boe_assumptions: Sequence[tuple[str, str]],
    out_xlsx: Path,
) -> Path:
    """Builds 4-tab Priced BOM with 100% live Excel formulas (zero hardcoded totals)."""
    wb = openpyxl.Workbook()
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    total_font = Font(name="Calibri", size=11, bold=True)
    money_fmt = "#,##0.00"
    pct_fmt = "0.00%"

    # ---------------- Tab 2 first (so Tab 1 references exact row numbers) ----------------
    ws_bom = wb.create_sheet(title="Detailed Priced BOM")
    bom_headers = [
        "Item No",
        "CSI Code",
        "Tag",
        "Bus Path",
        "Category",
        "Description",
        "Qty Adopted",
        "Unit",
        "Responsibility",
        "Unit Mat Cost",
        "Unit Lab Cost",
        "Ancillary Rate",
        "Supply Flag",
        "Install Flag",
        "Contractor Mat Cost",
        "Contractor Lab Cost",
        "Ancillary Cost",
        "Contractor Direct Subtotal",
        "Owner Furnished Mat Cost",
        "Source Drawings",
    ]
    ws_bom.append(bom_headers)
    for c in range(1, len(bom_headers) + 1):
        cell = ws_bom.cell(row=1, column=c)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for idx, it in enumerate(items, start=2):
        ws_bom.cell(row=idx, column=1, value=it.item_no)
        ws_bom.cell(row=idx, column=2, value=it.csi_code)
        ws_bom.cell(row=idx, column=3, value=it.tag)
        ws_bom.cell(row=idx, column=4, value=it.bus_path)
        ws_bom.cell(row=idx, column=5, value=it.category)
        ws_bom.cell(row=idx, column=6, value=it.description)
        ws_bom.cell(row=idx, column=7, value=float(it.qty_adopted))
        ws_bom.cell(row=idx, column=8, value=it.unit)
        ws_bom.cell(row=idx, column=9, value=it.responsibility)
        ws_bom.cell(row=idx, column=10, value=float(it.unit_mat_cost)).number_format = money_fmt
        ws_bom.cell(row=idx, column=11, value=float(it.unit_lab_cost)).number_format = money_fmt
        ws_bom.cell(row=idx, column=12, value=float(it.ancillary_rate)).number_format = pct_fmt
        ws_bom.cell(row=idx, column=13, value=f'=IF(I{idx}="CFCI",1,0)')
        ws_bom.cell(row=idx, column=14, value=f'=IF(OR(I{idx}="CFCI",I{idx}="OFCI"),1,0)')
        ws_bom.cell(row=idx, column=15, value=f"=ROUND(G{idx}*J{idx}*M{idx},2)").number_format = (
            money_fmt
        )
        ws_bom.cell(row=idx, column=16, value=f"=ROUND(G{idx}*K{idx}*N{idx},2)").number_format = (
            money_fmt
        )
        ws_bom.cell(row=idx, column=17, value=f"=ROUND((O{idx}+P{idx})*L{idx},2)").number_format = (
            money_fmt
        )
        ws_bom.cell(row=idx, column=18, value=f"=O{idx}+P{idx}+Q{idx}").number_format = money_fmt
        ws_bom.cell(
            row=idx, column=19, value=f"=ROUND(G{idx}*J{idx}*(1-M{idx}),2)"
        ).number_format = money_fmt
        ws_bom.cell(row=idx, column=20, value=", ".join(it.source_drawings))

    last_item_row = len(items) + 1
    tot_row = last_item_row + 1
    ws_bom.cell(row=tot_row, column=1, value="TOTAL").font = total_font
    for col_idx in (15, 16, 17, 18, 19):
        col_let = get_column_letter(col_idx)
        cell = ws_bom.cell(
            row=tot_row, column=col_idx, value=f"=SUM({col_let}2:{col_let}{last_item_row})"
        )
        cell.font = total_font
        cell.number_format = money_fmt

    # ---------------- Tab 1: Executive Cost Summary ----------------
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Executive Cost Summary"
    ws_sum.append(
        [
            "CSI Code",
            "Contractor Mat",
            "Contractor Lab",
            "Ancillary",
            "Contractor Direct",
            "Owner Furnished Mat",
        ]
    )
    for c in range(1, 7):
        ws_sum.cell(row=1, column=c).font = header_font
        ws_sum.cell(row=1, column=c).fill = header_fill

    csi_codes = sorted({it.csi_code for it in items})
    bom_ref = "'Detailed Priced BOM'"
    for r_idx, code in enumerate(csi_codes, start=2):
        ws_sum.cell(row=r_idx, column=1, value=code)
        for c_idx, bom_col in ((2, "O"), (3, "P"), (4, "Q"), (5, "R"), (6, "S")):
            formula = (
                f"=SUMIF({bom_ref}!$B$2:$B${last_item_row},A{r_idx},"
                f"{bom_ref}!${bom_col}$2:${bom_col}${last_item_row})"
            )
            ws_sum.cell(row=r_idx, column=c_idx, value=formula).number_format = money_fmt

    csi_tot_row = len(csi_codes) + 2
    ws_sum.cell(row=csi_tot_row, column=1, value="CSI DIRECT TOTAL").font = total_font
    for c_idx in range(2, 7):
        col_let = get_column_letter(c_idx)
        cell = ws_sum.cell(
            row=csi_tot_row, column=c_idx, value=f"=SUM({col_let}2:{col_let}{csi_tot_row - 1})"
        )
        cell.font = total_font
        cell.number_format = money_fmt

    # Cost Rollup Waterfall
    wf_start = csi_tot_row + 2
    ws_sum.cell(row=wf_start, column=1, value="Cost Rollup Waterfall").font = header_font
    ws_sum.cell(row=wf_start, column=1).fill = header_fill
    ws_sum.cell(row=wf_start, column=2, value="Rate / Parameter").font = header_font
    ws_sum.cell(row=wf_start, column=2).fill = header_fill
    ws_sum.cell(row=wf_start, column=3, value=f"Amount ({rates.currency})").font = header_font
    ws_sum.cell(row=wf_start, column=3).fill = header_fill

    r_dir = wf_start + 1
    r_frt = r_dir + 1
    r_tax = r_frt + 1
    r_ohp = r_tax + 1
    r_sub = r_ohp + 1
    r_cnt = r_sub + 1
    r_ctot = r_cnt + 1
    r_own = r_ctot + 1
    r_proj = r_own + 1
    r_kw = r_proj + 1

    ws_sum.cell(row=r_dir, column=1, value="Contractor Direct Cost (C_direct)")
    ws_sum.cell(row=r_dir, column=3, value=f"={bom_ref}!R{tot_row}").number_format = money_fmt

    ws_sum.cell(row=r_frt, column=1, value="Freight")
    ws_sum.cell(row=r_frt, column=2, value=float(rates.freight_rate)).number_format = pct_fmt
    ws_sum.cell(row=r_frt, column=3, value=f"=ROUND(C{r_dir}*B{r_frt},2)").number_format = money_fmt

    ws_sum.cell(row=r_tax, column=1, value=f"Sales Tax ({rates.tax_basis})")
    ws_sum.cell(row=r_tax, column=2, value=float(rates.tax_rate)).number_format = pct_fmt
    tax_base_ref = f"{bom_ref}!O{tot_row}" if rates.tax_basis == "contractor_mat" else f"C{r_dir}"
    ws_sum.cell(row=r_tax, column=3, value=f"=ROUND({tax_base_ref}*B{r_tax},2)").number_format = (
        money_fmt
    )

    ws_sum.cell(row=r_ohp, column=1, value=f"GC & OH&P ({rates.markup_mode})")
    ws_sum.cell(row=r_ohp, column=2, value=float(rates.ohp_rate)).number_format = pct_fmt
    ohp_formula = (
        f"=ROUND((C{r_dir}+C{r_frt}+C{r_tax})*B{r_ohp},2)"
        if rates.markup_mode == "compounded"
        else f"=ROUND(C{r_dir}*B{r_ohp},2)"
    )
    ws_sum.cell(row=r_ohp, column=3, value=ohp_formula).number_format = money_fmt

    ws_sum.cell(row=r_sub, column=1, value="Contractor Subtotal (C_subtotal)").font = total_font
    ws_sum.cell(row=r_sub, column=3, value=f"=SUM(C{r_dir}:C{r_ohp})").number_format = money_fmt
    ws_sum.cell(row=r_sub, column=3).font = total_font

    cnt_label = f"Contingency ({rates.aace_class} {rates.accuracy_band})"
    ws_sum.cell(row=r_cnt, column=1, value=cnt_label)
    ws_sum.cell(row=r_cnt, column=2, value=float(rates.contingency_rate)).number_format = pct_fmt
    ws_sum.cell(row=r_cnt, column=3, value=f"=ROUND(C{r_sub}*B{r_cnt},2)").number_format = money_fmt

    ws_sum.cell(row=r_ctot, column=1, value="Contractor Contract Total (C_total)").font = total_font
    ws_sum.cell(row=r_ctot, column=3, value=f"=C{r_sub}+C{r_cnt}").number_format = money_fmt
    ws_sum.cell(row=r_ctot, column=3).font = total_font

    ws_sum.cell(row=r_own, column=1, value="Owner Furnished Equipment (OFCI/OFOI)")
    ws_sum.cell(row=r_own, column=3, value=f"={bom_ref}!S{tot_row}").number_format = money_fmt

    ws_sum.cell(row=r_proj, column=1, value="Total Installed Electrical Cost").font = total_font
    ws_sum.cell(row=r_proj, column=3, value=f"=C{r_ctot}+C{r_own}").number_format = money_fmt
    ws_sum.cell(row=r_proj, column=3).font = total_font

    ws_sum.cell(row=r_kw, column=1, value="Unit Electrical Cost ($/kW IT)")
    ws_sum.cell(row=r_kw, column=2, value=float(rates.it_load_kw))
    kw_cell = ws_sum.cell(
        row=r_kw, column=3, value=f"=IF(B{r_kw}>0,ROUND(C{r_proj}/B{r_kw},2),0)"
    )
    kw_cell.number_format = money_fmt

    # ---------------- Tab 3: Three-Way Drawing Reconciliation ----------------
    ws_rec = wb.create_sheet(title="Three-Way Drawing Reconciliation")
    rec_headers = [
        "Item No",
        "Tag",
        "Category",
        "Qty SLD",
        "Qty Plan",
        "Qty Schedule",
        "Qty Adopted",
        "Unit",
        "Arbitration Basis",
        "Source Drawings",
        "Resolution Note",
    ]
    ws_rec.append(rec_headers)
    for c in range(1, len(rec_headers) + 1):
        ws_rec.cell(row=1, column=c).font = header_font
        ws_rec.cell(row=1, column=c).fill = header_fill
    for d in discrepancies:
        ws_rec.append(
            [
                d.item_no,
                d.tag,
                d.category,
                d.qty_sld,
                d.qty_plan,
                d.qty_sched,
                d.qty_adopted,
                d.unit,
                d.arbitration_basis,
                d.source_drawings,
                d.note,
            ]
        )

    # ---------------- Tab 4: Basis of Estimate (BOE) ----------------
    ws_boe = wb.create_sheet(title="Basis of Estimate (BOE)")
    ws_boe.append(["Parameter / Section", "Value / Disclosure"])
    for c in (1, 2):
        ws_boe.cell(row=1, column=c).font = header_font
        ws_boe.cell(row=1, column=c).fill = header_fill
    for k, v in boe_assumptions:
        ws_boe.append([k, v])

    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_xlsx)
    return out_xlsx


# ---------------------------------------------------------------------------
# 7. Independent Recalculation & LibreOffice Headless Formula Audit
# ---------------------------------------------------------------------------
def independent_recalc_audit(
    xlsx_path: Path,
    items: Sequence[EquipmentItem],
    rates: CostRates,
    run_libreoffice: bool = True,
) -> dict[str, Any]:
    """
    1. Runs LibreOffice headless recalculation (if enabled) so cached values exist.
    2. Verifies every rollup/subtotal/total cell contains a live '=' formula.
    3. Scans all sheets for #REF!/#VALUE!/#NAME?/#DIV/0!/#N/A errors.
    4. Independently recomputes C_direct, C_subtotal, C_total, and Owner Mat via Decimal,
       asserting exact 0.00 deviation.
    """
    eval_path = xlsx_path
    if run_libreoffice:
        recalc_dir = xlsx_path.parent / "_recalc"
        recalc_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "soffice",
                "--headless",
                "--convert-to",
                "xlsx",
                "--outdir",
                str(recalc_dir),
                str(xlsx_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
        eval_path = recalc_dir / xlsx_path.name

    wb_formula = openpyxl.load_workbook(eval_path, data_only=False)
    wb_values = openpyxl.load_workbook(eval_path, data_only=True)

    formula_violations: list[str] = []
    excel_errors: list[str] = []

    # Verify live formulas in Detailed Priced BOM calculated columns & total row
    ws_bom_f = wb_formula["Detailed Priced BOM"]
    tot_row = len(items) + 2
    for r in range(2, tot_row):
        for c in (13, 14, 15, 16, 17, 18, 19):
            val = ws_bom_f.cell(row=r, column=c).value
            if not (isinstance(val, str) and val.startswith("=")):
                formula_violations.append(
                    f"Detailed Priced BOM!{get_column_letter(c)}{r} is static: {val!r}"
                )
    for c in (15, 16, 17, 18, 19):
        val = ws_bom_f.cell(row=tot_row, column=c).value
        if not (isinstance(val, str) and val.startswith("=SUM(")):
            formula_violations.append(
                f"Detailed Priced BOM!{get_column_letter(c)}{tot_row} missing =SUM(): {val!r}"
            )

    # Scan all sheets for Excel error strings
    for name in wb_values.sheetnames:
        ws_v = wb_values[name]
        for row in ws_v.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and any(
                    tok in cell.value for tok in EXCEL_ERROR_TOKENS
                ):
                    excel_errors.append(f"{name}!{cell.coordinate}={cell.value}")

    # Independent Decimal comparison against Executive Cost Summary cached values
    expected = compute_cost_model(items, rates)
    ws_sum_v = wb_values["Executive Cost Summary"]
    label_to_val: dict[str, Decimal | None] = {}
    for row_vals in ws_sum_v.iter_rows(min_col=1, max_col=3, values_only=True):
        if isinstance(row_vals[0], str) and isinstance(row_vals[2], (int, float, Decimal)):
            label_to_val[row_vals[0]] = q2(D(row_vals[2]))

    diffs: dict[str, str] = {}
    checks = {
        "Contractor Direct Cost (C_direct)": expected["c_direct"],
        "Contractor Subtotal (C_subtotal)": expected["c_subtotal"],
        "Contractor Contract Total (C_total)": expected["c_total"],
        "Owner Furnished Equipment (OFCI/OFOI)": expected["owner_mat_total"],
        "Total Installed Electrical Cost": expected["total_project_cost"],
    }
    for label, exp_val in checks.items():
        actual_val = label_to_val.get(label)
        if actual_val is None:
            diffs[label] = "MISSING_CACHED_VALUE (recalc required)"
        elif actual_val != exp_val:
            diffs[label] = f"excel={actual_val} vs python={exp_val} (delta={actual_val - exp_val})"

    passed = (not formula_violations) and (not excel_errors) and (not diffs)
    return {
        "passed": passed,
        "formula_violations": formula_violations,
        "excel_errors": excel_errors,
        "recalc_diffs": diffs,
        "expected_totals": {k: str(v) for k, v in checks.items()},
    }
