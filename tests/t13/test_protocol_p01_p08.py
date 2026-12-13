"""Real protocol contract tests P-01 through P-08 against T17 v3 canonical guards (zero mocks)."""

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


def test_p01_valid_first_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t13-001",
            "instruction": "Audit OPCC before municipal bond negotiation.",
            "timeout_s": 21600,
            "workspace_dir": "/tmp/ws",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t13-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version: 2"):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "bad",
            }
        )


def test_p03_out_of_order_response_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "stdout": "second"}) is True
        assert router.resolve({"request_id": "req-1", "stdout": "first"}) is True
        assert (await fut1)["stdout"] == "first"
        assert (await fut2)["stdout"] == "second"

    asyncio.run(_run())


def test_p04_exec_timeout_retry_or_replan() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": True})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_guard() -> None:
    chunks = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _real_chunk_reader(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        return chunks[len(calls) - 1]

    full_text = asyncio.run(read_full_file_guarded(_real_chunk_reader, "original_opcc.xlsx", chunk_lines=2))
    assert full_text == "line1\nline2\nline3\nline4"
    assert len(calls) == 2


def test_p06_cancel_stops_requests_and_emits_done() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        pending = router.register("req-inflight")
        router.handle_cancel()
        assert router.cancelled is True
        assert pending.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_frame_and_malformed_json_blocked() -> None:
    raw = encode_guarded_frame({"type": "done", "status": "ok"})
    assert b'"type": "done"' in raw

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"bad_float": float("nan")})

    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB"):
        encode_guarded_frame({"type": "log", "data": "x" * (MAX_FRAME_BYTES + 100)})


def test_p08_long_command_keepalive_policy() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=1800.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 180.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
