"""P2-D4 dry-run simulations across two distinct engineering task types.

NOTE: These are purely in-process dry-run simulations (no real eval, no Docker
containers, no live LLM calls, no real MCP servers). Simulated metrics are NOT
benchmark scores.

Covers two task types end-to-end through the D4 new path:
  Session lifecycle -> Evidence grades (E1-E4/EX) -> Serve live-path guards -> Workspace backup
1. Task Type A (Electrical T03 load-flow): P-05 truncated read recovery,
   E1 source + E2 solver output admission, unbacked model guess blocked into
   unresolved_questions, planned backup + verified deliverable write.
2. Task Type B (Civil/MEP T14/T19 drawing/table edit): P-04 exec timeout
   bounded retry -> replan, corrupt write rolled back via _harness/backup/,
   P-06 cancel -> concise done within cancel window.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import serve
from ple.engineering import ledger as ledger_mod
from ple.protocol.session import (
    ExecReplanRequired,
    GuardedSessionWrapper,
    SessionCancelledError,
    TaskSessionContext,
)
from ple.workspace import LocalWorkspaceInspector, chunked_write_and_verify


class _SimWebSocket:
    """Fake WebSocket for the real guarded loop.

    ``recv`` returns the first task frame (real format: ``protocol`` int);
    ``__aiter__`` waits until the solve factory signals ``finished`` so
    the loop cannot end before the factory runs.
    """

    def __init__(self, frame: dict[str, Any], finished: asyncio.Event | None = None) -> None:
        self._payload = json.dumps(frame)
        self._finished = finished or asyncio.Event()
        self.sent: list[dict[str, Any]] = []
        self.closed: tuple[int | None, str | None] | None = None

    async def recv(self) -> str:
        return self._payload

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code, reason)

    async def __aiter__(self):  # noqa: ANN202 - async generator
        if False:
            yield
        try:
            await asyncio.wait_for(self._finished.wait(), timeout=10.0)
        except TimeoutError:
            pass


class _SimRawSession:
    def __init__(self, spec_text: str, exec_plan: list[dict[str, Any]]) -> None:
        self._spec = spec_text.encode("utf-8")
        self._exec_plan = list(exec_plan)
        self.done_payloads: list[dict[str, Any]] = []

    async def exec(self, command: str, timeout_sec: float | None = None) -> dict[str, Any]:
        return self._exec_plan.pop(0)

    async def read_file(
        self,
        path: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        if offset is None:
            return {"content": self._spec[:12].decode("utf-8"), "truncated": True, "eof": False}
        end = offset + (limit or 32)
        chunk = self._spec[offset:end]
        eof = end >= len(self._spec)
        return {"content": chunk.decode("utf-8"), "truncated": not eof, "eof": eof}

    async def send_done(self, payload: dict[str, Any]) -> None:
        self.done_payloads.append(payload)


def test_dry_run_task_a_electrical_load_flow_new_d4_path(tmp_path: Path) -> None:
    """Simulated Type A (Electrical T03): P-02 -> P-05 -> E1/E2 ledger -> backup -> done."""
    # Setup workspace original to be modified under plan.
    panel_csv = tmp_path / "inputs" / "panel_schedule.csv"
    panel_csv.parent.mkdir(parents=True)
    panel_csv.write_text("bus,voltage_v,load_kw\nB1,480,120\n", encoding="utf-8")

    spec_text = "BUS=B1;NOMINAL_V=480;MAX_VDROP_PCT=3.0;STANDARD=NEC_215.2"
    raw_session = _SimRawSession(
        spec_text=spec_text,
        exec_plan=[{"exit_code": 0, "stdout": "vdrop_pct=2.18", "timed_out": False}],
    )

    out: dict[str, Any] = {}
    finished = asyncio.Event()

    async def _sim_solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        # Real TaskContext carries session_id (not task_id); the factory
        # result is discarded by handle_ws_session, so results go to `out`.
        try:
            await _sim_solve_body(ctx)
        finally:
            finished.set()

    async def _sim_solve_body(ctx: Any) -> None:
        ctx2 = TaskSessionContext(task_id=ctx.session_id, timeout_s=300.0)
        sess = GuardedSessionWrapper(raw_session, ctx2, default_read_chunk_bytes=20)
        led = ledger_mod.empty_ledger()
        inspector = LocalWorkspaceInspector(tmp_path, planned_modifications=["inputs/panel_schedule.csv"])

        # 1. P-05 segmented read recovers full spec.
        full_spec = await sess.read_file_guarded("inputs/spec.txt")
        assert full_spec == spec_text
        led["evidence"].append(
            ledger_mod.new_evidence("EV-SPEC-1", "inputs/spec.txt", "line_1", quote=full_spec, grade="E1")
        )

        # 2. Deterministic solver exec -> E2 evidence + admitted parameter.
        exec_res = await sess.exec_guarded("python3 run_t03_loadflow.py", timeout_s=60.0)
        assert exec_res["exit_code"] == 0
        led["evidence"].append(
            ledger_mod.new_evidence("EV-T03-1", "solvers/t03.py", "stdout", quote=exec_res["stdout"], grade="E2")
        )
        ok_solver, _ = ledger_mod.record_solver_or_model_output(
            led, name="vdrop_pct", value=2.18, unit="%", evidence_ids=["EV-T03-1"], is_solver=True
        )
        assert ok_solver is True

        # 3. Unbacked model guess is blocked into unresolved_questions.
        ok_guess, _ = ledger_mod.record_solver_or_model_output(
            led, name="ambient_derating", value=0.88, unit="-", evidence_ids=[], is_solver=False
        )
        assert ok_guess is False

        # 4. Workspace backup before modifying planned original + verified write.
        backup_rec = inspector.prepare_modification("inputs/panel_schedule.csv", ledger=led)
        target = inspector.guard_write("inputs/panel_schedule.csv")
        write_info = chunked_write_and_verify(
            target,
            b"bus,voltage_v,load_kw,vdrop_pct\nB1,480,120,2.18\n",
            chunk_size=16,
        )
        assert write_info["verified"] is True

        ctx2.usage.add_llm_usage(prompt_tokens=800, completion_tokens=200)
        done = await sess.emit_done("T03 dry-run completed with verified backup and E1/E2 ledger.")
        out.update(
            {
                "done": done,
                "ledger_summary": ledger_mod.ledger_summary_dict(led),
                "backup_evidence_id": backup_rec.evidence_id,
            }
        )

    ws = _SimWebSocket(
        {
            "type": "task",
            "protocol": 1,
            "session_id": "SIM-T03",
            "instruction": "SIM-T03 load flow",
            "timeout_s": 300,
        },
        finished=finished,
    )
    handler = serve.make_guarded_ws_handler(_sim_solve)
    asyncio.run(handler(ws))

    assert out["done"]["status"] == "completed"
    assert out["ledger_summary"]["valid"] is True
    assert out["ledger_summary"]["evidence_by_grade"]["E1"] == 1
    assert out["ledger_summary"]["evidence_by_grade"]["E2"] == 2  # solver + backup
    assert out["ledger_summary"]["unresolved_question_count"] == 1


def test_dry_run_task_b_civil_mep_timeout_rollback_and_cancel(tmp_path: Path) -> None:
    """Simulated Type B (Civil/MEP): P-04 timeout->replan, backup rollback, P-06 cancel->done."""
    design_file = tmp_path / "inputs" / "routing_table.json"
    design_file.parent.mkdir(parents=True)
    orig_bytes = b'{"segments": 3, "status": "baseline"}'
    design_file.write_bytes(orig_bytes)

    raw_session = _SimRawSession(
        spec_text="SPEC",
        exec_plan=[
            {"exit_code": 124, "stdout": "", "timed_out": True},
            {"exit_code": 124, "stdout": "", "timed_out": True},
        ],
    )

    out: dict[str, Any] = {}
    finished = asyncio.Event()

    async def _sim_solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        try:
            await _sim_solve_body(ctx)
        finally:
            finished.set()

    async def _sim_solve_body(ctx: Any) -> None:
        ctx2 = TaskSessionContext(task_id=ctx.session_id, timeout_s=300.0, cancel_window_s=10.0)
        sess = GuardedSessionWrapper(raw_session, ctx2, max_exec_retries=1)
        led = ledger_mod.empty_ledger()
        inspector = LocalWorkspaceInspector(tmp_path, planned_modifications=["inputs/routing_table.json"])

        # 1. Backup original before attempting edit.
        inspector.prepare_modification("inputs/routing_table.json", ledger=led)
        target = inspector.guard_write("inputs/routing_table.json")

        # 2. Simulate P-04 exec timeout -> bounded retry -> replan triggered.
        replan_triggered = False
        try:
            await sess.exec_guarded("python3 run_mep_router.py", timeout_s=15.0)
        except ExecReplanRequired:
            replan_triggered = True
        assert replan_triggered is True

        # 3. Simulate corrupt write followed by rollback restore.
        target.write_bytes(b"CORRUPT_PARTIAL_OUTPUT")
        restored = inspector.backups.restore("inputs/routing_table.json")
        assert target.read_bytes() == orig_bytes

        # 4. Simulate P-06 cancel -> block further exec -> emit concise done.
        ctx2.request_cancel("host_cancel_signal")
        with pytest.raises(SessionCancelledError):
            await sess.exec_guarded("echo should_be_blocked")
        done = await sess.emit_done("Cancelled after replan; original routing_table.json restored.")
        out.update(
            {
                "done": done,
                "restored_sha256": restored.sha256,
                "ledger_valid": ledger_mod.validate_ledger(led) == [],
            }
        )

    ws = _SimWebSocket(
        {
            "type": "task",
            "protocol": 1,
            "session_id": "SIM-T19",
            "instruction": "SIM-T19 routing",
            "timeout_s": 300,
        },
        finished=finished,
    )
    handler = serve.make_guarded_ws_handler(_sim_solve)
    asyncio.run(handler(ws))

    assert out["done"]["status"] == "cancelled"
    assert out["ledger_valid"] is True
    assert design_file.read_bytes() == orig_bytes
