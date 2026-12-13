"""Staged-flow wiring helpers connecting ple/solvers/registry.py to ple/solve.py.

This module intentionally lives under `ple/solvers/registry_wiring.py` so it
never collides with D1's `ple/solve_wiring.py`.

IMPORTANT — LOCAL VERIFICATION NOTE:
Because `ple-harness-P2-D1-verified.zip` was not attached in D2, the exact
call signature of `ple/engineering/ledger.py::new_evidence(...)` and the
internal local variable names of `ple/solve.py::_run_staged(...)` were not
provided. `record_solver_evidence(...)` is therefore designed as a thin,
one-line adapter supporting both standard `new_evidence` callables and
duck-typed ledger objects, to be verified against local `ledger.py` on merge.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ple.solvers.registry import (
    DispatchDecision,
    SolverExecutionResult,
    SolverRegistry,
    get_default_registry,
)

EvidenceLevel = Literal["E1", "E2", "E3", "E4", "EX"]


@dataclass(frozen=True)
class WorkItemDispatchOutcome:
    """Result of running one staged work_item through registry -> solver/worker."""

    work_item_id: str
    decision: DispatchDecision
    executed_by: Literal["SOLVER", "MODEL_WORKER"]
    solver_result: SolverExecutionResult | None
    worker_output: Any
    evidence_ids: tuple[str, ...]
    fallback_reason: str | None
    requires_verification: bool = True

    def __post_init__(self) -> None:
        if not self.requires_verification:
            raise ValueError(
                "Work item outputs must always proceed to verifier.py + UnifiedCritic"
            )


def _stable_digest(payload: Any) -> str:
    """Compute a short deterministic SHA-256 digest for evidence traceability."""
    try:
        raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    except Exception:  # noqa: BLE001
        raw = repr(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def record_solver_evidence(
    ledger: Any,
    work_item: Mapping[str, Any],
    decision: DispatchDecision,
    result: SolverExecutionResult,
    *,
    evidence_level: EvidenceLevel = "E2",
    new_evidence_fn: Callable[..., Any] | None = None,
) -> tuple[str, ...]:
    """One-line adapter recording deterministic solver output into `ledger`.

    Returns a tuple of newly created `evidence_ids` (non-empty on success).
    Pending local merge check: verify `ledger.py::new_evidence` parameter names
    against this adapter in the D1 repository.
    """
    if not result.ok or decision.solver is None:
        return ()

    work_item_id = str(work_item.get("id") or "unknown")
    spec = decision.solver
    digest = _stable_digest(result.outputs)
    evidence_id = f"ev_solver_{spec.pairing_code.lower()}_{work_item_id}_{digest}"

    record_payload: dict[str, Any] = {
        "evidence_id": evidence_id,
        "evidence_level": evidence_level,
        "work_item_id": work_item_id,
        "solver_id": spec.solver_id,
        "source": f"{spec.module_path}:{spec.entrypoint}",
        "output_digest": digest,
        "outputs": result.outputs,
        "requires_verification": True,
    }

    if new_evidence_fn is not None:
        created = new_evidence_fn(ledger, record_payload)
        if isinstance(created, str) and created:
            return (created,)
        if isinstance(created, Mapping) and created.get("evidence_id"):
            return (str(created["evidence_id"]),)
        return (evidence_id,)

    if ledger is None:
        return (evidence_id,)

    # Duck-typed ledger integration (to be verified against local ple/engineering/ledger.py)
    if hasattr(ledger, "add_evidence") and callable(ledger.add_evidence):
        ledger.add_evidence(record_payload)
    elif hasattr(ledger, "records") and isinstance(ledger.records, list):
        ledger.records.append(record_payload)
    elif isinstance(ledger, dict):
        ledger.setdefault("evidence", []).append(record_payload)
        ids = ledger.setdefault("evidence_ids", [])
        if isinstance(ids, list):
            ids.append(evidence_id)

    return (evidence_id,)


def execute_work_item_with_registry(
    work_item: Mapping[str, Any],
    *,
    task_plan: Any | None = None,
    registry: SolverRegistry | None = None,
    structured_inputs: Mapping[str, Any] | None = None,
    ledger: Any = None,
    model_worker: Callable[[Mapping[str, Any], DispatchDecision, str | None], Any]
    | None = None,
    new_evidence_fn: Callable[..., Any] | None = None,
    callable_override: Callable[..., Any] | None = None,
    evidence_level: EvidenceLevel = "E2",
    log_fn: Callable[[str], None] | None = None,
) -> WorkItemDispatchOutcome:
    """Run one staged work_item: registry first, deterministic solver if matched,
    explicit fallback to model_worker otherwise. Never exempts from verification.
    """
    work_item_id = str(work_item.get("id") or "")
    reg = registry if registry is not None else get_default_registry()
    decision = reg.dispatch(work_item, task_plan=task_plan)

    if log_fn is not None:
        solver_label = decision.solver.solver_id if decision.solver else "None"
        log_fn(
            f"[M5-REGISTRY] work_item={work_item_id} route={decision.route} "
            f"solver={solver_label} score={decision.score:.2f} reason={decision.reason}"
        )

    if decision.route == "SOLVER" and decision.solver is not None:
        solver_result = reg.invoke(
            decision,
            structured_inputs,
            callable_override=callable_override,
        )
        if solver_result.ok:
            ev_ids = record_solver_evidence(
                ledger,
                work_item,
                decision,
                solver_result,
                evidence_level=evidence_level,
                new_evidence_fn=new_evidence_fn,
            )
            enriched_result = SolverExecutionResult(
                solver_id=solver_result.solver_id,
                ok=True,
                outputs=solver_result.outputs,
                evidence_ids=ev_ids,
                fallback_to_model=False,
                error=None,
                requires_verification=True,
            )
            return WorkItemDispatchOutcome(
                work_item_id=work_item_id,
                decision=decision,
                executed_by="SOLVER",
                solver_result=enriched_result,
                worker_output=None,
                evidence_ids=ev_ids,
                fallback_reason=None,
                requires_verification=True,
            )

        # Runtime failure or missing structured inputs -> explicit fallback to model worker
        fallback_reason = solver_result.error or "solver_execution_failed"
        if log_fn is not None:
            log_fn(
                f"[M5-REGISTRY] work_item={work_item_id} solver={decision.solver.solver_id} "
                f"failed ({fallback_reason}); falling back to MODEL_WORKER"
            )
        worker_out = (
            model_worker(work_item, decision, fallback_reason)
            if model_worker is not None
            else None
        )
        return WorkItemDispatchOutcome(
            work_item_id=work_item_id,
            decision=decision,
            executed_by="MODEL_WORKER",
            solver_result=solver_result,
            worker_output=worker_out,
            evidence_ids=(),
            fallback_reason=fallback_reason,
            requires_verification=True,
        )

    # Unmatched, NOT_STARTED, or ambiguous tie -> explicit fallback to model worker
    fallback_reason = decision.reason or "no_matching_solver"
    worker_out = (
        model_worker(work_item, decision, fallback_reason)
        if model_worker is not None
        else None
    )
    return WorkItemDispatchOutcome(
        work_item_id=work_item_id,
        decision=decision,
        executed_by="MODEL_WORKER",
        solver_result=None,
        worker_output=worker_out,
        evidence_ids=(),
        fallback_reason=fallback_reason,
        requires_verification=True,
    )
