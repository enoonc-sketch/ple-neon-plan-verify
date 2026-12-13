from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ple.disciplines.t05_ufgs_spec_linter import (
    T05VerificationReport,
    audit_submittal_register_consistency,
    run_section_gates,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.protocol.p01_p08_guards import InFlightRouter, encode_guarded_frame
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

ModelCallFn = Callable[[str, str, float], str]  # (system_prompt, user_prompt, timeout_sec) -> text
PredicateFn = Callable[[dict[str, Any]], tuple[bool, str]]


T05_NEON_SYSTEM_PROMPT = """\
You are a Lead Federal Facility Specifications Specialist and Senior PE / CCS
preparing USACE / DoD Division 26 Electrical Specifications (UFGS / SpecsIntact).
MANDATORY RULES:
1. Structure strictly as PART 1 GENERAL, PART 2 PRODUCTS, PART 3 EXECUTION,
   ending with '-- End of Section --'. Keep 1.1 / 1.1.1 / a. numbering continuous.
2. Zero template artifacts: no [...], no *** NOTE ***, no NOTE:, no TBD, no XXXX.
3. 1.1 REFERENCES must be in exact 1:1 bijection with standards cited in body.
   List publication years in 1.1 only; cite standard ID without year in body.
4. 1.3 SUBMITTALS (SD-01..SD-11) must be in exact 1:1 bijection with body
   submittal requirements. Mark safety, core switchgear/panelboards/transformers,
   short-circuit/coordination/arc-flash studies, and acceptance tests with '; G'.
5. UFC 3-501-01/3-520-01/3-530-01/3-575-01 supersede NEC where stricter:
   copper busbars, min #12 AWG Cu branch circuits, fully rated breakers (no
   series rating), independent 3rd-party NETA ATS testing with numeric pass/fail
   criteria, explicit conduit application matrix, phase color coding, phenolic nameplates.
6. Use imperative mood or 'shall'. Never use 'should', 'may', 'etc.',
   'as approved', 'by others', or 'contractor's option'.
7. Include every drawing applicable_item in PART 2 and omit all excluded_items.
"""


@dataclass
class T05CoverageSummary:
    results: list[VerificationResult] = field(default_factory=list)
    veto_ids: set[str] = field(default_factory=set)

    @property
    def all_mandatory_passed(self) -> bool:
        return len(RequirementMapper.mandatory_failures(self.results)) == 0

    @property
    def veto_passed(self) -> bool:
        return all(r.passed for r in self.results if r.req_id in self.veto_ids)

    def failed_outcomes(self) -> list[VerificationResult]:
        return [r for r in self.results if not r.passed]


@dataclass
class T05RunResult:
    status: str  # "ok" | "partial_cancelled" | "failed_gates"
    spec_matrix: dict[str, Any]
    sections: dict[str, str] = field(default_factory=dict)
    submittal_register: list[dict[str, str]] = field(default_factory=list)
    tailoring_report: str = ""
    section_reports: dict[str, T05VerificationReport] = field(default_factory=dict)
    coverage_report: T05CoverageSummary | None = None
    dag_trace: list[str] = field(default_factory=list)
    cancel_done_frame: str | None = None


class Division26Solver:
    """Staged NEON solver for PLE T05 (division-26-specifications) using T17 canonical modules."""

    def __init__(
        self,
        model_call: ModelCallFn,
        total_timeout_s: float = 21600.0,  # 6 h T05 ceiling
        max_repair_rounds: int = 2,
        cancel_grace_sec: float = 25.0,
        router: InFlightRouter | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model_call = model_call
        self.max_repair_rounds = max_repair_rounds
        self.cancel_grace_sec = cancel_grace_sec
        self.router = router
        self._clock = clock
        self._cancel_detected_ts: float | None = None
        self.budget = BudgetManager(
            total_timeout_s=total_timeout_s,
            split=BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08),
            clock=clock,
        )

    def build_dag(self, section_ids: list[str]) -> WorkDAG:
        dag = WorkDAG()
        dag.add_node(
            WorkNode("discover_inputs", "Parse BOD, drawings, and UFGS templates", "PLAN")
        )
        dag.add_node(
            WorkNode(
                "build_spec_matrix",
                "Construct spec_matrix_t05.json",
                "PLAN",
                depends_on=["discover_inputs"],
            )
        )
        draft_ids: list[str] = []
        for sec_id in section_ids:
            nid = f"draft_{sec_id.replace(' ', '_')}"
            draft_ids.append(nid)
            dag.add_node(
                WorkNode(
                    nid,
                    f"Draft UFGS Section {sec_id} in fresh NEON context",
                    "WORK",
                    depends_on=["build_spec_matrix"],
                )
            )
        dag.add_node(
            WorkNode(
                "build_submittal_register",
                "Compile Deliverable B Submittal Register",
                "WORK",
                depends_on=draft_ids,
            )
        )
        dag.add_node(
            WorkNode(
                "build_tailoring_report",
                "Compile Deliverable C Tailoring & Consistency Matrix",
                "WORK",
                depends_on=draft_ids,
            )
        )
        dag.add_node(
            WorkNode(
                "verify_all_gates",
                "Run deterministic UFGS linter & 4-way closure audit",
                "VERIFY",
                depends_on=["build_submittal_register", "build_tailoring_report"],
            )
        )
        dag.add_node(
            WorkNode(
                "finalize_deliverables",
                "Emit final artifacts and honest summary",
                "FINALIZE",
                depends_on=["verify_all_gates"],
            )
        )
        dag.validate_acyclic()
        return dag

    def build_requirement_mapper(
        self, spec_matrix: dict[str, Any]
    ) -> tuple[RequirementMapper, set[str]]:
        mapper = RequirementMapper()
        veto_ids: set[str] = set()
        for sec in spec_matrix.get("sections", []):
            sid = str(sec["section_id"])
            req_id = f"REQ_SEC_{sid.replace(' ', '_')}"
            veto_ids.add(req_id)
            mapper.register(
                ExecutableRequirement(
                    req_id=req_id,
                    description=f"Section {sid} ({sec['title']}) satisfies all UFGS & UFC veto gates",
                    target_artifact=f"Section {sid}",
                    locator=f"section:{sid}",
                    mandatory=True,
                    predicate=self._make_section_check(sid),
                )
            )

        veto_ids.add("REQ_SUBMITTAL_REGISTER")
        mapper.register(
            ExecutableRequirement(
                req_id="REQ_SUBMITTAL_REGISTER",
                description="Deliverable B Submittal Register matches Deliverable A 1.3 SUBMITTALS 1:1",
                target_artifact="Submittal Register",
                locator="register:1.3",
                mandatory=True,
                predicate=self._check_register_bundle,
            )
        )

        mapper.register(
            ExecutableRequirement(
                req_id="REQ_TAILORING_MATRIX",
                description="Deliverable C Tailoring & Consistency Report present and non-empty",
                target_artifact="Tailoring & Consistency Report",
                locator="matrix:tailoring",
                mandatory=True,
                predicate=self._check_tailoring_bundle,
            )
        )
        return mapper, veto_ids

    @classmethod
    def _make_section_check(cls, section_id: str) -> PredicateFn:
        def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
            return cls._check_section_bundle(bundle, section_id)

        return _check

    @staticmethod
    def _check_section_bundle(bundle: dict[str, Any], section_id: str) -> tuple[bool, str]:
        reports: dict[str, T05VerificationReport] = bundle.get("section_reports", {})
        rep = reports.get(section_id)
        if rep is None:
            return False, f"Section {section_id} not generated."
        if rep.veto_passed and rep.all_passed:
            return True, f"Section {section_id}: all {len(rep.gates)} gates PASS."
        return False, "; ".join(rep.repair_directives()[:5])

    @staticmethod
    def _check_register_bundle(bundle: dict[str, Any]) -> tuple[bool, str]:
        gate = audit_submittal_register_consistency(
            bundle.get("sections", {}),
            bundle.get("submittal_register", []),
        )
        if gate.passed:
            return True, "Deliverable A <-> Deliverable B Submittal Register 1:1 synced."
        return False, "; ".join(gate.issues[:5])

    @staticmethod
    def _check_tailoring_bundle(bundle: dict[str, Any]) -> tuple[bool, str]:
        report = str(bundle.get("tailoring_report", "")).strip()
        if len(report) >= 100:
            return True, f"Tailoring report generated ({len(report)} chars)."
        return False, "Tailoring report missing or too short."

    def _is_cancelled(self) -> bool:
        if self.router is not None and self.router.cancelled:
            if self._cancel_detected_ts is None:
                self._cancel_detected_ts = self._clock()
            self.budget.mark_cancelled()
            return True
        return False

    def _build_cancel_done_frame(self, summary: str) -> str:
        elapsed = (
            self._clock() - self._cancel_detected_ts
            if self._cancel_detected_ts is not None
            else 0.0
        )
        if elapsed > self.cancel_grace_sec:
            raise RuntimeError(
                f"Cancel wrap-up exceeded grace window ({elapsed:.2f}s > {self.cancel_grace_sec:.2f}s)"
            )
        raw = encode_guarded_frame(
            {
                "type": "done",
                "status": "cancelled",
                "reason": "cancelled_by_evaluator",
                "summary": summary[:1000],
            }
        )
        return raw.decode("utf-8")

    @staticmethod
    def _insert_repair_reverify(
        dag: WorkDAG,
        failed_verify_id: str,
        repair_id: str,
        reverify_id: str,
    ) -> None:
        dag.add_node(
            WorkNode(
                repair_id,
                f"Targeted repair ({repair_id})",
                "REPAIR",
                depends_on=[failed_verify_id],
            )
        )
        dag.add_node(
            WorkNode(
                reverify_id,
                f"Re-verify after {repair_id}",
                "VERIFY",
                depends_on=[repair_id],
            )
        )
        fin = dag.get("finalize_deliverables")
        fin.depends_on = [reverify_id if d == failed_verify_id else d for d in fin.depends_on]
        if fin.status == NodeStatus.BLOCKED:
            fin.status = NodeStatus.PENDING
            fin.error = None
        dag.validate_acyclic()

    def solve(
        self,
        instruction: str,
        workspace_files: dict[str, str],
    ) -> T05RunResult:
        parsed: ParsedInstruction = parse_instruction(instruction)

        matrix_prompt = (
            "Extract the standardized spec_matrix_t05.json from the workspace BOD, "
            "electrical drawings/schedules, and UFGS templates. Output valid JSON only.\n"
            f"Parsed standards: {parsed.standards}\n"
            f"Workspace files: {list(workspace_files.keys())}\n"
            f"Contents:\n{json.dumps(workspace_files, ensure_ascii=False)[:24000]}"
        )
        raw_matrix = self.model_call(
            T05_NEON_SYSTEM_PROMPT,
            matrix_prompt,
            self.budget.safe_call_timeout_s(600.0, "PLAN"),
        )
        spec_matrix: dict[str, Any] = json.loads(raw_matrix)
        section_specs: dict[str, dict[str, Any]] = {
            str(s["section_id"]): s for s in spec_matrix.get("sections", [])
        }
        draft_to_section = {
            f"draft_{sid.replace(' ', '_')}": sid for sid in section_specs
        }
        dag = self.build_dag(list(section_specs.keys()))
        mapper, veto_ids = self.build_requirement_mapper(spec_matrix)

        dag.mark_done("discover_inputs")
        dag.mark_done("build_spec_matrix")

        result = T05RunResult(status="ok", spec_matrix=spec_matrix)
        result.dag_trace.extend(["discover_inputs:DONE", "build_spec_matrix:DONE"])
        repair_round = 0

        while True:
            cancelled = self._is_cancelled()
            if cancelled or self.budget.must_enter_finalize():
                result.status = "partial_cancelled" if cancelled else "failed_gates"
                if cancelled:
                    result.cancel_done_frame = self._build_cancel_done_frame(
                        f"T05 stopped cleanly on cancel after {len(result.sections)} drafted sections."
                    )
                break

            ready = dag.ready_queue()
            if not ready:
                break

            node = ready[0]
            dag.mark_running(node.node_id)

            if node.phase == "WORK" and node.node_id in draft_to_section:
                sec_id = draft_to_section[node.node_id]
                sec_spec = section_specs[sec_id]
                prompt = (
                    f"Draft complete UFGS Section {sec_id} ({sec_spec['title']}).\n"
                    f"Project metadata: {json.dumps(spec_matrix['project'], ensure_ascii=False)}\n"
                    f"Section matrix: {json.dumps(sec_spec, ensure_ascii=False)}\n"
                    "Follow all 4-way closure rules and UFC military criteria strictly."
                )
                result.sections[sec_id] = self.model_call(
                    T05_NEON_SYSTEM_PROMPT,
                    prompt,
                    self.budget.safe_call_timeout_s(900.0, "WORK"),
                )
                dag.mark_done(node.node_id)
                result.dag_trace.append(f"{node.node_id}:DONE")

            elif node.node_id == "build_submittal_register":
                result.submittal_register = self._compile_register_from_matrix(spec_matrix)
                dag.mark_done(node.node_id)
                result.dag_trace.append("build_submittal_register:DONE")

            elif node.node_id == "build_tailoring_report":
                result.tailoring_report = self._compile_tailoring_report(spec_matrix)
                dag.mark_done(node.node_id)
                result.dag_trace.append("build_tailoring_report:DONE")

            elif node.phase == "VERIFY":
                result.section_reports = {
                    sid: run_section_gates(sid, text, section_specs[sid], spec_matrix["project"])
                    for sid, text in result.sections.items()
                }
                v_results = mapper.verify_all(
                    {
                        "sections": result.sections,
                        "section_reports": result.section_reports,
                        "submittal_register": result.submittal_register,
                        "tailoring_report": result.tailoring_report,
                    }
                )
                coverage = T05CoverageSummary(results=v_results, veto_ids=veto_ids)
                result.coverage_report = coverage
                if coverage.all_mandatory_passed:
                    dag.mark_done(node.node_id)
                    result.dag_trace.append(f"{node.node_id}:PASS")
                elif (
                    repair_round < self.max_repair_rounds
                    and self.budget.can_start_verify(estimated_s=120.0)
                ):
                    repair_round += 1
                    dag.mark_done(node.node_id)
                    result.dag_trace.append(f"{node.node_id}:FAIL->REPAIR_{repair_round}")
                    self._insert_repair_reverify(
                        dag,
                        failed_verify_id=node.node_id,
                        repair_id=f"repair_round_{repair_round}",
                        reverify_id=f"reverify_round_{repair_round}",
                    )
                else:
                    dag.mark_failed(
                        node.node_id, "Verification gates failed and repair budget exhausted"
                    )
                    result.status = "failed_gates"
                    result.dag_trace.append(f"{node.node_id}:FAILED_FINAL")
                    break

            elif node.phase == "REPAIR":
                for sid, rep in result.section_reports.items():
                    if not rep.all_passed:
                        directives = "\n".join(rep.repair_directives())
                        repair_prompt = (
                            f"Fix ONLY the verified defects below in Section {sid}. "
                            "Do not introduce new template brackets, orphan references, "
                            "or unrequested systems.\n"
                            f"Defects:\n{directives}\n\nCurrent Section:\n{result.sections[sid]}"
                        )
                        result.sections[sid] = self.model_call(
                            T05_NEON_SYSTEM_PROMPT,
                            repair_prompt,
                            self.budget.safe_call_timeout_s(600.0, "VERIFY"),
                        )
                dag.mark_done(node.node_id)
                result.dag_trace.append(f"{node.node_id}:DONE")

            elif node.phase == "FINALIZE":
                dag.mark_done(node.node_id)
                result.dag_trace.append("finalize_deliverables:DONE")
                break

        return result

    @staticmethod
    def _compile_register_from_matrix(spec_matrix: dict[str, Any]) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for sec in spec_matrix.get("sections", []):
            for sub in sec.get("submittals", []):
                rows.append(
                    {
                        "section": str(sec["section_id"]),
                        "sd_code": str(sub["sd_code"]),
                        "item": str(sub["item"]),
                        "approval": str(sub.get("approval", "FIO")),
                        "para_ref": str(sub.get("para_ref", "")),
                        "timing": str(sub.get("timing", "Prior to installation")),
                    }
                )
        return rows

    @staticmethod
    def _compile_tailoring_report(spec_matrix: dict[str, Any]) -> str:
        lines = [
            f"# Tailoring & Drawing Consistency Matrix — {spec_matrix['project'].get('facility_name', 'N/A')}",
            "",
            "| Section | Applicable Drawing Items Retained | Excluded Non-Existent Items Pruned | Standards Count |",
            "|---|---|---|---|",
        ]
        for sec in spec_matrix.get("sections", []):
            app = ", ".join(sec.get("applicable_items", []))
            exc = ", ".join(sec.get("excluded_items", []))
            lines.append(
                f"| {sec['section_id']} {sec['title']} | {app} | {exc} | {len(sec.get('references_used', []))} |"
            )
        return "\n".join(lines)
