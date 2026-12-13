"""P2-D5 Item 1 live-path tests for GuardedSessionWrapper in ple/solve.py (D4 gap G-6).

Verifies end-to-end through ``ple.solve.solve(session)`` that:
- ``GuardedSessionWrapper`` wraps the session idempotently and reuses an
  attached ``TaskSessionContext`` (e.g. from serve.py).
- P-04: ``exec`` timeout (``exit_code=124`` / ``timed_out=True``) triggers
  bounded retries in ``GuardedSessionWrapper`` then ``ExecReplanRequired``
  -> bounded replan inside ``solve()`` / ``_run_staged()`` (never infinite).
- P-05: ``read_file`` truncation (dict ``truncated=True`` or 10 MB error)
  triggers segmented re-read / chunked ``dd | base64`` fallback and raises
  ``TruncatedReadError`` when stalled rather than returning partial data.
- P-06: cancel or wrap-up stops new requests immediately, transitions FSM
  to ``CANCELLED`` (when available), and emits a concise ``done`` payload
  within the cancel window.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from ple import solve as solve_mod
from ple.protocol.session import (
    GuardedSessionWrapper,
    TaskSessionContext,
    TruncatedReadError,
)


class _FakeRawSession:
    """Minimal async session double supporting bytes/dict/error behaviors."""

    def __init__(
        self,
        *,
        task_id: str = "t-d5-guard",
        instruction: str = "Compute structural load and produce report.md.",
        timeout_left: float | None = 600.0,
        mcp_servers: list[dict[str, Any]] | None = None,
        context: TaskSessionContext | None = None,
    ) -> None:
        self.task_id = task_id
        self.instruction = instruction
        self.workdir = "."  # P2-D5 verification fix F-1: real taskbridge.Session always
        # exposes workdir; ple/agent.py conversation() formats it into the
        # system prompt, so the double must provide it.
        self._timeout_left = timeout_left
        self.mcp_servers = list(mcp_servers or [])
        if context is not None:
            self.context = context
        self.final_message = ""
        self.logs: list[str] = []
        self.files: dict[str, bytes | str] = {}
        self.exec_calls: list[tuple[str, float | None]] = []
        self.done_payloads: list[dict[str, Any]] = []
        self.exec_handler: Any = None
        self.read_handler: Any = None

    def time_left(self) -> float | None:
        return self._timeout_left

    async def log(self, message: str) -> None:
        self.logs.append(message)

    async def exec(self, command: str, *, timeout_sec: float | None = None) -> dict[str, Any]:
        self.exec_calls.append((command, timeout_sec))
        if self.exec_handler is not None:
            # P2-D5 verification fix F-4: exec_handler is Any; dict(...) keeps the
            # declared dict[str, Any] return (mypy no-any-return).
            return dict(await self.exec_handler(command, timeout_sec))
        return {"exit_code": 0, "output": "", "timed_out": False}

    async def read_file(self, path: str, **kwargs: Any) -> Any:
        if self.read_handler is not None:
            return await self.read_handler(path, **kwargs)
        if path not in self.files:
            raise FileNotFoundError(path)
        data = self.files[path]
        return data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")

    async def write_file(self, path: str, content: str) -> dict[str, Any]:
        self.files[path] = content.encode("utf-8") if isinstance(content, str) else content
        return {"ok": True}

    async def send_done(self, payload: dict[str, Any]) -> None:
        self.done_payloads.append(dict(payload))


@dataclass
class _StubDeliverable:
    path: str = "report.md"
    format: str = "markdown"
    source_files: list[str] = field(default_factory=list)


@dataclass
class _StubPlan:
    task_id: str = "t-d5-guard"
    unit_system: str = "SI"
    governing_standard: str = ""
    discipline: str = ""
    deliverables: list[_StubDeliverable] = field(default_factory=lambda: [_StubDeliverable()])
    work_items: list[dict[str, Any]] = field(default_factory=list)
    verification_plan: list[dict[str, Any]] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    generation: dict[str, Any] | None = None


def _open_coverage_report() -> Any:
    class _Gate:
        blocked = False
        reason = ""
        missing_mandatory_requirement_count = 0

    class _Report:
        unresolved_questions: tuple[Any, ...] = ()
        gate = _Gate()
        mapper = None

    return _Report()


def _no_solver_decision() -> Any:
    class _Decision:
        route = "MODEL"
        solver = None
        reason = "no_match"
        score = 0.0

    return _Decision()


def _stub_registry() -> Any:
    class _Reg:
        def dispatch(self, item: Any, task_plan: Any = None) -> Any:
            return _no_solver_decision()

    return _Reg()


def test_wrap_live_session_idempotent_and_reuses_context() -> None:
    ctx = TaskSessionContext(task_id="reuse-1", timeout_s=300.0)
    raw = _FakeRawSession(task_id="reuse-1", context=ctx)

    wrapped = solve_mod._wrap_live_session(raw, 300.0)
    assert isinstance(wrapped, solve_mod._LiveGuardedSession)
    assert isinstance(wrapped.guard_wrapper, GuardedSessionWrapper)
    assert wrapped.context is ctx
    # Idempotent when called again.
    assert solve_mod._wrap_live_session(wrapped, 300.0) is wrapped

    # Direct GuardedSessionWrapper input is also preserved verbatim.
    direct = GuardedSessionWrapper(raw, ctx)
    wrapped_direct = solve_mod._wrap_live_session(direct, 300.0)
    assert wrapped_direct.guard_wrapper is direct
    assert wrapped_direct.context is ctx


def test_live_p04_single_worker_exec_timeout_triggers_bounded_replan() -> None:
    async def _run() -> None:
        raw = _FakeRawSession()

        async def _timeout_exec(cmd: str, _timeout: float | None) -> dict[str, Any]:
            return {"exit_code": 124, "timed_out": True, "output": "timed out"}

        raw.exec_handler = _timeout_exec

        worker_calls = 0
        replan_prompt_seen = False

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            nonlocal worker_calls, replan_prompt_seen
            role_hint = messages[0].get("content", "") if messages else ""
            if "PLAN" in role_hint or kwargs.get("final") is not True:
                # Planner or verifier turn
                if any("engineer's summary" in str(m.get("content", "")) for m in messages):
                    return "PASS"
                return "free text plan"
            worker_calls += 1
            if worker_calls == 1:
                # Triggers GuardedSessionWrapper.exec_guarded -> 1 initial + 1 retry -> ExecReplanRequired
                await session.exec("heavy_solver --all", timeout_sec=10.0)
                return "unreachable"
            replan_prompt_seen = any(
                "Do not repeat the same command; replan" in str(m.get("content", ""))
                for m in messages
            )
            return "Replanned worker completed with lighter command."

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(None, ["free text"])),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        assert worker_calls == 2
        assert replan_prompt_seen is True
        # GuardedSessionWrapper default max_exec_retries=1 => exactly 2 raw exec attempts
        assert len(raw.exec_calls) == 2
        assert "Replanned worker completed" in result
        assert any("guard P-04" in line for line in raw.logs)



    asyncio.run(_run())
def test_live_p04_single_worker_bounded_replan_exhausted_no_infinite_loop() -> None:
    async def _run() -> None:
        raw = _FakeRawSession()

        async def _always_timeout(cmd: str, _timeout: float | None) -> dict[str, Any]:
            return {"exit_code": 124, "timed_out": True, "output": ""}

        raw.exec_handler = _always_timeout

        worker_calls = 0

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            nonlocal worker_calls
            if kwargs.get("final") is not True:
                if any("engineer's summary" in str(m.get("content", "")) for m in messages):
                    return "PASS"
                return "free text plan"
            worker_calls += 1
            await session.exec(f"still_slow_{worker_calls}", timeout_sec=5.0)
            return "unreachable"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(None, ["free text"])),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        # Initial worker call + 1 bounded replan = 2 total worker calls (never infinite)
        assert worker_calls == 2
        assert len(raw.exec_calls) == 4
        assert "P-04 bounded replan exhausted" in result



    asyncio.run(_run())
def test_live_p04_staged_work_item_replan_exhausted_blocks_dependent_item() -> None:
    async def _run() -> None:
        raw = _FakeRawSession()

        async def _always_timeout(cmd: str, _timeout: float | None) -> dict[str, Any]:
            return {"exit_code": 124, "timed_out": True, "output": ""}

        raw.exec_handler = _always_timeout

        plan = _StubPlan(
            work_items=[
                {"id": "W1", "title": "Heavy step", "description": "Run calc", "depends_on": []},
                {"id": "W2", "title": "Downstream step", "description": "Use W1", "depends_on": ["W1"]},
            ]
        )

        executed_items: list[str] = []

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            text = "\n".join(str(m.get("content", "")) for m in messages)
            if kwargs.get("final") is not True:
                if "engineer's summary" in text:
                    return "PASS"
                return "{}"
            if "This stage: W1" in text:
                executed_items.append("W1")
                await session.exec("timeout_w1", timeout_sec=5.0)
            elif "This stage: W2" in text:
                executed_items.append("W2")
            return "done"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Rendered plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        # W1 ran initial + 1 bounded replan, then marked failed; W2 stayed blocked in WorkDAG
        assert executed_items == ["W1", "W1"]
        assert "guard P-04 W1" in result
        assert "W2" in result and "SKIPPED" in result



    asyncio.run(_run())
def test_live_p05_read_file_dict_truncation_reassembles_segments() -> None:
    async def _run() -> None:
        full_ledger = json.dumps({"task_id": "t-p05", "parameters": [{"name": "E", "value": 200}]})
        raw = _FakeRawSession()
        read_calls: list[dict[str, Any]] = []

        async def _dict_truncated_read(path: str, **kwargs: Any) -> dict[str, Any]:
            read_calls.append({"path": path, **kwargs})
            if "offset" not in kwargs:
                return {"content": full_ledger[:10], "truncated": True, "eof": False}
            offset = int(kwargs["offset"])
            limit = int(kwargs["limit"])
            chunk = full_ledger[offset : offset + limit]
            eof = offset + limit >= len(full_ledger)
            return {"content": chunk, "truncated": not eof, "eof": eof}

        raw.read_handler = _dict_truncated_read
        ctx = TaskSessionContext(task_id="t-p05", timeout_s=300.0)
        wrapper = GuardedSessionWrapper(raw, ctx, default_read_chunk_bytes=16)
        guarded = solve_mod._LiveGuardedSession(raw, wrapper)

        ledger, err = await solve_mod._read_ledger(guarded)
        assert err is None
        assert ledger is not None
        assert ledger["task_id"] == "t-p05"
        assert ledger["parameters"][0]["value"] == 200
        assert len(read_calls) >= 3



    asyncio.run(_run())
def test_live_p05_read_file_oversize_error_falls_back_to_exec_dd_base64() -> None:
    async def _run() -> None:
        payload = json.dumps({"task_id": "t-10mb", "evidence": [{"id": "ev1"}]}).encode("utf-8")
        raw = _FakeRawSession()

        async def _raise_oversize(path: str, **kwargs: Any) -> Any:
            raise RuntimeError("file is over the 10 MB a read returns; read it in parts")

        async def _dd_exec(cmd: str, _timeout: float | None) -> dict[str, Any]:
            assert "dd if=" in cmd and "base64 -w0" in cmd
            return {
                "exit_code": 0,
                "timed_out": False,
                "truncated": False,
                "output": base64.b64encode(payload).decode("ascii"),
            }

        raw.read_handler = _raise_oversize
        raw.exec_handler = _dd_exec

        guarded = solve_mod._wrap_live_session(raw, 300.0)
        ledger, err = await solve_mod._read_ledger(guarded)
        assert err is None
        assert ledger is not None
        assert ledger["task_id"] == "t-10mb"
        assert len(raw.exec_calls) == 1



    asyncio.run(_run())
def test_live_p05_stalled_truncation_raises_truncated_read_error() -> None:
    async def _run() -> None:
        raw = _FakeRawSession()

        async def _stalled_read(path: str, **kwargs: Any) -> dict[str, Any]:
            if "offset" not in kwargs:
                return {"content": "partial", "truncated": True, "eof": False}
            return {"content": "", "truncated": True, "eof": False}

        raw.read_handler = _stalled_read
        guarded = solve_mod._wrap_live_session(raw, 300.0)

        with pytest.raises(TruncatedReadError):
            await solve_mod._read_ledger(guarded)



    asyncio.run(_run())
def test_live_p06_cancel_during_plan_stops_execute_and_emits_done() -> None:
    async def _run() -> None:
        ctx = TaskSessionContext(task_id="t-cancel-plan", timeout_s=600.0)
        raw = _FakeRawSession(task_id="t-cancel-plan", context=ctx)
        worker_started = False

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            nonlocal worker_started
            if kwargs.get("final") is True:
                worker_started = True
                return "should not run"
            # Simulate external cancel arriving during PLAN
            ctx.request_cancel("user_cancelled")
            return "free text plan"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(None, ["free text"])),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        assert worker_started is False
        assert ctx.done_sent is True
        assert len(raw.done_payloads) == 1
        assert raw.done_payloads[0]["type"] == "done"
        assert raw.done_payloads[0]["status"] == "cancelled"
        assert "cancelled" in result.lower()



    asyncio.run(_run())
def test_live_p06_cancel_mid_staged_loop_stops_remaining_work_items() -> None:
    async def _run() -> None:
        ctx = TaskSessionContext(task_id="t-cancel-staged", timeout_s=600.0)
        raw = _FakeRawSession(task_id="t-cancel-staged", context=ctx)
        plan = _StubPlan(
            work_items=[
                {"id": "W1", "title": "First item", "description": "Step 1", "depends_on": []},
                {"id": "W2", "title": "Second item", "description": "Step 2", "depends_on": []},
            ]
        )
        started_items: list[str] = []

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            text = "\n".join(str(m.get("content", "")) for m in messages)
            if kwargs.get("final") is not True:
                return "{}"
            if "This stage: W1" in text:
                started_items.append("W1")
                ctx.request_cancel("mid_run_cancel")
                return "W1 partial"
            if "This stage: W2" in text:
                started_items.append("W2")
            return "ok"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Rendered plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        assert started_items == ["W1"]
        assert ctx.done_sent is True
        assert len(raw.done_payloads) == 1
        assert raw.done_payloads[0]["status"] == "cancelled"
        assert "cancelled" in result.lower()



    asyncio.run(_run())
def test_live_p06_wrapup_stops_new_requests_and_emits_done() -> None:
    async def _run() -> None:
        ctx = TaskSessionContext(task_id="t-wrapup", timeout_s=600.0)
        raw = _FakeRawSession(task_id="t-wrapup", context=ctx)
        worker_started = False

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            nonlocal worker_started
            if kwargs.get("final") is True:
                worker_started = True
                return "should not run"
            ctx.enter_wrapup("deadline_approaching")
            return "free text plan"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(None, ["free text"])),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        assert worker_started is False
        assert ctx.done_sent is True
        assert len(raw.done_payloads) == 1
        assert "wrap-up" in result.lower()



    asyncio.run(_run())
def test_live_compat_legacy_str_read_and_one_arg_exec() -> None:
    async def _run() -> None:
        class _LegacyFakeSession:
            task_id = "legacy-1"
            instruction = "test"
            mcp_servers: tuple[Any, ...] = ()
            final_message = ""

            def time_left(self) -> float:
                return 300.0

            async def exec(self, command: str) -> dict[str, Any]:
                return {"exit_code": 0, "output": f"ran:{command}"}

            async def read_file(self, path: str) -> str:
                return '{"ok": true}'

            async def write_file(self, path: str, content: str) -> dict[str, Any]:
                return {"ok": True}

        guarded = solve_mod._wrap_live_session(_LegacyFakeSession(), 300.0)
        res = await guarded.exec("echo hi", timeout_sec=10.0)
        assert res["output"] == "ran:echo hi"
        raw_bytes = await guarded.read_file("data.json")
        assert isinstance(raw_bytes, bytes)
        assert json.loads(raw_bytes) == {"ok": True}

    asyncio.run(_run())
