"""kit check smoke-stage regression tests: the official evaluator frame.

kit check's smoke stage sends the official task frame built by
``kit/protocol.py`` ``task_message``: ``{"type": "task", "protocol": 1,
"session": ..., "instruction": ..., "workdir": ...,
"limits": {"agent_timeout_sec": ...}, "mcp_servers": [...]}``.

The P2 guard (``ple/protocol/p01_p08_guards.py``) was written against an
assumed frame using ``session_id`` / ``workspace_dir`` / ``timeout_s`` and
hard-indexed ``frame["session_id"]``. On the official frame that raised a
bare ``KeyError``, the socket closed with 1011, and kit check's smoke stage
failed on 2026-12-11 even though build / model / listen all passed.

These tests pin the fix: the official frame is accepted (session, workdir
and the limits timeout are all honoured), the legacy in-repo spellings
still work, and a malformed first frame gets a clean error frame plus a
1002 close instead of an unhandled exception.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

import serve
from ple.planner.budget import BudgetManager
from ple.protocol.p01_p08_guards import (
    InFlightRouter,
    ProtocolFrameError,
    ProtocolVersionError,
    TaskContext,
    validate_task_frame,
)


def _official_frame(**overrides: Any) -> dict[str, Any]:
    """The exact frame shape ``kit/protocol.py`` ``task_message`` builds."""
    frame: dict[str, Any] = {
        "type": "task",
        "protocol": 1,
        "session": "abc123def456",
        "instruction": "HELLO",
        "workdir": "/app",
        "limits": {"agent_timeout_sec": 597, "exec_timeout_sec": 600},
        "mcp_servers": [],
    }
    frame.update(overrides)
    return frame


def test_validate_accepts_official_relay_frame() -> None:
    ctx = validate_task_frame(_official_frame())
    assert ctx.protocol == 1
    assert ctx.session_id == "abc123def456"
    assert ctx.instruction == "HELLO"
    assert ctx.workspace_dir == "/app"
    assert ctx.timeout_s == 597.0


def test_validate_prefers_official_session_over_legacy_session_id() -> None:
    ctx = validate_task_frame(
        _official_frame(session="official-one", session_id="legacy-one")
    )
    assert ctx.session_id == "official-one"


def test_validate_still_accepts_legacy_session_id_frame() -> None:
    ctx = validate_task_frame(
        {
            "type": "task",
            "protocol": 1,
            "session_id": "sess-t09-001",
            "instruction": "Calculate LV cable schedule.",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace/t09",
        }
    )
    assert ctx.session_id == "sess-t09-001"
    assert ctx.workspace_dir == "/workspace/t09"
    assert ctx.timeout_s == 21600.0


def test_validate_rejects_frame_without_session() -> None:
    frame = _official_frame()
    del frame["session"]
    with pytest.raises(ProtocolFrameError):
        validate_task_frame(frame)


def test_validate_rejects_frame_without_instruction() -> None:
    frame = _official_frame()
    del frame["instruction"]
    with pytest.raises(ProtocolFrameError):
        validate_task_frame(frame)


def test_validate_rejects_non_task_type() -> None:
    with pytest.raises(ProtocolFrameError):
        validate_task_frame(_official_frame(type="result"))


def test_validate_still_rejects_unsupported_protocol() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(_official_frame(protocol=2))


class _FakeWebSocket:
    """Minimal fake: returns one first frame, then ends the message stream."""

    def __init__(self, first: str) -> None:
        self._first = first
        self.sent: list[dict[str, Any]] = []
        self.closed: tuple[int, str] | None = None

    async def recv(self) -> str:
        return self._first

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code or 0, reason or "")

    def __aiter__(self):
        async def _gen():
            # Yield control so the scheduled solve task runs before the
            # stream ends (a real socket yields on every read; a fake that
            # ends immediately would starve the task and it would be
            # cancelled unseen).
            for _ in range(5):
                await asyncio.sleep(0)
            return
            yield  # pragma: no cover - never yields

        return _gen()


def test_handle_ws_session_accepts_official_frame() -> None:
    seen: list[dict[str, Any]] = []

    async def _solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        seen.append(
            {
                "session_id": ctx.session_id,
                "instruction": ctx.instruction,
                "workspace_dir": ctx.workspace_dir,
                "timeout_s": ctx.timeout_s,
            }
        )

    ws = _FakeWebSocket(json.dumps(_official_frame()))
    asyncio.run(serve.make_guarded_ws_handler(_solve)(ws))

    assert len(seen) == 1
    assert seen[0] == {
        "session_id": "abc123def456",
        "instruction": "HELLO",
        "workspace_dir": "/app",
        "timeout_s": 597.0,
    }
    assert not [f for f in ws.sent if f.get("type") == "error"]
    assert ws.closed is None


def test_handle_ws_session_rejects_frame_without_session_cleanly() -> None:
    called = False

    async def _solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        nonlocal called
        called = True

    frame = _official_frame()
    del frame["session"]
    ws = _FakeWebSocket(json.dumps(frame))
    asyncio.run(serve.make_guarded_ws_handler(_solve)(ws))

    assert called is False
    assert ws.sent and ws.sent[0]["type"] == "error"
    assert ws.closed == (1002, "Malformed task frame")


def test_router_resolves_official_id_field() -> None:
    """P-03: the relay's result frame carries the request id in "id"."""

    async def _run() -> bool:
        router = InFlightRouter()
        fut = router.register("1")
        resolved = router.resolve(
            {"type": "result", "id": "1", "ok": True, "exit_code": 0, "output": ""}
        )
        assert resolved is True
        result = await fut
        assert result["exit_code"] == 0
        return True

    assert asyncio.run(_run()) is True


def test_router_still_resolves_legacy_request_id_field() -> None:
    """P-03: the older in-repo "request_id" spelling still resolves."""

    async def _run() -> bool:
        router = InFlightRouter()
        fut = router.register("7")
        resolved = router.resolve({"type": "result", "request_id": "7", "ok": True})
        assert resolved is True
        await fut
        return True

    assert asyncio.run(_run()) is True


def test_router_ignores_result_with_no_id() -> None:
    async def _run() -> bool:
        router = InFlightRouter()
        router.register("1")
        assert router.resolve({"type": "result", "ok": True}) is False
        assert router.resolve({"type": "result", "id": "99", "ok": True}) is False
        return True

    assert asyncio.run(_run()) is True


def test_routed_session_exec_round_trip_official_result() -> None:
    """End-to-end repro of the 2026-12-11 smoke stall: the first live
    tool call (snapshot's ``find``) must complete when the relay answers
    with the official result frame ({"type": "result", "id": "1"}).
    Before the fix the router only read "request_id", the Future never
    resolved, and the agent sat silent until the 597 s cancel."""

    async def _run() -> dict[str, Any]:
        router = InFlightRouter()
        ctx = TaskContext(
            session_id="abc123def456",
            protocol=1,
            instruction="HELLO",
            timeout_s=597.0,
            workspace_dir="/app",
        )
        budget = BudgetManager(total_timeout_s=597.0)
        ws = _FakeWebSocket(json.dumps(_official_frame()))
        session = serve._RoutedSession(ws, ctx, router, budget)
        task = asyncio.create_task(session.exec("find . -type f | sort"))
        for _ in range(10):
            await asyncio.sleep(0)
        # The request must have gone out with the official "id" field.
        assert ws.sent and ws.sent[0]["type"] == "exec"
        assert ws.sent[0]["id"] == "1"
        # The relay answers with the official result frame.
        assert router.resolve(
            {"type": "result", "id": "1", "ok": True, "exit_code": 0, "output": ""}
        )
        return await asyncio.wait_for(task, timeout=5.0)

    result = asyncio.run(_run())
    assert result["exit_code"] == 0
