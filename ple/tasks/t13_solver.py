"""T13 staged solver planner wired to T17 v3 canonical parser, DAG, budget, and protocol guards."""

from __future__ import annotations

from dataclasses import dataclass

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.protocol.p01_p08_guards import InFlightRouter


@dataclass
class T13RunPlan:
    """Complete execution plan for T13 engineers-estimate-check."""

    parsed: ParsedInstruction
    dag: WorkDAG
    budget: BudgetManager
    router: InFlightRouter


def build_t13_plan(
    instruction: str,
    total_timeout_s: float = 6 * 3600,
    split: BudgetSplit | None = None,
) -> T13RunPlan:
    """Builds validated T13 DAG, BudgetManager, and InFlightRouter."""
    parsed = parse_instruction(instruction)
    budget = BudgetManager(total_timeout_s=total_timeout_s, split=split)
    router = InFlightRouter()

    nodes: list[WorkNode] = [
        WorkNode(
            "N1_DISCOVER",
            "Discover workspace files & check truncation (P-05)",
            "PLAN",
            [],
        ),
        WorkNode(
            "N2_ORIG_SCAN",
            "Programmatic 100% scan of original OPCC workbook",
            "WORK",
            ["N1_DISCOVER"],
        ),
        WorkNode(
            "N3_EXTRACT_BASIS",
            "Extract schedule dates, AACE maturity, DOT rates & tax/bond rules",
            "WORK",
            ["N1_DISCOVER"],
        ),
        WorkNode(
            "N4_5D_AUDIT",
            "5D forensic audit: arith, scope/unit, Pareto 80%, midpoint esc, markups/O&M",
            "WORK",
            ["N2_ORIG_SCAN", "N3_EXTRACT_BASIS"],
        ),
        WorkNode(
            "N5_BRIDGE_SENS",
            "Build balanced waterfall bridge & 3-factor bond sensitivity matrix",
            "WORK",
            ["N4_5D_AUDIT"],
        ),
        WorkNode(
            "N6_GEN_DELIV",
            "Generate revised_opcc_live.xlsx (live formulas) & 5-section audit report",
            "WORK",
            ["N5_BRIDGE_SENS"],
        ),
        WorkNode(
            "N7_INDEP_VERIFY",
            "Independent dual-script verification (Gates V1-V5)",
            "VERIFY",
            ["N6_GEN_DELIV"],
            max_retries=0,
        ),
        WorkNode(
            "N8_FINALIZE",
            "Emit honest final summary & deliverable manifest",
            "FINALIZE",
            ["N7_INDEP_VERIFY"],
        ),
    ]
    dag = WorkDAG(nodes)
    dag.validate_acyclic()
    return T13RunPlan(parsed=parsed, dag=dag, budget=budget, router=router)
