"""Tests for PLE Rev 4.0 P2 D1: FSM + 7-part brain agent-loop wiring.

Covers >= 20 tests across:
  - ple/fsm.py (transition table, illegal transitions, MAX_FIX_ROUNDS=2, session.log, cancel/fail)
  - ple/planner/requirements.py (parser->mapper assembly, block_plan_if, unresolved_questions, rates)
  - ple/quality/verifier.py (fresh-context 4-way audit, PASS/FAIL/NOT_VERIFIABLE, anti-self-report)
  - ple/solve_wiring.py (§8.3 priority formula, BudgetManager 300s FINALIZE cap, WorkDAG, full loop)
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ple.fsm import (
    MAX_FIX_ROUNDS,
    TERMINAL_STATES,
    TRANSITION_TABLE,
    AgentFSM,
    InvalidStateTransitionError,
    RepairLimitExceededError,
    RunState,
    drive_fsm,
)
from ple.planner.requirements import (
    RequirementItem,
    block_plan_if,
    compile_requirements_and_coverage,
    compute_mis_split_rate,
    detect_unresolved_questions,
)
from ple.quality.verifier import (
    IndependentVerifier,
    VerificationStatus,
)
from ple.solve_wiring import (
    FINALIZE_CAP_SECONDS,
    SolveContext,
    StageHooks,
    WorkItemPriorityInputs,
    build_capped_budget_manager,
    compute_work_item_priority,
    prioritize_ready_queue,
    solve_with_fsm,
)

# ---------------------------------------------------------------------------
# Lightweight test doubles (no model, no container, no network)
# ---------------------------------------------------------------------------

@dataclass
class _FakeParsed:
    verbs: list[str] = field(default_factory=list)
    objects: list[str] = field(default_factory=list)
    standards: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    discipline_hint: str = "mep"


class _FakeMapper:
    def __init__(self, verify_results: list[dict[str, Any]] | None = None) -> None:
        self.registered: list[dict[str, Any]] = []
        self._verify_results = verify_results or []

    def add_requirement(
        self,
        *,
        req_id: str,
        description: str,
        mandatory: bool,
        target_path: str = "",
    ) -> None:
        self.registered.append(
            {
                "req_id": req_id,
                "description": description,
                "mandatory": mandatory,
                "target_path": target_path,
            }
        )

    def verify_all(self, workspace_root: Path) -> list[dict[str, Any]]:
        return list(self._verify_results)


class _FakeCritic:
    def __init__(self, findings: list[dict[str, Any]] | None = None) -> None:
        self._findings = findings or []
        self.called_with: list[Path] = []

    def evaluate(self, path: Path) -> list[dict[str, Any]]:
        self.called_with.append(Path(path))
        return list(self._findings)


class _FakeDAG:
    def __init__(self, ready_ids: list[str]) -> None:
        self._ready = list(ready_ids)

    def ready_queue(self) -> list[str]:
        return list(self._ready)


# ---------------------------------------------------------------------------
# 1. FSM tests (8 tests)
# ---------------------------------------------------------------------------

def test_fsm_happy_path_transitions(tmp_path: Path) -> None:
    log_path = tmp_path / "session.log"
    fsm = AgentFSM(session_log_path=log_path)
    for st in (
        RunState.DISCOVER,
        RunState.PLAN,
        RunState.EXECUTE,
        RunState.VERIFY,
        RunState.FINALIZE,
        RunState.DONE,
    ):
        fsm.transition(st)
    assert fsm.state is RunState.DONE
    assert fsm.is_terminal
    assert len(fsm.history) == 6
    lines = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 6
    assert lines[-1]["to"] == "DONE"


def test_fsm_rejects_disallowed_transition() -> None:
    fsm = AgentFSM()
    with pytest.raises(InvalidStateTransitionError):
        fsm.transition(RunState.EXECUTE)  # Cannot jump RECEIVED -> EXECUTE


def test_fsm_terminal_states_have_no_outgoing_transitions() -> None:
    for term in TERMINAL_STATES:
        assert TRANSITION_TABLE[term] == frozenset()
        fsm = AgentFSM(initial_state=term)
        with pytest.raises(InvalidStateTransitionError):
            fsm.transition(RunState.RECEIVED)


def test_fsm_repair_bounded_by_max_fix_rounds() -> None:
    assert MAX_FIX_ROUNDS == 2
    fsm = AgentFSM()
    fsm.transition(RunState.DISCOVER)
    fsm.transition(RunState.PLAN)
    fsm.transition(RunState.EXECUTE)
    fsm.transition(RunState.VERIFY)
    # Round 1
    fsm.transition(RunState.REPAIR)
    assert fsm.repair_rounds == 1
    fsm.transition(RunState.EXECUTE)
    fsm.transition(RunState.VERIFY)
    # Round 2
    fsm.transition(RunState.REPAIR)
    assert fsm.repair_rounds == 2
    assert not fsm.can_repair
    fsm.transition(RunState.EXECUTE)
    fsm.transition(RunState.VERIFY)
    # Round 3 must fail immediately
    with pytest.raises(RepairLimitExceededError):
        fsm.transition(RunState.REPAIR)


def test_drive_fsm_logs_entry_and_exit_for_every_stage(tmp_path: Path) -> None:
    log_path = tmp_path / "session.log"
    fsm = AgentFSM(session_log_path=log_path)

    async def _run() -> RunState:
        return await drive_fsm(
            fsm,
            {
                RunState.RECEIVED: lambda _: asyncio.sleep(0, result=RunState.DISCOVER),
                RunState.DISCOVER: lambda _: asyncio.sleep(0, result=RunState.PLAN),
                RunState.PLAN: lambda _: asyncio.sleep(0, result=RunState.EXECUTE),
                RunState.EXECUTE: lambda _: asyncio.sleep(0, result=RunState.VERIFY),
                RunState.VERIFY: lambda _: asyncio.sleep(0, result=RunState.FINALIZE),
                RunState.FINALIZE: lambda _: asyncio.sleep(0, result=RunState.DONE),
            },
        )

    final_state = asyncio.run(_run())
    assert final_state is RunState.DONE
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    enters = [e["state"] for e in events if e["event"] == "stage_enter"]
    exits = [e["state"] for e in events if e["event"] == "stage_exit"]
    assert enters == ["RECEIVED", "DISCOVER", "PLAN", "EXECUTE", "VERIFY", "FINALIZE"]
    assert exits == enters


def test_drive_fsm_handles_cancellation() -> None:
    fsm = AgentFSM()
    cancelled = False

    async def _discover(_: AgentFSM) -> RunState:
        nonlocal cancelled
        cancelled = True
        return RunState.PLAN

    final_state = asyncio.run(
        drive_fsm(
            fsm,
            {
                RunState.RECEIVED: lambda _: asyncio.sleep(0, result=RunState.DISCOVER),
                RunState.DISCOVER: _discover,
            },
            is_cancelled=lambda: cancelled,
        )
    )
    assert final_state is RunState.CANCELLED


def test_drive_fsm_unhandled_exception_moves_to_failed() -> None:
    fsm = AgentFSM()

    async def _boom(_: AgentFSM) -> RunState:
        raise ValueError("unexpected crash")

    final_state = asyncio.run(
        drive_fsm(
            fsm,
            {
                RunState.RECEIVED: lambda _: asyncio.sleep(0, result=RunState.DISCOVER),
                RunState.DISCOVER: _boom,
            },
        )
    )
    assert final_state is RunState.FAILED


def test_fsm_allowed_next_states_hides_repair_when_exhausted() -> None:
    fsm = AgentFSM(max_fix_rounds=0)
    fsm.transition(RunState.DISCOVER)
    fsm.transition(RunState.PLAN)
    fsm.transition(RunState.EXECUTE)
    fsm.transition(RunState.VERIFY)
    assert RunState.REPAIR not in fsm.allowed_next_states()


# ---------------------------------------------------------------------------
# 2. Requirements assembly tests (5 tests)
# ---------------------------------------------------------------------------

def test_block_plan_if_blocks_when_mandatory_missing() -> None:
    dec = block_plan_if(True, missing_mandatory_ids=["REQ-001", "REQ-002"])
    assert dec.blocked is True
    assert dec.missing_mandatory_requirement_count == 2
    assert "REQ-001" in dec.reason


def test_compile_requirements_blocks_unmapped_mandatory_plan() -> None:
    parsed = _FakeParsed(
        files=["solution.py"],
        standards=["ASHRAE 90.1-2022"],
        constraints=["Must have zero clashes in routing"],
    )
    empty_plan: dict[str, Any] = {"deliverables": [], "work_items": []}
    mapper = _FakeMapper()
    report = compile_requirements_and_coverage(
        "Produce solution.py per ASHRAE 90.1-2022 in mm. Must have zero clashes.",
        empty_plan,
        parser_fn=lambda _: parsed,
        mapper=mapper,
    )
    assert report.gate.blocked is True
    assert report.mandatory_omission_rate == 1.0
    assert len(mapper.registered) == 3


def test_compile_requirements_passes_when_all_mandatory_mapped() -> None:
    parsed = _FakeParsed(
        files=["solution.py"],
        constraints=["Must have zero clashes in routing"],
    )
    plan = {
        "deliverables": [
            {"path": "solution.py", "description": "MEP routing script", "verification": "zero clashes check"}
        ],
        "work_items": [
            {"id": "w1", "title": "Generate solution.py with zero clashes in routing"}
        ],
    }
    report = compile_requirements_and_coverage(
        "Produce solution.py in mm with zero clashes in routing.",
        plan,
        parser_fn=lambda _: parsed,
        mapper=_FakeMapper(),
    )
    assert report.gate.blocked is False
    assert report.mandatory_omission_rate == 0.0
    assert report.coverage_ratio == 1.0


def test_detect_unresolved_questions_for_missing_specs() -> None:
    parsed = _FakeParsed(verbs=["review"], objects=[], files=[], standards=["IEC 60909"])
    qs = detect_unresolved_questions("Please review compliance with IEC 60909.", parsed)
    codes = {q.code for q in qs}
    assert "MISSING_OUTPUT_PATH" in codes
    assert "MISSING_UNITS" in codes
    assert "MISSING_STANDARD_EDITION" in codes
    assert "MISSING_REVIEW_TARGET" in codes


def test_compute_mis_split_rate_detects_duplicates_and_fragments() -> None:
    reqs = [
        RequirementItem("REQ-001", "Valid requirement text", True, "constraint"),
        RequirementItem("REQ-002", "Valid requirement text", True, "constraint"),  # duplicate
        RequirementItem("REQ-003", "ok", False, "constraint"),  # too short
    ]
    assert compute_mis_split_rate(reqs) == pytest.approx(2 / 3, abs=1e-4)


# ---------------------------------------------------------------------------
# 3. Independent Verifier tests (5 tests)
# ---------------------------------------------------------------------------

def test_verifier_passes_with_concrete_evidence(tmp_path: Path) -> None:
    art = tmp_path / "solution.py"
    art.write_text("print('ok')\n", encoding="utf-8")
    mapper = _FakeMapper(
        verify_results=[
            {
                "req_id": "REQ-001",
                "description": "Valid python output",
                "mandatory": True,
                "passed": True,
                "file_path": "solution.py",
                "location": "line 1",
            }
        ]
    )
    critic = _FakeCritic(findings=[])
    verifier = IndependentVerifier(critic=critic)
    report = verifier.verify(
        workspace_root=tmp_path,
        requirement_mapper=mapper,
        artifact_paths=["solution.py"],
        replay_results=[
            {"calc_id": "C1", "passed": True, "file_path": "solution.py", "location": "replay:1"}
        ],
    )
    assert report.overall_passed is True
    assert report.fail_count == 0
    assert len(critic.called_with) == 1


def test_verifier_rejects_worker_self_report_without_evidence(tmp_path: Path) -> None:
    verifier = IndependentVerifier(critic=_FakeCritic())
    report = verifier.verify(
        workspace_root=tmp_path,
        artifact_paths=[],
        replay_results=[
            {"calc_id": "C_SELF", "passed": True, "source": "worker_claim", "detail": "I finished it"}
        ],
        worker_claims=[{"source": "model_self_eval", "worker_claimed_done": True}],
    )
    assert report.worker_self_claims_ignored == 1
    assert report.overall_passed is False
    assert report.items[0].status is VerificationStatus.NOT_VERIFIABLE


def test_verifier_fails_on_unified_critic_blocking_defect(tmp_path: Path) -> None:
    art = tmp_path / "solution.py"
    art.write_text("x = 1\n", encoding="utf-8")
    critic = _FakeCritic(
        findings=[
            {
                "rule_id": "CLASH_01",
                "severity": "error",
                "location": "line 1",
                "message": "Detected 12246 clashes",
            }
        ]
    )
    verifier = IndependentVerifier(critic=critic)
    report = verifier.verify(workspace_root=tmp_path, artifact_paths=["solution.py"])
    assert report.overall_passed is False
    assert len(report.mandatory_failures) == 1
    assert any("CLASH_01" in d for d in report.repair_directives)


def test_verifier_fails_on_missing_or_empty_artifact(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.csv"
    empty_file.write_text("", encoding="utf-8")
    verifier = IndependentVerifier(critic=_FakeCritic())
    report = verifier.verify(
        workspace_root=tmp_path,
        artifact_paths=["empty.csv", "missing.csv"],
    )
    assert report.overall_passed is False
    assert report.fail_count == 2


def test_verifier_flags_ledger_evidence_violations(tmp_path: Path) -> None:
    verifier = IndependentVerifier(
        critic=_FakeCritic(),
        ledger_validator=lambda _: ["E_SOURCE_NO_EVIDENCE: param load_kw"],
    )
    report = verifier.verify(workspace_root=tmp_path, ledger={"entries": []})
    assert report.overall_passed is False
    assert report.replay_summary["ledger_error_count"] == 1


# ---------------------------------------------------------------------------
# 4. Priority formula, BudgetManager cap & end-to-end wiring tests (6 tests)
# ---------------------------------------------------------------------------

def test_priority_formula_exact_calculation_and_time_floor() -> None:
    # (0.40*1.0 + 0.25*0.8 + 0.20*0.5 + 0.15*0.4) / max(0.10, 0.25) = 0.76 / 0.25 = 3.04
    val = compute_work_item_priority(
        WorkItemPriorityInputs(
            item_id="w1", criticality=1.0, unlock=0.8, risk=0.5, progress=0.4, est_time_units=0.10
        )
    )
    assert val == pytest.approx(3.04, abs=1e-6)


def test_prioritize_ready_queue_orders_by_priority_descending() -> None:
    dag = _FakeDAG(["low", "high", "mid"])
    meta = {
        "low": WorkItemPriorityInputs("low", criticality=0.1, unlock=0.1, risk=0.1, progress=0.1, est_time_units=2.0),
        "high": WorkItemPriorityInputs("high", criticality=1.0, unlock=1.0, risk=0.9, progress=0.8, est_time_units=0.5),
        "mid": WorkItemPriorityInputs("mid", criticality=0.6, unlock=0.5, risk=0.5, progress=0.5, est_time_units=1.0),
    }
    ordered = prioritize_ready_queue(dag, meta)  # type: ignore[arg-type]
    assert ordered == ["high", "mid", "low"]


def test_budget_manager_caps_finalize_at_300_seconds() -> None:
    bm = build_capped_budget_manager(total_budget_seconds=7200.0)
    # 0.08 * 7200 = 576s -> must be capped at 300s
    finalize_alloc = bm.total_timeout_s * bm.split.finalize
    assert finalize_alloc <= FINALIZE_CAP_SECONDS + 1e-6


def test_solve_with_fsm_degrades_when_mandatory_unmapped(tmp_path: Path) -> None:
    # P4 fix (T24 pilot): unmapped mandatory requirements are recorded
    # as a limitation and execution proceeds (VERIFY/REPAIR), instead
    # of finalizing an empty task.
    bm = build_capped_budget_manager(600.0)
    ctx = SolveContext(
        instruction="Must generate solution.py in mm.",
        workspace_root=tmp_path,
        budget=bm,
        session_log_path=tmp_path / "session.log",
    )

    async def _discover(_: SolveContext) -> dict[str, Any]:
        return {"files": []}

    async def _plan(_: SolveContext, __: Any) -> dict[str, Any]:
        return {"deliverables": [], "work_items": []}  # Missing solution.py

    executed: list[str] = []

    async def _exec(_: SolveContext, item_id: str) -> dict[str, Any]:
        executed.append(item_id)
        return {"ok": True, "artifacts": []}

    async def _finalize(c: SolveContext) -> dict[str, Any]:
        return {"blocked": bool(c.blocked_plan_reason)}

    state, out = asyncio.run(
        solve_with_fsm(
            ctx,
            StageHooks(
                discover=_discover,
                generate_plan=_plan,
                execute_item=_exec,
                finalize=_finalize,
                verifier=IndependentVerifier(critic=_FakeCritic()),
                parser_fn=lambda _: _FakeParsed(files=["solution.py"]),
            ),
        )
    )
    assert state is RunState.DONE
    assert out.blocked_plan_reason != ""
    assert out.final_output["blocked"] is True
    assert executed  # repair round ran; task was not finalized empty


def test_solve_with_fsm_repair_loop_succeeds_on_second_pass(tmp_path: Path) -> None:
    bm = build_capped_budget_manager(600.0)
    ctx = SolveContext(
        instruction="Must generate solution.py in mm.",
        workspace_root=tmp_path,
        budget=bm,
        session_log_path=tmp_path / "session.log",
    )
    calls: list[str] = []

    async def _discover(_: SolveContext) -> dict[str, Any]:
        return {"ok": True}

    async def _plan(_: SolveContext, __: Any) -> dict[str, Any]:
        return {
            "deliverables": [{"path": "solution.py", "description": "routing output", "verification": "non-empty"}],
            "work_items": [{"id": "w1", "title": "generate solution.py", "depends_on": []}],
        }

    async def _exec(c: SolveContext, item_id: str) -> dict[str, Any]:
        calls.append(item_id)
        if item_id == "w1":
            # First pass writes empty file -> VERIFY fails -> triggers REPAIR
            (c.workspace_root / "solution.py").write_text("", encoding="utf-8")
        else:
            # Repair pass writes valid non-empty file -> VERIFY passes
            (c.workspace_root / "solution.py").write_text("print('repaired')\n", encoding="utf-8")
        return {"ok": True, "artifacts": ["solution.py"]}

    async def _finalize(c: SolveContext) -> dict[str, Any]:
        return {"passed": bool(c.verification_report and c.verification_report.overall_passed)}

    state, out = asyncio.run(
        solve_with_fsm(
            ctx,
            StageHooks(
                discover=_discover,
                generate_plan=_plan,
                execute_item=_exec,
                finalize=_finalize,
                verifier=IndependentVerifier(critic=_FakeCritic()),
                parser_fn=lambda _: _FakeParsed(files=["solution.py"]),
            ),
        )
    )
    assert state is RunState.DONE
    assert calls == ["w1", "repair_round_1"]
    assert out.final_output["passed"] is True


def test_solve_with_fsm_stops_after_max_fix_rounds_without_infinite_loop(tmp_path: Path) -> None:
    bm = build_capped_budget_manager(600.0)
    ctx = SolveContext(
        instruction="Must generate solution.py in mm.",
        workspace_root=tmp_path,
        budget=bm,
    )
    calls: list[str] = []

    async def _discover(_: SolveContext) -> dict[str, Any]:
        return {}

    async def _plan(_: SolveContext, __: Any) -> dict[str, Any]:
        return {
            "deliverables": [{"path": "solution.py", "description": "output", "verification": "exists"}],
            "work_items": [{"id": "w1", "title": "generate solution.py", "depends_on": []}],
        }

    async def _exec(c: SolveContext, item_id: str) -> dict[str, Any]:
        calls.append(item_id)
        # Always leaves file empty so VERIFY keeps failing
        (c.workspace_root / "solution.py").write_text("", encoding="utf-8")
        return {"ok": True, "artifacts": ["solution.py"]}

    async def _finalize(c: SolveContext) -> dict[str, Any]:
        return {"passed": bool(c.verification_report and c.verification_report.overall_passed)}

    state, out = asyncio.run(
        solve_with_fsm(
            ctx,
            StageHooks(
                discover=_discover,
                generate_plan=_plan,
                execute_item=_exec,
                finalize=_finalize,
                verifier=IndependentVerifier(critic=_FakeCritic()),
                parser_fn=lambda _: _FakeParsed(files=["solution.py"]),
            ),
        )
    )
    assert state is RunState.DONE
    # 1 initial execution + 2 bounded repair rounds = 3 executions max
    assert calls == ["w1", "repair_round_1", "repair_round_2"]
    assert out.final_output["passed"] is False