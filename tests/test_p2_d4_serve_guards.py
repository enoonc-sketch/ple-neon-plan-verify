"""P2-D4 tests for serve live-path wiring and P-02/P-04/P-05/P-06/P-07/P-08 guards.

Verifies:
- serve.py routes live WebSocket traffic through guarded_session.handle_ws_session
  while preserving P-07 16MiB frame cap assertion and taskbridge.run compatibility.
- P-02 protocol version rejection & acceptance on live handler.
- P-04 exec timeout (exit_code=124 and timed_out=True) -> bounded retry then
  ExecReplanRequired (never infinite retry).
- P-05 read_file truncated=True -> segmented re-read returns full file and
  never treats truncated output as complete.
- P-06 cancel -> stops new requests immediately and emits concise done within
  cancel window.
- P-08 long command -> timeout respected and WebSocket keepalive ping_timeout
  prevents false disconnect.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

import serve
import taskbridge
from ple.protocol import p01_p08_guards
from ple.protocol.session import (
    ExecReplanRequired,
    GuardedSessionWrapper,
    SessionCancelledError,
    TaskSessionContext,
    TruncatedReadError,
)


class _FakeWebSocket:
    """Fake WebSocket speaking the real protocol (``protocol`` int, not ``protocol_version``).

    ``recv`` returns the first task frame; ``__aiter__`` waits until the
    solve factory signals ``finished`` (or a timeout) so the guarded
    loop cannot end before the factory runs.
    """

    def __init__(self, incoming: list[str], finished: asyncio.Event | None = None) -> None:
        self._incoming = list(incoming)
        self._finished = finished or asyncio.Event()
        self.sent: list[dict[str, Any]] = []
        self.closed: tuple[int | None, str | None] | None = None

    async def recv(self) -> str:
        return self._incoming.pop(0)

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


class _FakeRawSession:
    def __init__(
        self,
        *,
        exec_responses: list[dict[str, Any]] | None = None,
        file_content: str = "",
        truncate_first_read: bool = False,
        stall_segmented_read: bool = False,
    ) -> None:
        self._exec_responses = list(exec_responses or [])
        self.exec_calls: list[tuple[str, float | None]] = []
        self.read_calls: list[tuple[str, int | None, int | None]] = []
        self.done_payloads: list[dict[str, Any]] = []
        self._file_bytes = file_content.encode("utf-8")
        self._truncate_first_read = truncate_first_read
        self._stall_segmented_read = stall_segmented_read

    async def exec(self, command: str, timeout_sec: float | None = None) -> dict[str, Any]:
        self.exec_calls.append((command, timeout_sec))
        if self._exec_responses:
            return self._exec_responses.pop(0)
        return {"exit_code": 0, "stdout": "ok", "timed_out": False}

    async def read_file(
        self,
        path: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        self.read_calls.append((path, offset, limit))
        if offset is None and limit is None:
            if self._truncate_first_read:
                snippet = self._file_bytes[:16].decode("utf-8", errors="ignore")
                return {"content": snippet, "truncated": True, "eof": False}
            return {"content": self._file_bytes.decode("utf-8"), "truncated": False, "eof": True}

        if self._stall_segmented_read:
            return {"content": "", "truncated": True, "eof": False}

        start = offset or 0
        size = limit or len(self._file_bytes)
        chunk = self._file_bytes[start : start + size]
        eof = (start + size) >= len(self._file_bytes)
        return {
            "content": chunk.decode("utf-8"),
            "truncated": not eof,
            "eof": eof,
        }

    async def send_done(self, payload: dict[str, Any]) -> None:
        self.done_payloads.append(payload)


# --- serve.py Live-Path Wiring & P-02 / P-07 / P-08 Tests ---


def test_serve_frame_cap_matches_taskbridge_p07() -> None:
    assert p01_p08_guards.MAX_FRAME_BYTES == taskbridge.MAX_FRAME
    kwargs = serve.build_live_server_kwargs(command_timeout_s=1800.0)
    assert kwargs["max_size"] == taskbridge.MAX_FRAME


def test_serve_live_path_rejects_bad_protocol_version_p02() -> None:
    """P-02 on the real path: protocol != 1 -> error frame + close(1002), solve never called.

    Local-verification rewrite: the D4 draft used the stub frame format
    (``protocol_version`` string) and a 2-arg solve; the real
    ``validate_task_frame`` requires ``protocol`` == 1 (int) plus
    ``session_id`` / ``instruction``, and ``handle_ws_session`` calls a
    4-arg factory.
    """
    called = False

    async def _solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        nonlocal called
        called = True

    ws = _FakeWebSocket(
        [json.dumps({"type": "task", "protocol": 99, "session_id": "T03", "instruction": "x"})]
    )
    handler = serve.make_guarded_ws_handler(_solve)
    result: None = asyncio.run(handler(ws))

    assert called is False
    assert result is None  # real handle_ws_session returns None
    assert ws.sent and ws.sent[0]["type"] == "error"
    assert ws.closed == (1002, "Unsupported protocol version")


def test_serve_live_path_accepts_valid_protocol_version_p02() -> None:
    """P-02 on the real path: protocol == 1 -> the 4-arg factory runs with a real TaskContext."""
    seen: list[dict[str, Any]] = []
    finished = asyncio.Event()

    async def _solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        seen.append({"session_id": ctx.session_id, "instruction": ctx.instruction})
        finished.set()

    ws = _FakeWebSocket(
        [
            json.dumps(
                {
                    "type": "task",
                    "protocol": 1,
                    "session_id": "T03",
                    "instruction": "do it",
                    "timeout_s": 300,
                }
            )
        ],
        finished=finished,
    )
    handler = serve.make_guarded_ws_handler(_solve)
    result: None = asyncio.run(handler(ws))

    assert result is None  # real handle_ws_session returns None
    assert len(seen) == 1
    assert seen[0] == {"session_id": "T03", "instruction": "do it"}
    assert not [f for f in ws.sent if f.get("type") == "error"]


def test_serve_preserves_taskbridge_run_fallback_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run(use_guarded_ws=False)`` delegates to the real ``taskbridge.run``.

    Local-verification rewrite: the D4 draft ran against the stub
    ``taskbridge.run`` returning a dict; here the real function is
    monkeypatched to record the call (it would otherwise serve forever).
    """

    async def _dummy_solve(session: Any) -> None:
        return None

    calls: list[Any] = []

    def _fake_run(handler: Any, port: int | None = None) -> str:
        calls.append((handler, port))
        return "taskbridge.run called"

    monkeypatch.setattr(taskbridge, "run", _fake_run)
    res = serve.run(_dummy_solve, use_guarded_ws=False)
    assert res == "taskbridge.run called"
    assert calls == [(_dummy_solve, None)]


def test_p08_long_command_keepalive_prevents_ping_timeout() -> None:
    # Local-verification correction: the D4 draft asserted
    # ping_timeout >= command_timeout, which contradicts the canonical
    # guard (ple.protocol.p01_p08_guards.websocket_keepalive_kwargs):
    # ping_timeout is DECOUPLED from the command timeout and capped at
    # 180s (max(60, min(cmd*0.25, 180))) precisely so a long command is
    # not killed by a ping timeout, while pings still go out every 20s.
    cmd_timeout = 2400.0
    kwargs = serve.build_live_server_kwargs(command_timeout_s=cmd_timeout)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 180.0  # capped, not >= cmd_timeout
    assert kwargs["ping_timeout"] < cmd_timeout  # decoupled by design
    assert kwargs["max_size"] == p01_p08_guards.MAX_FRAME_BYTES


# --- P-04 Exec Timeout -> Bounded Retry or Replan Tests ---


def test_p04_exec_exit_124_bounded_retry_then_replan() -> None:
    raw = _FakeRawSession(
        exec_responses=[
            {"exit_code": 124, "stdout": "", "timed_out": False},
            {"exit_code": 124, "stdout": "", "timed_out": False},
            {"exit_code": 0, "stdout": "never-reached", "timed_out": False},
        ]
    )
    ctx = TaskSessionContext(task_id="T19", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx, max_exec_retries=1)

    with pytest.raises(ExecReplanRequired) as exc_info:
        asyncio.run(wrapper.exec_guarded("run_heavy_solver.py", timeout_s=30.0))

    assert exc_info.value.attempts == 2
    assert len(raw.exec_calls) == 2  # Strictly bounded; never infinite.


def test_p04_exec_timed_out_flag_recovers_within_retry_bound() -> None:
    raw = _FakeRawSession(
        exec_responses=[
            {"exit_code": 1, "stdout": "", "timed_out": True},
            {"exit_code": 0, "stdout": "converged", "timed_out": False},
        ]
    )
    ctx = TaskSessionContext(task_id="T14", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx, max_exec_retries=1)

    res = asyncio.run(wrapper.exec_guarded("solve_settlement.py", timeout_s=60.0))
    assert res["exit_code"] == 0
    assert res["stdout"] == "converged"
    assert len(raw.exec_calls) == 2


# --- P-05 Truncated read_file -> Segmented Re-Read Tests ---


def test_p05_truncated_read_triggers_segmented_reread_full_content() -> None:
    full_text = "LINE-" + ("0123456789ABCDEF" * 8) + "-END"
    raw = _FakeRawSession(file_content=full_text, truncate_first_read=True)
    ctx = TaskSessionContext(task_id="T03", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx, default_read_chunk_bytes=32)

    content = asyncio.run(wrapper.read_file_guarded("inputs/large_spec.txt"))
    assert content == full_text
    assert len(raw.read_calls) > 2  # Initial truncated read + multiple segments.


def test_p05_stalled_truncated_read_never_returns_partial_as_full() -> None:
    raw = _FakeRawSession(
        file_content="0123456789ABCDEF0123456789ABCDEF",
        truncate_first_read=True,
        stall_segmented_read=True,
    )
    ctx = TaskSessionContext(task_id="T03", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx, default_read_chunk_bytes=16)

    with pytest.raises(TruncatedReadError):
        asyncio.run(wrapper.read_file_guarded("inputs/broken_stream.txt"))


# --- P-06 Cancel -> Stop New Requests & Concise Done Within Window ---


def test_p06_cancel_blocks_new_requests_and_emits_concise_done() -> None:
    raw = _FakeRawSession()
    ctx = TaskSessionContext(task_id="T24", timeout_s=300.0, cancel_window_s=10.0)
    wrapper = GuardedSessionWrapper(raw, ctx)

    ctx.request_cancel("evaluator_cancel")

    with pytest.raises(SessionCancelledError):
        asyncio.run(wrapper.exec_guarded("echo should_not_run"))
    assert len(raw.exec_calls) == 0

    done = asyncio.run(wrapper.emit_done("Cancelled cleanly; partial ledger preserved."))
    assert done["type"] == "done"
    assert done["status"] == "cancelled"
    assert len(raw.done_payloads) == 1


def test_p06_cancel_window_expired_blocks_late_done() -> None:
    now = [100.0]

    def _clock() -> float:
        return now[0]

    raw = _FakeRawSession()
    ctx = TaskSessionContext(task_id="T24", timeout_s=300.0, cancel_window_s=5.0, clock=_clock)
    wrapper = GuardedSessionWrapper(raw, ctx)

    ctx.request_cancel("evaluator_cancel")
    now[0] += 6.0  # Exceed 5s cancel window.

    with pytest.raises(SessionCancelledError, match="window"):
        asyncio.run(wrapper.emit_done("Too late"))


# --- P-08 Long Command Timeout Clamped to Remaining Session Budget ---


def test_p08_long_command_clamps_timeout_to_session_remaining() -> None:
    now = [0.0]

    def _clock() -> float:
        return now[0]

    raw = _FakeRawSession(exec_responses=[{"exit_code": 0, "stdout": "done", "timed_out": False}])
    ctx = TaskSessionContext(task_id="T22", timeout_s=100.0, clock=_clock)
    now[0] = 65.0  # 35s remaining
    wrapper = GuardedSessionWrapper(raw, ctx)

    res = asyncio.run(wrapper.exec_guarded("fds_long_run.sh", timeout_s=600.0))
    assert res["exit_code"] == 0
    assert raw.exec_calls[0][1] == pytest.approx(35.0)
