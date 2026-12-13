"""T26 (eor-review-corrections) staged solver/planner for google-cloud/gemini-4-neon.

Orchestrates canonical T17 v3 WP-02 / WP-04 modules without modifying T26 engineering logic:
  1. Instruction parsing (ple/planner/parser.py)
  2. Budget allocation & cancel-safe step gating (ple/planner/budget.py)
  3. 6-stage WorkDAG execution with dynamic REPAIR injection (ple/planner/dag.py)
  4. Executable deliverable mapping (ple/quality/requirement_mapper.py)
  5. 4-gate quantitative verification (ple/engineering/change_control_verifier.py)
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ple.engineering.change_control_verifier import (
    GateSummary,
    run_t26_verification_gates,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

LLMStageRunner = Callable[[WorkNode, str, float], dict[str, Any]]

_NODE_ESTIMATES_S: dict[str, float] = {
    "W1_INVENTORY_AND_PARSE": 1800.0,
    "W2_IMPACT_GRAPH_AND_ICD": 1500.0,
    "W3_INDEPENDENT_CALCS": 5400.0,
    "W4_DRAFT_ADDENDA_BP1_BP2": 4200.0,
    "W5_DRAFT_MATRIX_AND_ICD": 2400.0,
    "W6_VERIFY_AND_AUDIT": 1800.0,
}


@dataclass(frozen=True)
class SolverArtifacts:
    change_ctrl_path: str = "change_ctrl_t26.json"
    comment_matrix_path: str = "deliverables/A_PE_Comment_Response_Matrix.md"
    bp1_addendum_path: str = "deliverables/B_BP1_Addendum_Package.md"
    bp2_addendum_path: str = "deliverables/C_BP2_Addendum_Package.md"
    icd_table_path: str = "deliverables/D_Cross_Package_ICD_Reconciliation.md"
    calc_ledger_path: str = "calcs/t26_calc_ledger.json"
    audit_report_path: str = "audit/t26_verification_audit.json"


def build_t26_work_dag() -> WorkDAG:
    """Constructs the 6-stage T26 DAG aligned with Rev 4.0 Plan -> Execute -> Verify."""
    return WorkDAG(
        nodes=[
            WorkNode(
                node_id="W1_INVENTORY_AND_PARSE",
                title="Full PE comment extraction & BP-1/BP-2/Spec baseline inventory",
                phase="PLAN",
                depends_on=[],
            ),
            WorkNode(
                node_id="W2_IMPACT_GRAPH_AND_ICD",
                title="Build directed impact propagation graph & shared interfaces",
                phase="PLAN",
                depends_on=["W1_INVENTORY_AND_PARSE"],
            ),
            WorkNode(
                node_id="W3_INDEPENDENT_CALCS",
                title="Independent Python double-check calcs (ACI 318 / AISC 360 / ASCE 7)",
                phase="WORK",
                depends_on=["W2_IMPACT_GRAPH_AND_ICD"],
            ),
            WorkNode(
                node_id="W4_DRAFT_ADDENDA_BP1_BP2",
                title="Draft synchronized BP-1 & BP-2 Addendum packages with 4-way & Delta",
                phase="WORK",
                depends_on=["W3_INDEPENDENT_CALCS"],
            ),
            WorkNode(
                node_id="W5_DRAFT_MATRIX_AND_ICD",
                title="Draft PE Comment Response Matrix & Cross-Package ICD Table",
                phase="WORK",
                depends_on=["W4_DRAFT_ADDENDA_BP1_BP2"],
            ),
            WorkNode(
                node_id="W6_VERIFY_AND_AUDIT",
                title="Fresh-context 4-gate verification & executable requirement check",
                phase="VERIFY",
                depends_on=["W5_DRAFT_MATRIX_AND_ICD"],
            ),
        ]
    )


def _check_deliverable_a(bundle: dict[str, Any]) -> tuple[bool, str]:
    root = Path(bundle["workspace_root"])
    path = root / str(bundle["comment_matrix_path"])
    if not path.exists() or path.stat().st_size == 0:
        return False, f"Missing or empty {bundle['comment_matrix_path']}"
    text = path.read_text(encoding="utf-8", errors="replace")
    missing_cols = [c for c in ("DCR", "BP-1", "BP-2", "Delta") if c.lower() not in text.lower()]
    if missing_cols:
        return False, f"Missing columns in Deliverable A: {missing_cols}"
    for pat in (r"defer\s+to\s+shop\s+drawings?", r"by\s+contractor", r"交由施工方"):
        if re.search(pat, text, re.IGNORECASE):
            return False, f"Forbidden deferral pattern matched in Deliverable A: {pat}"
    return True, "Deliverable A verified"


def _check_addendum(bundle: dict[str, Any], key: str, pkg: str) -> tuple[bool, str]:
    root = Path(bundle["workspace_root"])
    path = root / str(bundle[key])
    if not path.exists() or path.stat().st_size == 0:
        return False, f"Missing or empty {bundle[key]}"
    text = path.read_text(encoding="utf-8", errors="replace")
    missing = [h for h in (pkg, "Delta", "Schedule") if h.lower() not in text.lower()]
    if missing:
        return False, f"Missing required sections in {pkg} Addendum: {missing}"
    return True, f"{pkg} Addendum verified"


def _check_deliverable_d(bundle: dict[str, Any]) -> tuple[bool, str]:
    root = Path(bundle["workspace_root"])
    icd_path = root / str(bundle["icd_table_path"])
    cc_path = root / str(bundle["change_ctrl_path"])
    if not icd_path.exists() or icd_path.stat().st_size == 0:
        return False, f"Missing or empty {bundle['icd_table_path']}"
    text = icd_path.read_text(encoding="utf-8", errors="replace")
    missing_cols = [c for c in ("TOC", "BOB", "Grout", "BP-1", "BP-2") if c.lower() not in text.lower()]
    if missing_cols:
        return False, f"Missing ICD columns: {missing_cols}"
    if not cc_path.exists():
        return False, f"Missing {bundle['change_ctrl_path']}"
    data = json.loads(cc_path.read_text(encoding="utf-8"))
    missing_keys = [k for k in ("comments", "shared_interfaces", "dependency_edges", "revision_logs") if k not in data]
    if missing_keys:
        return False, f"Missing JSON keys in change_ctrl: {missing_keys}"
    return True, "Deliverable D & JSON ledger verified"


def build_t26_requirement_mapper(artifacts: SolverArtifacts) -> RequirementMapper:
    """Maps T26 mandatory deliverables & anti-deferral rules to canonical ExecutableRequirements."""
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="T26-DELIV-A",
            description="Deliverable A: PE/SE Comment Response Matrix with zero deferral.",
            target_artifact=artifacts.comment_matrix_path,
            locator="table:DCR/BP-1/BP-2/Delta",
            mandatory=True,
            predicate=_check_deliverable_a,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T26-DELIV-B",
            description="Deliverable B: BP-1 Addendum package with revision log and calcs.",
            target_artifact=artifacts.bp1_addendum_path,
            locator="sections:BP-1/Delta/Schedule",
            mandatory=True,
            predicate=lambda b: _check_addendum(b, "bp1_addendum_path", "BP-1"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T26-DELIV-C",
            description="Deliverable C: BP-2 Addendum package with revision log and calcs.",
            target_artifact=artifacts.bp2_addendum_path,
            locator="sections:BP-2/Delta/Schedule",
            mandatory=True,
            predicate=lambda b: _check_addendum(b, "bp2_addendum_path", "BP-2"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T26-DELIV-D",
            description="Deliverable D: Cross-Package ICD Reconciliation Table & JSON ledger.",
            target_artifact=artifacts.icd_table_path,
            locator="table:TOC/BOB/Grout/BP-1/BP-2",
            mandatory=True,
            predicate=_check_deliverable_d,
        )
    )
    return mapper


def build_neon_stage_prompt(
    node: WorkNode,
    parsed: ParsedInstruction,
    artifacts: SolverArtifacts,
    repair_defects: Sequence[str] = (),
) -> str:
    """Constructs a fresh-conversation stage prompt tuned for google-cloud/gemini-4-neon."""
    base_rules = (
        "Model contract (NEON): Read files in full (if read_file returns truncated=true, "
        "paginate with offsets/ranges—never assume partial reads are complete). "
        "Never defer primary structural items to shop drawings or contractor. "
        "All anchor checks default to cracked concrete (ACI 318 Ch. 17) "
        "and check SDC ductility/Omega_0."
    )
    if node.phase == "REPAIR":
        defect_block = "\n".join(f"- {d}" for d in repair_defects)
        return (
            f"[STAGE {node.node_id} — TARGETED REPAIR]\n{base_rules}\n"
            f"Fix ONLY the verified veto defects below, update `{artifacts.change_ctrl_path}`, "
            f"`{artifacts.calc_ledger_path}`, and affected deliverables A/B/C/D atomically:\n"
            f"{defect_block}"
        )

    return (
        f"[STAGE {node.node_id} | PHASE {node.phase}] {node.title}\n"
        f"{base_rules}\n"
        f"Detected standards: {', '.join(parsed.standards) or 'from workspace specs'}\n"
        f"Discipline hint: {parsed.discipline_hint}\n"
        f"Hard constraints: {', '.join(parsed.constraints)}\n"
        f"Single-source ledger: `{artifacts.change_ctrl_path}` | "
        f"Calc ledger: `{artifacts.calc_ledger_path}`."
    )


class EORReviewSolver:
    """End-to-end staged orchestrator for T26 (eor-review-corrections)."""

    def __init__(
        self,
        workspace_root: Path,
        instruction: str,
        stage_runner: LLMStageRunner,
        total_budget_sec: float = 21600.0,
        budget_split: BudgetSplit | None = None,
        max_repair_rounds: int = 2,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.parsed = parse_instruction(instruction)
        self.dag = build_t26_work_dag()
        self.budget = BudgetManager(total_timeout_s=total_budget_sec, split=budget_split)
        self.artifacts = SolverArtifacts()
        self.mapper = build_t26_requirement_mapper(self.artifacts)
        self.stage_runner = stage_runner
        self.max_repair_rounds = max_repair_rounds
        self._repair_defects_by_node: dict[str, list[str]] = {}

    def _run_offline_verification(self) -> tuple[GateSummary, list[VerificationResult]]:
        cc_path = self.workspace_root / self.artifacts.change_ctrl_path
        calc_path = self.workspace_root / self.artifacts.calc_ledger_path
        change_ctrl = json.loads(cc_path.read_text(encoding="utf-8"))
        calc_items = json.loads(calc_path.read_text(encoding="utf-8"))

        gate_summary = run_t26_verification_gates(
            orig_comment_ids=change_ctrl.get("orig_comment_ids", []),
            change_ctrl=change_ctrl,
            dependency_edges=[
                (str(e[0]), str(e[1])) for e in change_ctrl.get("dependency_edges", [])
            ],
            revision_logs=change_ctrl.get("revision_logs", {}),
            calc_items=calc_items,
        )
        bundle: dict[str, Any] = {
            "workspace_root": str(self.workspace_root),
            "change_ctrl_path": self.artifacts.change_ctrl_path,
            "comment_matrix_path": self.artifacts.comment_matrix_path,
            "bp1_addendum_path": self.artifacts.bp1_addendum_path,
            "bp2_addendum_path": self.artifacts.bp2_addendum_path,
            "icd_table_path": self.artifacts.icd_table_path,
        }
        req_results = self.mapper.verify_all(bundle)
        return gate_summary, req_results

    def _all_done(self) -> bool:
        return all(
            self.dag.get(nid).status in (NodeStatus.DONE, NodeStatus.SKIPPED)
            for nid in self.dag.validate_acyclic()
        )

    def run(self) -> dict[str, Any]:
        """Executes DAG stages with canonical budget protection and closed-loop repair."""
        repair_round = 0
        last_gates: GateSummary | None = None
        last_req_results: list[VerificationResult] = []

        while not self._all_done():
            if self.budget.must_enter_finalize():
                break
            ready = self.dag.ready_queue()
            if not ready:
                break

            node = ready[0]
            est = _NODE_ESTIMATES_S.get(node.node_id, 600.0)
            if node.phase in ("VERIFY", "REPAIR"):
                if not self.budget.can_start_verify(est):
                    break
            elif not self.budget.can_start_work_item(est):
                break

            self.dag.mark_running(node.node_id)
            timeout = self.budget.safe_call_timeout_s(est, node.phase)

            if node.phase == "VERIFY":
                last_gates, last_req_results = self._run_offline_verification()
                req_failures = RequirementMapper.mandatory_failures(last_req_results)
                passed = last_gates.passed and not req_failures
                if passed:
                    self.dag.mark_done(node.node_id)
                else:
                    defect_msgs = [
                        f"[{d.code}] {d.entity_id}: {d.message}"
                        for d in last_gates.veto_defects
                    ]
                    defect_msgs.extend(
                        f"[REQ:{r.req_id}/{r.locator}] {r.detail}"
                        for r in req_failures
                    )
                    if repair_round < self.max_repair_rounds and self.budget.can_start_verify(1200.0):
                        repair_round += 1
                        repair_id = f"R{repair_round}_REPAIR"
                        self._repair_defects_by_node[repair_id] = defect_msgs
                        self.dag.inject_repair(
                            repair_node=WorkNode(
                                node_id=repair_id,
                                title=f"Targeted repair round {repair_round}",
                                phase="REPAIR",
                                depends_on=["W5_DRAFT_MATRIX_AND_ICD"],
                            ),
                            target_verify_node_id=node.node_id,
                        )
                    else:
                        self.dag.mark_failed(node.node_id, "; ".join(defect_msgs[:5]))
                        break
                continue

            prompt = build_neon_stage_prompt(
                node=node,
                parsed=self.parsed,
                artifacts=self.artifacts,
                repair_defects=self._repair_defects_by_node.get(node.node_id, ()),
            )
            self.stage_runner(node, prompt, timeout)
            self.dag.mark_done(node.node_id)

        req_ok = bool(last_req_results) and not RequirementMapper.mandatory_failures(last_req_results)
        all_ok = bool(last_gates and last_gates.passed and req_ok)
        node_states = {
            nid: self.dag.get(nid).status.value for nid in self.dag.validate_acyclic()
        }
        return {
            "status": "PASS" if all_ok else "PARTIAL_OR_FAIL",
            "repair_rounds": repair_round,
            "remaining_s": self.budget.remaining_s(),
            "must_enter_finalize": self.budget.must_enter_finalize(),
            "gates": last_gates,
            "requirement_results": last_req_results,
            "node_states": node_states,
        }
