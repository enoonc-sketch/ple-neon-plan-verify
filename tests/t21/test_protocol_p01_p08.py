"""Real protocol contract tests P-01 to P-08 against canonical ple.protocol.p01_p08_guards (no mocks)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ple.planner.budget import BudgetManager
from ple.protocol.p01_p08_guards import (
    MAX_FRAME_BYTES,
    InFlightRouter,
    ProtocolFrameError,
    ProtocolVersionError,
    ToolTimeoutError,
    check_exec_timeout,
    encode_guarded_frame,
    read_full_file_guarded,
    validate_task_frame,
    websocket_keepalive_kwargs,
)


def test_p01_valid_initial_task_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t21-001",
            "instruction": "Route staggered grid MEP",
            "timeout_s": 21600,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t21-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.workspace_dir == "/workspace"


def test_p02_reject_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame({"protocol": 2, "session_id": "sess-bad", "instruction": "x"})
    with pytest.raises(ProtocolVersionError):
        validate_task_frame({"protocol": 0, "session_id": "sess-bad", "instruction": "x"})


def test_p03_out_of_order_response_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "stdout": "verify_ok"}) is True
        assert router.resolve({"request_id": "req-1", "stdout": "plan_ok"}) is True
        assert (await fut2)["stdout"] == "verify_ok"
        assert (await fut1)["stdout"] == "plan_ok"
        assert router.resolve({"request_id": "req-2", "stdout": "duplicate"}) is False

    asyncio.run(_run())


def test_p04_exec_timeout_retry_then_replan() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_guard() -> None:
    pages = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": True},
        {"content": "line5", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _reader(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        return pages[len(calls) - 1]

    full = asyncio.run(read_full_file_guarded(_reader, "staggered_mep_t21.json", chunk_lines=2))
    assert full == "line1\nline2\nline3\nline4\nline5"
    assert len(calls) == 3


def test_p06_cancel_stops_requests_and_emits_concise_done() -> None:
    async def _run() -> None:
        now = [100.0]
        budget = BudgetManager(total_timeout_s=600.0, clock=lambda: now[0])
        router = InFlightRouter()
        inflight = router.register("req-before-cancel")

        router.handle_cancel()
        budget.mark_cancelled()

        assert router.cancelled is True
        assert inflight.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")
        assert budget.must_enter_finalize() is True
        assert budget.can_start_work_item(5.0) is False

        done_raw = encode_guarded_frame({"type": "done", "session_id": "sess-t21-001", "status": "cancelled"})
        assert b'"status": "cancelled"' in done_raw

    asyncio.run(_run())


def test_p07_intercept_oversized_and_malformed_frames() -> None:
    oversized = {"type": "exec", "payload": "A" * (MAX_FRAME_BYTES + 1)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "result", "value": float("nan")})

    ok_bytes = encode_guarded_frame({"type": "done", "status": "ok"})
    assert len(ok_bytes) < MAX_FRAME_BYTES


def test_p08_long_command_keepalive_and_timeout() -> None:
    kw = websocket_keepalive_kwargs(command_timeout_s=1800.0)
    assert kw["ping_interval"] == 20.0
    assert 60.0 <= kw["ping_timeout"] <= 180.0
    assert kw["max_size"] == MAX_FRAME_BYTES
