"""Real contract tests for Rev 4.0 §7.4 P-01 through P-08 using canonical T17 guards (no mocks)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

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
            "session_id": "sess-t26-001",
            "instruction": "Reconcile BP-1 and BP-2 PE comments.",
            "timeout_s": 21600.0,
            "workspace_dir": "/tmp/ws",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t26-001"
    assert ctx.timeout_s == 21600.0


def test_p02_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-t26-002",
                "instruction": "Invalid version test",
            }
        )


def test_p03_out_of_order_request_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "exit_code": 0, "stdout": "ok"}) is True
        assert router.resolve({"request_id": "req-1", "content": "full text"}) is True

        res1 = await fut1
        res2 = await fut2
        assert res1["content"] == "full text"
        assert res2["stdout"] == "ok"

    asyncio.run(_run())


def test_p04_exec_timeout_detection() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})

    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_guard() -> None:
    async def _run() -> str:
        calls: list[tuple[int, int]] = []

        async def _chunked_reader(path: str, start: int, end: int) -> dict[str, Any]:
            calls.append((start, end))
            if start == 1:
                return {"content": "chunk-1", "truncated": True}
            return {"content": "chunk-2", "truncated": False}

        full_text = await read_full_file_guarded(_chunked_reader, "PE_Comments.pdf", chunk_lines=100)
        assert len(calls) == 2
        return full_text

    assert asyncio.run(_run()) == "chunk-1\nchunk-2"


def test_p06_cancel_stops_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-active")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_or_malformed_frame_blocked() -> None:
    valid = encode_guarded_frame({"type": "request", "id": "req-9"})
    assert b'"req-9"' in valid

    oversized = {"type": "request", "blob": "x" * (MAX_FRAME_BYTES + 1024)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"bad_float": float("nan")})


def test_p08_long_command_keepalive_policy() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] >= 60.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
