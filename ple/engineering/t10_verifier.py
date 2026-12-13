from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ple.engineering.t10_foundation_comparison import (
    GAMMA_WATER,
    BuildingInput,
    BuildingRecommendation,
    DesignCriteria,
    align_elevations,
    vesic_factors,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, WorkDAG, WorkNode
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
    VerificationResult,
)

T10_MANDATORY_REQ_IDS: list[str] = [
    "T10-VETO-01",
    "T10-REQ-02",
    "T10-VETO-03",
    "T10-REQ-04",
]


@dataclass
class GateResult:
    gate_id: str
    veto: bool
    passed: bool
    details: str


@dataclass
class VerificationSummary:
    gates: list[GateResult] = field(default_factory=list)
    coverage_results: list[VerificationResult] = field(default_factory=list)

    @property
    def passed_all_vetos(self) -> bool:
        return all(g.passed for g in self.gates if g.veto) and (
            len(RequirementMapper.mandatory_failures(self.coverage_results)) == 0
        )

    @property
    def passed_all(self) -> bool:
        return all(g.passed for g in self.gates) and (
            len(RequirementMapper.mandatory_failures(self.coverage_results)) == 0
        )


def _independent_q_all_net(bldg: BuildingInput, rec: BuildingRecommendation, criteria: DesignCriteria) -> float:
    """Independent recomputation of spread footing net allowable bearing capacity (for <0.5% cross-check)."""
    prof = align_elevations(bldg, criteria)
    layer = prof.strata_below_bof[0]
    b = rec.spread.footing_width_b_m
    if 0.0 < prof.overex_required_m <= criteria.max_overex_depth_m:
        gamma_above = bldg.fill_gamma_kn_m3 if prof.net_cut_fill_m > 0 else layer.gamma_kn_m3
        q0 = gamma_above * bldg.footing_depth_m
        if prof.gwt_elev_m > prof.bof_elev_m:
            q0 -= min(bldg.footing_depth_m, prof.gwt_elev_m - prof.bof_elev_m) * GAMMA_WATER
        nc, nq, ng = vesic_factors(bldg.fill_phi_deg)
        phi = math.radians(bldg.fill_phi_deg)
        df_b = min(1.0, bldg.footing_depth_m / b)
        sq = 1.0 + math.tan(phi)
        dq = 1.0 + 2.0 * math.tan(phi) * ((1.0 - math.sin(phi)) ** 2) * df_b
        g_eff = (
            bldg.fill_gamma_kn_m3 - GAMMA_WATER
            if (prof.bof_elev_m - 0.5 * b) < prof.gwt_elev_m
            else bldg.fill_gamma_kn_m3
        )
        q_ult = q0 * nq * sq * dq + 0.5 * g_eff * b * ng * 0.6
        return max(0.0, (q_ult - q0) / criteria.fs_bearing_min)

    gamma_above = bldg.fill_gamma_kn_m3 if prof.net_cut_fill_m > 0 else layer.gamma_kn_m3
    q0 = gamma_above * bldg.footing_depth_m
    if prof.gwt_elev_m > prof.bof_elev_m:
        q0 -= min(bldg.footing_depth_m, prof.gwt_elev_m - prof.bof_elev_m) * GAMMA_WATER

    df_b = min(1.0, bldg.footing_depth_m / b)
    if layer.is_cohesive and layer.su_kpa is not None:
        q_ult = 5.14 * layer.su_kpa * 1.2 * (1.0 + 0.4 * df_b) + q0
    else:
        nc, nq, ng = vesic_factors(layer.phi_deg)
        phi = math.radians(layer.phi_deg)
        sc = 1.0 + (nq / nc) if nc > 0 else 1.0
        sq = 1.0 + math.tan(phi)
        dc = 1.0 + 0.4 * df_b
        dq = 1.0 + 2.0 * math.tan(phi) * ((1.0 - math.sin(phi)) ** 2) * df_b
        g_eff = (
            layer.gamma_kn_m3 - GAMMA_WATER
            if (prof.bof_elev_m - 0.5 * b) < prof.gwt_elev_m
            else layer.gamma_kn_m3
        )
        q_ult = layer.c_prime_kpa * nc * sc * dc + q0 * nq * sq * dq + 0.5 * g_eff * b * ng * 0.6
    return max(0.0, (q_ult - q0) / criteria.fs_bearing_min)


def _independent_rap_upper_mm(bldg: BuildingInput, rec: BuildingRecommendation) -> float:
    """Independent recomputation of RAP Upper Reinforced Zone compression."""
    b = rec.rap.footing_width_b_m
    q_sust = (bldg.col_dead_kn + 0.5 * bldg.col_live_kn) / (b * b)
    q_fill = max(0.0, bldg.ffe_elev_m - bldg.existing_elev_m) * bldg.fill_gamma_kn_m3
    return ((q_sust + q_fill) * rec.rap.pier_length_m / rec.rap.e_comp_kpa) * 1000.0


def build_t10_requirement_mapper() -> RequirementMapper:
    """Builds canonical RequirementMapper covering all T10 §9 & §10 mandatory checks."""
    mapper = RequirementMapper()

    def _chk_six_elevations(ctx: dict[str, Any]) -> tuple[bool, str]:
        recs: list[BuildingRecommendation] = ctx["results"]
        if len(recs) != 6:
            return False, f"Found {len(recs)} buildings, expected 6"
        bofs = {round(r.aligned_profile.bof_elev_m, 2) for r in recs}
        soils = {r.aligned_profile.strata_below_bof[0].soil for r in recs}
        if len(bofs) == 1 and len(soils) == 1:
            return False, "All 6 buildings have identical BOF and bearing soil (suspected campus-wide averaging)"
        return True, f"6 buildings aligned; distinct BOFs={len(bofs)}, distinct bearing soils={len(soils)}"

    def _chk_fill_surcharge(ctx: dict[str, Any]) -> tuple[bool, str]:
        recs: list[BuildingRecommendation] = ctx["results"]
        fill_bldgs = [r for r in recs if r.aligned_profile.net_cut_fill_m > 0.01]
        missing = [r.bldg_id for r in fill_bldgs if r.aligned_profile.areal_fill_surcharge_kpa <= 0.0]
        if missing:
            return False, f"Fill buildings missing areal surcharge: {missing}"
        return True, f"All {len(fill_bldgs)} fill buildings include unattenuated areal fill surcharge"

    def _chk_two_zone_and_bulging(ctx: dict[str, Any]) -> tuple[bool, str]:
        recs: list[BuildingRecommendation] = ctx["results"]
        bad: list[str] = []
        for r in recs:
            if abs(r.rap.s_total_mm - (r.rap.s_upper_mm + r.rap.s_lower_mm)) > 0.05:
                bad.append(f"{r.bldg_id}:two_zone_sum")
            if r.rap.fs_bulging <= 0:
                bad.append(f"{r.bldg_id}:bulging_missing")
            if r.aligned_profile.has_soft_organic_clay and r.recommended_system == "AGGREGATE_PIER":
                bad.append(f"{r.bldg_id}:rap_recommended_in_soft_organic_clay")
        if bad:
            return False, f"RAP integrity failures: {bad}"
        return True, "All 6 RAP models include S_upper + S_lower and valid bulging checks"

    def _chk_report_sections(ctx: dict[str, Any]) -> tuple[bool, str]:
        md: str = ctx.get("report_markdown", "")
        required = ["Section 1", "Section 2", "Section 3", "Section 4", "Section 5"]
        missing = [s for s in required if s not in md]
        if missing:
            return False, f"Report missing sections: {missing}"
        missing_bldgs = [r.bldg_id for r in ctx["results"] if r.bldg_id not in md]
        if missing_bldgs:
            return False, f"Report missing building subsections: {missing_bldgs}"
        return True, "All 5 required sections and 6 building evaluations present in report"

    mapper.register(
        ExecutableRequirement(
            req_id="T10-VETO-01",
            description="6栋建筑逐栋钻孔映射与绝对高程对齐 (无一刀切平均)",
            target_artifact="campus_t10_results.json",
            locator="json:aligned_profile",
            mandatory=True,
            predicate=_chk_six_elevations,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T10-REQ-02",
            description="填方区楼栋全部计入大面积新填土自重附加应力",
            target_artifact="campus_t10_results.json",
            locator="json:areal_fill_surcharge_kpa",
            mandatory=True,
            predicate=_chk_fill_surcharge,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T10-VETO-03",
            description="碎石桩双区沉降(S_upper+S_lower)与鼓胀稳定校核完整",
            target_artifact="campus_t10_results.json",
            locator="json:rap",
            mandatory=True,
            predicate=_chk_two_zone_and_bulging,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T10-REQ-04",
            description="报告包含 Section 1-5 标准结构与 6 栋逐栋评审",
            target_artifact="foundation_strategy_report.md",
            locator="Sections 1-5",
            mandatory=True,
            predicate=_chk_report_sections,
        )
    )
    return mapper


def run_t10_verifier(
    buildings: list[BuildingInput],
    results: list[BuildingRecommendation],
    criteria: DesignCriteria,
    report_markdown: str,
    rel_tol: float = 0.005,
    mapper: RequirementMapper | None = None,
) -> VerificationSummary:
    """Executes all T10 verifier gates including independent <0.5% dual-script cross-check."""
    summary = VerificationSummary()
    bldg_map = {b.bldg_id: b for b in buildings}

    # Gate 1 [VETO]: Independent dual-script cross-check (< 0.5%)
    drifts: list[str] = []
    for rec in results:
        bldg = bldg_map[rec.bldg_id]
        q_ind = _independent_q_all_net(bldg, rec, criteria)
        if q_ind > 0:
            rel_q = abs(q_ind - rec.spread.q_all_net_kpa) / q_ind
            if rel_q > rel_tol:
                drifts.append(f"{rec.bldg_id}:q_all_net drift={rel_q * 100:.2f}%")
        su_ind = _independent_rap_upper_mm(bldg, rec)
        if su_ind > 0:
            rel_su = abs(su_ind - rec.rap.s_upper_mm) / su_ind
            if rel_su > rel_tol:
                drifts.append(f"{rec.bldg_id}:s_upper drift={rel_su * 100:.2f}%")

    summary.gates.append(
        GateResult(
            gate_id="G-VETO-CROSSCHECK",
            veto=True,
            passed=len(drifts) == 0,
            details=(
                "Independent dual-script error < 0.5% on all 12 models"
                if not drifts
                else f"Drift exceeded 0.5%: {drifts}"
            ),
        )
    )

    # Gate 2: Differential settlement & Liquefaction coverage
    liq_unhandled = [
        r.bldg_id
        for r in results
        if r.aligned_profile.liquefaction_risk and r.recommended_system == "SPREAD_FOOTING"
    ]
    summary.gates.append(
        GateResult(
            gate_id="G-LIQ-AND-DIFF",
            veto=False,
            passed=len(liq_unhandled) == 0 and all(r.diff_settlement_mm >= 0 for r in results),
            details="Liquefaction and differential settlement verified"
            if not liq_unhandled
            else f"Liquefaction risk left on spread footing: {liq_unhandled}",
        )
    )

    # Gate 3: Canonical RequirementMapper executable coverage
    active_mapper = mapper or build_t10_requirement_mapper()
    cov_results = active_mapper.verify_all({"results": results, "report_markdown": report_markdown})
    mapped_ids = {r.req_id for r in cov_results}
    missing_mandatory = [rid for rid in T10_MANDATORY_REQ_IDS if rid not in mapped_ids]
    if missing_mandatory:
        raise UnmappedMandatoryRequirementError(f"Unmapped mandatory requirements: {missing_mandatory}")

    summary.coverage_results = cov_results
    failures = RequirementMapper.mandatory_failures(cov_results)
    summary.gates.append(
        GateResult(
            gate_id="G-REQUIREMENT-MAP",
            veto=True,
            passed=len(failures) == 0,
            details=f"Coverage {len(cov_results) - len(failures)}/{len(cov_results)} mandatory checks passed",
        )
    )
    return summary


def build_t10_budget(total_timeout_s: float = 21_600.0) -> BudgetManager:
    """Creates canonical BudgetManager for T10 with standard 0.10/0.65/0.17/0.08 split."""
    return BudgetManager(total_timeout_s=total_timeout_s, split=BudgetSplit())


def build_t10_dag(building_ids: list[str]) -> WorkDAG:
    """Constructs the NEON staged execution WorkDAG for T10 (Plan -> Per-Bldg Work -> Verify -> Finalize)."""
    nodes: list[WorkNode] = [
        WorkNode("W0_PARSE_AND_ELEV", "Parse campus inputs & align absolute elevations for 6 buildings", "PLAN")
    ]
    bldg_nodes: list[str] = []
    for bid in building_ids:
        nid = f"W1_CALC_{bid.replace('-', '_')}"
        nodes.append(
            WorkNode(
                nid,
                f"Run Option A (Spread) & Option B (RAP) + diff/liq for {bid}",
                "WORK",
                depends_on=["W0_PARSE_AND_ELEV"],
            )
        )
        bldg_nodes.append(nid)
    nodes.append(
        WorkNode(
            "W2_COST_MATRIX_REPORT",
            "Synthesize 6-building cost/schedule matrix & Sections 1-5 report",
            "WORK",
            depends_on=bldg_nodes,
        )
    )
    nodes.append(
        WorkNode(
            "W3_INDEP_VERIFY",
            "Independent fresh-session dual-script cross-check (<0.5%) & veto gates",
            "VERIFY",
            depends_on=["W2_COST_MATRIX_REPORT"],
        )
    )
    nodes.append(
        WorkNode(
            "W4_FINALIZE",
            "Package final artifacts & honest final summary",
            "FINALIZE",
            depends_on=["W3_INDEP_VERIFY"],
        )
    )
    return WorkDAG(nodes)


__all__ = [
    "T10_MANDATORY_REQ_IDS",
    "CycleError",
    "GateResult",
    "UnmappedMandatoryRequirementError",
    "VerificationSummary",
    "build_t10_budget",
    "build_t10_dag",
    "build_t10_requirement_mapper",
    "run_t10_verifier",
]
