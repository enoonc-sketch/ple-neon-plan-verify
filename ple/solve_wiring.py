"""Agent-loop wiring layer for ple/solve.py (Rev 4.0 §8.1–§8.4).

Wires the 7-part core brain into solve() without altering staged-flow internals:
  1. Explicit FSM (ple/fsm.py) driving RECEIVED->DISCOVER->PLAN->EXECUTE->VERIFY->REPAIR->FINALIZE->DONE
  2. Requirements assembly (ple/planner/requirements.py: parse_instruction + RequirementMapper + block_plan_if)
  3. WorkDAG with Rev 4.0 §8.3 priority formula + cycle detection + blocked propagation + inject_repair
  4. BudgetManager (canonical BudgetSplit 0.10/0.65/0.17/0.08, FINALIZE capped at 300s)
  5. IndependentVerifier + UnifiedCritic (replaces critic_legacy in live path)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from ple.fsm import MAX_FIX_ROUNDS, AgentFSM, RunState, StageHandler, drive_fsm
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, WorkDAG, WorkNode
from ple.planner.requirements import (
    RequirementCoverageReport,
    compile_requirements_and_coverage,
)
from ple.quality.verifier import IndependentVerifier, VerificationReport

# Rev 4.0 §8.3 DAG priority formula weights.
# NOTE: These coefficients are initial engineering weights, NOT scientific constants.
# They may be recalibrated based on empirical PLE telemetry.
PRIORITY_WEIGHT_CRITICALITY: Final[float] = 0.40  # C_i: mandatory / criticality score [0, 1]
PRIORITY_WEIGHT_UNLOCK: Final[float] = 0.25       # U_i: downstream unlock leverage [0, 1]
PRIORITY_WEIGHT_RISK: Final[float] = 0.20         # R_i: failure / rework risk [0, 1]
PRIORITY_WEIGHT_PROGRESS: Final[float] = 0.15     # P_i: readiness / prerequisite completeness [0, 1]
PRIORITY_TIME_FLOOR: Final[float] = 0.25          # floor for max(T_i, 0.25)

# Canonical FINALIZE cap (Rev 4.0 §8 / taskbook §三.1): FINALIZE <= 300 s.
FINALIZE_CAP_SECONDS: Final[float] = 300.0


@dataclass(frozen=True)
class WorkItemPriorityInputs:
    """Inputs to the Rev 4.0 §8.3 priority formula for a single WorkItem."""

    item_id: str
    criticality: float = 0.5   # C_i
    unlock: float = 0.0        # U_i
    risk: float = 0.5          # R_i
    progress: float = 0.5      # P_i
    est_time_units: float = 1.0  # T_i


def compute_work_item_priority(inp: WorkItemPriorityInputs) -> float:
    """Compute Rev 4.0 §8.3 priority_i = (0.40*C_i + 0.25*U_i + 0.20*R_i + 0.15*P_i) / max(T_i, 0.25).

    NOTE: Coefficients (0.40, 0.25, 0.20, 0.15) are initial engineering weights,
    not scientific constants.
    """
    numerator = (
        PRIORITY_WEIGHT_CRITICALITY * inp.criticality
        + PRIORITY_WEIGHT_UNLOCK * inp.unlock
        + PRIORITY_WEIGHT_RISK * inp.risk
        + PRIORITY_WEIGHT_PROGRESS * inp.progress
    )
    denom = max(inp.est_time_units, PRIORITY_TIME_FLOOR)
    return round(numerator / denom, 6)


def prioritize_ready_queue(
    dag: WorkDAG,
    priority_meta: Mapping[str, WorkItemPriorityInputs] | None = None,
) -> list[str]:
    """Return dag.ready_queue() sorted descending by Rev 4.0 §8.3 priority formula."""
    ready: Sequence[Any] = dag.ready_queue()
    meta = priority_meta or {}

    def _item_id(entry: Any) -> str:
        if isinstance(entry, str):
            return entry
        # Real canonical WorkDAG.ready_queue() returns WorkNode objects.
        node_id = getattr(entry, "node_id", None)
        if isinstance(node_id, str) and node_id:
            return node_id
        return str(getattr(entry, "id", getattr(entry, "item_id", entry)))

    def _sort_key(entry: Any) -> tuple[float, str]:
        iid = _item_id(entry)
        inp = meta.get(iid, WorkItemPriorityInputs(item_id=iid))
        # Negate priority for descending sort; deterministic tie-break on item_id
        return (-compute_work_item_priority(inp), iid)

    ordered = sorted(ready, key=_sort_key)
    return [_item_id(e) for e in ordered]


def build_capped_budget_manager(
    total_budget_seconds: float,
    *,
    split: BudgetSplit | None = None,
    finalize_cap_seconds: float = FINALIZE_CAP_SECONDS,
) -> BudgetManager:
    """Build canonical BudgetManager with 0.10/0.65/0.17/0.08 split and FINALIZE <= 300s cap."""
    base_split = split if split is not None else BudgetSplit()
    raw_finalize = total_budget_seconds * base_split.finalize
    if total_budget_seconds > 0 and raw_finalize > finalize_cap_seconds:
        capped_finalize_ratio = finalize_cap_seconds / total_budget_seconds
        surplus = base_split.finalize - capped_finalize_ratio
        # Reallocate surplus above 300s cap to WORK (execute) stage
        effective_split = BudgetSplit(
            plan=base_split.plan,
            work=base_split.work + surplus,
            verify=base_split.verify,
            finalize=capped_finalize_ratio,
        )
    else:
        effective_split = base_split
    # FIX (local verification): canonical BudgetManager takes
    # `total_timeout_s`, not `total_seconds` (ple/planner/budget.py).
    return BudgetManager(total_timeout_s=total_budget_seconds, split=effective_split)


def build_work_dag_from_plan(plan: Any) -> WorkDAG:
    """Construct canonical WorkDAG from TaskPlan.work_items (with cycle detection).

    FIX (local verification): the canonical WorkDAG has no `add_item` /
    `validate` methods; nodes are `WorkNode` objects added with
    `add_node`, and cycle validation is `validate_acyclic()`
    (ple/planner/dag.py).

    P3-D6: appends a real ``verify_anchor`` node (phase="VERIFY") depending on
    all WORK nodes so the FSM VERIFY stage has a concrete DAG counterpart and
    ``WorkDAG.inject_repair`` can insert REPAIR nodes before verification.
    """
    dag = WorkDAG()
    work_items = getattr(plan, "work_items", None)
    if work_items is None and isinstance(plan, dict):
        work_items = plan.get("work_items", [])
    work_ids: list[str] = []
    for pos, wi in enumerate(work_items or []):
        wid = str(getattr(wi, "id", None) or (wi.get("id") if isinstance(wi, dict) else "") or f"W{pos + 1}")
        deps = getattr(wi, "depends_on", None)
        if deps is None and isinstance(wi, dict):
            deps = wi.get("depends_on", [])
        title = getattr(wi, "title", None) or getattr(wi, "description", None)
        if title is None and isinstance(wi, dict):
            title = wi.get("title") or wi.get("description") or wid
        dag.add_node(
            WorkNode(
                node_id=wid,
                title=str(title or wid),
                phase="WORK",
                depends_on=list(deps or []),
            )
        )
        work_ids.append(wid)
    # P3-D6: real VERIFY anchor node representing FSM VERIFY over all WORK items.
    dag.add_node(
        WorkNode(
            node_id="verify_anchor",
            title="Verify work deliverables",
            phase="VERIFY",
            depends_on=work_ids,
        )
    )
    # Explicit cycle validation (the constructor only validates nodes
    # passed to it, not nodes added later via add_node).
    dag.validate_acyclic()
    return dag


@dataclass
class SolveContext:
    """Mutable state carried across FSM stages inside solve()."""

    instruction: str
    workspace_root: Path
    budget: BudgetManager
    session_log_path: Path | None = None
    discovery_summary: dict[str, Any] = field(default_factory=dict)
    plan: Any | None = None
    coverage_report: RequirementCoverageReport | None = None
    dag: WorkDAG | None = None
    priority_meta: dict[str, WorkItemPriorityInputs] = field(default_factory=dict)
    artifact_paths: list[str] = field(default_factory=list)
    replay_results: list[dict[str, Any]] = field(default_factory=list)
    worker_claims: list[dict[str, Any]] = field(default_factory=list)
    ledger: Any | None = None
    verification_report: VerificationReport | None = None
    final_output: dict[str, Any] = field(default_factory=dict)
    blocked_plan_reason: str = ""


@dataclass
class StageHooks:
    """Dependency-injected stage callbacks connecting solve.py staged flow to FSM."""

    discover: Callable[[SolveContext], Awaitable[dict[str, Any]]]
    generate_plan: Callable[[SolveContext, Any], Awaitable[Any]]
    execute_item: Callable[[SolveContext, str], Awaitable[dict[str, Any]]]
    finalize: Callable[[SolveContext], Awaitable[dict[str, Any]]]
    verifier: IndependentVerifier
    parser_fn: Callable[[str], Any] | None = None
    is_cancelled: Callable[[], bool] | None = None


async def solve_with_fsm(
    ctx: SolveContext,
    hooks: StageHooks,
    *,
    max_fix_rounds: int = MAX_FIX_ROUNDS,
) -> tuple[RunState, SolveContext]:
    """Run a complete PLE task via the explicit Rev 4.0 §8.1 FSM and 7-part brain."""
    fsm = AgentFSM(
        initial_state=RunState.RECEIVED,
        max_fix_rounds=max_fix_rounds,
        session_log_path=ctx.session_log_path,
    )

    async def _on_received(_: AgentFSM) -> RunState:
        return RunState.DISCOVER

    async def _on_discover(_: AgentFSM) -> RunState:
        ctx.discovery_summary = await hooks.discover(ctx)
        return RunState.PLAN

    async def _on_plan(_: AgentFSM) -> RunState:
        # 1. Run parse_instruction BEFORE asking model for TaskPlan
        pre_report = compile_requirements_and_coverage(
            ctx.instruction,
            plan=None,
            parser_fn=hooks.parser_fn,
        )
        # 2. Model generates TaskPlan informed by parsed instruction + unresolved_questions
        ctx.plan = await hooks.generate_plan(ctx, pre_report)
        # 3. Map every parsed requirement to deliverables/checks via RequirementMapper
        ctx.coverage_report = compile_requirements_and_coverage(
            ctx.instruction,
            plan=ctx.plan,
            parser_fn=hooks.parser_fn,
        )
        # 4. Rev 4.0 §8.2 gate: record unmapped mandatory requirements.
        # P4 fix (T24 pilot): a blocked gate no longer finalizes an
        # empty task; the reason is kept as a limitation and execution
        # proceeds (the live solve() path first runs bounded plan
        # repair rounds with the unmapped list).
        if ctx.coverage_report.gate.blocked:
            ctx.blocked_plan_reason = ctx.coverage_report.gate.reason

        # 5. Build WorkDAG (raises CycleError on cyclic dependencies -> FAILED)
        try:
            ctx.dag = build_work_dag_from_plan(ctx.plan)
        except CycleError as exc:
            ctx.blocked_plan_reason = f"WorkDAG cycle detected: {exc}"
            return RunState.FAILED

        return RunState.EXECUTE

    async def _on_execute(_: AgentFSM) -> RunState:
        assert ctx.dag is not None
        while True:
            if ctx.budget.must_enter_finalize():
                return RunState.FINALIZE
            ready_ids = prioritize_ready_queue(ctx.dag, ctx.priority_meta)
            # P3-D6: skip phase=="VERIFY" anchor nodes here; they are executed
            # by RunState.VERIFY so hooks.execute_item only receives WORK/REPAIR.
            ready_ids = [
                nid for nid in ready_ids
                if ctx.dag.get(nid).phase != "VERIFY"
            ]
            if not ready_ids:
                break
            # FIX (local verification): canonical can_start_work_item
            # requires an estimated duration; the plan carries no
            # per-item estimate, so 0.0 means "start if any work time
            # remains after the verify + finalize reserves".
            if not ctx.budget.can_start_work_item(0.0):
                return RunState.VERIFY if ctx.budget.can_start_verify() else RunState.FINALIZE

            item_id = ready_ids[0]
            outcome = await hooks.execute_item(ctx, item_id)
            if outcome.get("ok", False):
                ctx.dag.mark_done(item_id)
                for p in outcome.get("artifacts", ()):
                    if p not in ctx.artifact_paths:
                        ctx.artifact_paths.append(p)
                if "replay" in outcome:
                    ctx.replay_results.append(outcome["replay"])
                if "worker_claim" in outcome:
                    ctx.worker_claims.append(outcome["worker_claim"])
            else:
                # FIX (local verification): canonical mark_failed
                # requires an error string (ple/planner/dag.py).
                ctx.dag.mark_failed(
                    item_id, str(outcome.get("error", "work item failed"))
                )

        return RunState.VERIFY if ctx.budget.can_start_verify() else RunState.FINALIZE

    async def _on_verify(machine: AgentFSM) -> RunState:
        mapper = ctx.coverage_report.mapper if ctx.coverage_report is not None else None
        ctx.verification_report = hooks.verifier.verify(
            workspace_root=ctx.workspace_root,
            requirement_mapper=mapper,
            artifact_paths=ctx.artifact_paths,
            replay_results=ctx.replay_results,
            ledger=ctx.ledger,
            worker_claims=ctx.worker_claims,
        )
        if ctx.verification_report.overall_passed:
            return RunState.FINALIZE
        if machine.can_repair and not ctx.budget.must_enter_finalize():
            return RunState.REPAIR
        return RunState.FINALIZE

    async def _on_repair(machine: AgentFSM) -> RunState:
        assert ctx.dag is not None
        assert ctx.verification_report is not None
        repair_id = f"repair_round_{machine.repair_rounds}"
        # P3-D6: exercise canonical WorkDAG.inject_repair against verify_anchor.
        # inject_repair inserts the REPAIR node as a prerequisite of verify_anchor,
        # resets verify_anchor to PENDING, and unblocks any BLOCKED nodes, matching
        # the FSM transition back to EXECUTE before re-running VERIFY.
        repair_node = WorkNode(
            node_id=repair_id,
            title=f"Repair round {machine.repair_rounds}",
            phase="REPAIR",
            depends_on=[],
        )
        ctx.dag.inject_repair(repair_node, "verify_anchor")
        ctx.priority_meta[repair_id] = WorkItemPriorityInputs(
            item_id=repair_id,
            criticality=1.0,
            unlock=1.0,
            risk=0.9,
            progress=1.0,
            est_time_units=0.5,
        )
        return RunState.EXECUTE

    async def _on_finalize(_: AgentFSM) -> RunState:
        ctx.final_output = await hooks.finalize(ctx)
        return RunState.DONE

    handlers: dict[RunState, StageHandler] = {
        RunState.RECEIVED: _on_received,
        RunState.DISCOVER: _on_discover,
        RunState.PLAN: _on_plan,
        RunState.EXECUTE: _on_execute,
        RunState.VERIFY: _on_verify,
        RunState.REPAIR: _on_repair,
        RunState.FINALIZE: _on_finalize,
    }
    final_state = await drive_fsm(fsm, handlers, is_cancelled=hooks.is_cancelled)
    return final_state, ctx