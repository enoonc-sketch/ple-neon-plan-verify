from __future__ import annotations

from typing import Any

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

from .mep_routing import MepProblemSpec, MepSolution, OrthogonalStratifiedMepSolver


def build_mep_work_dag() -> WorkDAG:
    """按 T19 §五 Plan -> Execute -> Verify 构造显式 DAG。"""
    nodes = [
        WorkNode(
            node_id="W1_DISCOVER_SPEC",
            title=(
                "Parse data hall geometry, beams, sprinklers, NEC keep-outs, "
                "rows, CRAHs, and services"
            ),
            phase="PLAN",
            depends_on=[],
        ),
        WorkNode(
            node_id="W2_STRATIFY_AND_ROUTE",
            title=(
                "Allocate vertical Z-bands, horizontal corridors, "
                "multi-segment trunks/branches/drops, and supports"
            ),
            phase="WORK",
            depends_on=["W1_DISCOVER_SPEC"],
        ),
        WorkNode(
            node_id="W3_VERIFY_GATES",
            title=(
                "Run independent Gate 1 (clash/clear_height/sprinkler/"
                "power_telecom/NEC) + Gate 2 (coverage) + 25mm margin"
            ),
            phase="VERIFY",
            depends_on=["W2_STRATIFY_AND_ROUTE"],
        ),
        WorkNode(
            node_id="W4_EMIT_DELIVERABLES",
            title=(
                "Write solution.py, 3D schedule JSON/CSV, plan/section figures, "
                "and verify readback in task container"
            ),
            phase="FINALIZE",
            depends_on=["W3_VERIFY_GATES"],
        ),
    ]
    return WorkDAG(nodes)


def build_mep_requirement_mapper(
    target_artifact: str = "solution.py",
) -> RequirementMapper:
    """把 T19 全部一票否决项注册为可执行校验，彻底取代描述性文字。"""
    mapper = RequirementMapper()

    def _check_gate1(ctx: dict[str, Any]) -> tuple[bool, str]:
        sol: MepSolution = ctx["solution"]
        r = sol.report_strict_25mm
        if r.gate1_geometry_pass:
            msg = (
                "0 hard/soft clashes at +25mm tol; "
                f"min_clearance={r.min_clearance_mm:.1f}mm"
            )
            return True, msg
        return False, f"Gate 1 failed: {r.violation_counts}"

    def _check_clear_height(ctx: dict[str, Any]) -> tuple[bool, str]:
        r = ctx["solution"].report_strict_25mm
        n = r.violation_counts.get("clear_height", 0)
        if n == 0:
            return True, "All overhead segments >= min_mep_clear"
        return False, f"clear_height violations={n}"

    def _check_sprinkler(ctx: dict[str, Any]) -> tuple[bool, str]:
        r = ctx["solution"].report_strict_25mm
        n = r.violation_counts.get("sprinkler_obstruction_offset", 0)
        if n == 0:
            return True, "NFPA 13 sprinkler clearance satisfied"
        return False, f"sprinkler violations={n}"

    def _check_power_telecom(ctx: dict[str, Any]) -> tuple[bool, str]:
        r = ctx["solution"].report_strict_25mm
        n = r.violation_counts.get("power_telecom_separation", 0)
        if n == 0:
            return True, "Power/telecom separation satisfied"
        return False, f"power_telecom violations={n}"

    def _check_coverage(ctx: dict[str, Any]) -> tuple[bool, str]:
        r = ctx["solution"].report_strict_25mm
        if r.gate2_coverage_pass:
            msg = (
                f"Rows={len(r.row_coverage)}/100%, "
                f"Services={len(r.service_coverage)}/100%, "
                f"CRAHs={r.crah_reached}/{r.crah_total}, "
                f"supports={r.support_count}, drops={r.drop_count}"
            )
            return True, msg
        msg = (
            f"Coverage incomplete: rows={r.row_coverage}, "
            f"CRAHs={r.crah_reached}/{r.crah_total}, "
            f"support_viols={r.violation_counts.get('support', 0)}"
        )
        return False, msg

    requirements = [
        ExecutableRequirement(
            req_id="REQ-CLASH-0",
            description="Zero hard/soft clash (+25mm)",
            target_artifact=target_artifact,
            locator="solution.py::segments",
            mandatory=True,
            predicate=_check_gate1,
        ),
        ExecutableRequirement(
            req_id="REQ-CLEAR-H",
            description="Minimum MEP clear height",
            target_artifact=target_artifact,
            locator="solution.py::segments.z",
            mandatory=True,
            predicate=_check_clear_height,
        ),
        ExecutableRequirement(
            req_id="REQ-NFPA13",
            description="NFPA 13 sprinkler obstruction offset",
            target_artifact=target_artifact,
            locator="solution.py::segments",
            mandatory=True,
            predicate=_check_sprinkler,
        ),
        ExecutableRequirement(
            req_id="REQ-PWR-TEL",
            description="Power vs telecom separation",
            target_artifact=target_artifact,
            locator="solution.py::segments",
            mandatory=True,
            predicate=_check_power_telecom,
        ),
        ExecutableRequirement(
            req_id="REQ-COV-100",
            description="100% row/service/CRAH coverage + supports + drops",
            target_artifact=target_artifact,
            locator="solution.py::segments+supports",
            mandatory=True,
            predicate=_check_coverage,
        ),
    ]
    for req in requirements:
        mapper.register(req)
    return mapper


def run_mep_pipeline(
    instruction: str,
    spec: MepProblemSpec,
    agent_timeout_sec: float = 21600.0,
) -> tuple[
    ParsedInstruction,
    WorkDAG,
    BudgetSplit,
    MepSolution,
    list[VerificationResult],
]:
    budget = BudgetManager(total_timeout_s=agent_timeout_sec)
    split = budget.split
    parsed = parse_instruction(instruction)
    dag = build_mep_work_dag()

    dag.mark_done("W1_DISCOVER_SPEC")
    solver = OrthogonalStratifiedMepSolver()
    solution = solver.solve(spec)
    dag.mark_done("W2_STRATIFY_AND_ROUTE")

    mapper = build_mep_requirement_mapper()
    results = mapper.verify_all({"solution": solution})
    failures = RequirementMapper.mandatory_failures(results)
    can_finalize = len(failures) == 0

    if can_finalize and budget.can_start_verify():
        dag.mark_done("W3_VERIFY_GATES")
        dag.mark_done("W4_EMIT_DELIVERABLES")
    else:
        dag.mark_failed("W3_VERIFY_GATES", "RequirementMapper gate failed")
    return parsed, dag, split, solution, results
