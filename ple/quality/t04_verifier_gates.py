"""T04 Quantitative Verifier Gates (V1-V5) wired to canonical RequirementMapper + Critic catalog."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ple.engineering.t04_bom_reconciler_and_pricer import (
    CostRates,
    DiscrepancyRecord,
    EquipmentItem,
    PowerChainInputs,
    PriceEntry,
    audit_topology_symmetry,
    check_unit_compatibility,
    independent_recalc_audit,
    reconcile_three_sources,
    validate_items_schema,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
)


@dataclass(frozen=True)
class GateVerdict:
    gate_id: str
    title: str
    veto: bool
    passed: bool
    findings: tuple[str, ...]


def _make_file_exists_predicate(artifact_name: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        root = Path(str(bundle["workspace_dir"]))
        p = root / artifact_name
        if not p.exists():
            return False, f"Missing artifact: {p.name}"
        size = p.stat().st_size
        return size > 0, f"size={size} bytes"

    return _check


def _make_markdown_keywords_predicate(
    artifact_name: str, keywords: Sequence[str]
) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    kw_tuple = tuple(keywords)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        root = Path(str(bundle["workspace_dir"]))
        p = root / artifact_name
        if not p.exists():
            return False, f"Missing markdown file: {p.name}"
        content = p.read_text(encoding="utf-8", errors="replace").lower()
        missing = [kw for kw in kw_tuple if kw.lower() not in content]
        if missing:
            return False, f"Missing required sections/keywords: {missing}"
        return True, f"All {len(kw_tuple)} required sections present"

    return _check


def _make_context_flag_predicate(flag_key: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        val = bundle.get(flag_key)
        if val is True:
            return True, f"{flag_key}=True"
        return False, f"{flag_key}={val!r}"

    return _check


def run_t04_verifier_gates(
    workspace_dir: Path,
    items: Sequence[EquipmentItem],
    price_book: dict[str, PriceEntry],
    rates: CostRates,
    power_chain: PowerChainInputs,
    xlsx_path: Path,
    boe_md_path: Path,
    redundancy: str = "2N",
    s_max_m: float = 2.4,
    run_libreoffice: bool = True,
) -> dict[str, Any]:
    """Executes all 5 T04 verification gates and canonical RequirementMapper coverage audit."""
    verdicts: list[GateVerdict] = []

    # V1: Traceability, Schema, CSI Div 26 & Three-Way Discrepancy Log (VETO)
    v1_errors = validate_items_schema(items)
    discrepancies: list[DiscrepancyRecord] = []
    try:
        discrepancies = reconcile_three_sources(items)
    except ValueError as exc:
        v1_errors.append(str(exc))
    verdicts.append(
        GateVerdict(
            gate_id="V1_TRACEABILITY_AND_RECONCILIATION",
            title="图纸溯源、CSI Div 26 编码、位号唯一性与三方差异日志",
            veto=True,
            passed=(len(v1_errors) == 0),
            findings=tuple(v1_errors),
        )
    )

    # V2: Topology Symmetry, Busway End Conservation, Hangers & IT Power Chain (VETO)
    topo = audit_topology_symmetry(
        items, redundancy=redundancy, s_max_m=s_max_m, power_chain=power_chain
    )
    verdicts.append(
        GateVerdict(
            gate_id="V2_TOPOLOGY_AND_POWER_CHAIN",
            title="2N 对称性、母线槽端部/吊架守恒与 IT 负载功率链校核",
            veto=True,
            passed=topo.passed,
            findings=topo.violations,
        )
    )

    # V3: Unit Iron Law & OFCI/CFCI Cost Boundary (VETO)
    v3_errors: list[str] = []
    try:
        check_unit_compatibility(items, price_book)
    except (AssertionError, KeyError) as exc:
        v3_errors.append(str(exc))
    verdicts.append(
        GateVerdict(
            gate_id="V3_UNIT_AND_INTERFACE_BOUNDARY",
            title="单位铁律 (qty_unit == rate_unit) 与 OFCI/CFCI 界面切分",
            veto=True,
            passed=(len(v3_errors) == 0),
            findings=tuple(v3_errors),
        )
    )

    # V4: Live Formulas, Zero Excel Errors & Exact 0.00 Independent Recalc (VETO)
    recalc = independent_recalc_audit(
        xlsx_path=xlsx_path, items=items, rates=rates, run_libreoffice=run_libreoffice
    )
    v4_findings = (
        recalc["formula_violations"]
        + recalc["excel_errors"]
        + [f"{k}: {v}" for k, v in recalc["recalc_diffs"].items()]
    )
    verdicts.append(
        GateVerdict(
            gate_id="V4_LIVE_FORMULAS_AND_ZERO_DIFF",
            title="Excel 活公式合规、LibreOffice 零错误与 0.00 独立双算",
            veto=True,
            passed=recalc["passed"],
            findings=tuple(v4_findings),
        )
    )

    # V5: BOE & Narrative Completeness via canonical RequirementMapper
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="REQ_T04_XLSX_EXISTS",
            description="Priced BOM Excel workbook exists and is non-empty",
            target_artifact=xlsx_path.name,
            locator="Workbook",
            mandatory=True,
            predicate=_make_file_exists_predicate(xlsx_path.name),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="REQ_T04_BOE_DISCLOSURES",
            description=(
                "BOE discloses AACE class, rollup order, inclusions/exclusions, $/kW, Pareto"
            ),
            target_artifact=boe_md_path.name,
            locator="Section: Basis of Estimate",
            mandatory=True,
            predicate=_make_markdown_keywords_predicate(
                boe_md_path.name,
                ["AACE", "Contingency", "OFCI", "CFCI", "$/kW", "Pareto"],
            ),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="REQ_T04_ZERO_RECALC_DIFF",
            description="Independent recalculation matches Excel cached totals to 0.00",
            target_artifact=xlsx_path.name,
            locator="Tab: Executive Cost Summary",
            mandatory=True,
            predicate=_make_context_flag_predicate("recalc_passed"),
        )
    )

    results = mapper.verify_all(
        {"workspace_dir": str(workspace_dir), "recalc_passed": recalc["passed"]}
    )
    failures = RequirementMapper.mandatory_failures(results)
    v5_findings = [f"{r.req_id}: {r.detail}" for r in failures]
    verdicts.append(
        GateVerdict(
            gate_id="V5_BOE_AND_REQUIREMENT_COVERAGE",
            title="编制说明完整性与 RequirementMapper 可执行覆盖率",
            veto=False,
            passed=(len(failures) == 0),
            findings=tuple(v5_findings),
        )
    )

    veto_failed = [v.gate_id for v in verdicts if v.veto and not v.passed]
    return {
        "overall_pass": (len(veto_failed) == 0 and len(failures) == 0),
        "veto_failed": veto_failed,
        "verdicts": verdicts,
        "discrepancy_count": len(discrepancies),
        "coverage": {
            "total": len(results),
            "passed": sum(1 for r in results if r.passed),
            "failed": sum(1 for r in results if not r.passed),
            "failed_mandatory": len(failures),
        },
        "recalc": recalc,
    }


# ---------------------------------------------------------------------------
# P1 Critic Defect Samples (8 T04-specific reproducible defect cases)
# ---------------------------------------------------------------------------
T04_CRITIC_DEFECT_CATALOG: tuple[dict[str, Any], ...] = (
    {"id": "DEF-T04-01", "defect": "2N_PDU_ASYMMETRY", "expected_detect": True, "gate": "V2"},
    {"id": "DEF-T04-02", "defect": "MISSING_BUSWAY_END_CAP", "expected_detect": True, "gate": "V2"},
    {
        "id": "DEF-T04-03",
        "defect": "BUSWAY_HANGER_UNDERCOUNT",
        "expected_detect": True,
        "gate": "V2",
    },
    {"id": "DEF-T04-04", "defect": "UNIT_MISMATCH_LF_VS_M", "expected_detect": True, "gate": "V3"},
    {
        "id": "DEF-T04-05",
        "defect": "OFCI_MATERIAL_CHARGED_TO_CONTRACTOR",
        "expected_detect": True,
        "gate": "V4",
    },
    {
        "id": "DEF-T04-06",
        "defect": "SILENT_THREE_WAY_DISCREPANCY",
        "expected_detect": True,
        "gate": "V1",
    },
    {
        "id": "DEF-T04-07",
        "defect": "STATIC_HARDCODED_TOTAL_CELL",
        "expected_detect": True,
        "gate": "V4",
    },
    {
        "id": "DEF-T04-08",
        "defect": "TYPICAL_ROW_MULTIPLIER_OMITTED",
        "expected_detect": True,
        "gate": "V2",
    },
)
