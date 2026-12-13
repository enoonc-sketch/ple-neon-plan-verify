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


def test_p01_valid_task_first_frame() -> None:
    ctx = validate_task_frame(
        {
            "type": "task",
            "protocol": 1,
            "session_id": "sess-t28",
            "instruction": "Solve T28 seismic diaphragm shear",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t28"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "type": "task",
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "Solve T28",
                "timeout_s": 600.0,
                "workspace_dir": "/workspace",
            }
        )


def test_p03_out_of_order_result_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut_a = router.register("req-a")
        fut_b = router.register("req-b")
        assert router.resolve({"request_id": "req-b", "result": {"content": "B"}}) is True
        assert router.resolve({"request_id": "req-a", "result": {"content": "A"}}) is True
        assert (await fut_a)["result"]["content"] == "A"
        assert (await fut_b)["result"]["content"] == "B"

    asyncio.run(_run())


def test_p04_exec_timeout_raises_tool_timeout_error() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": True})


def test_p05_read_file_truncated_reads_all_chunks() -> None:
    chunks = [
        {"content": "line1\nline2\n", "truncated": True},
        {"content": "line3\nline4\n", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _read_fn(path: str, offset: int, limit: int) -> dict[str, Any]:
        calls.append((path, offset, limit))
        return chunks[len(calls) - 1]

    full_text = asyncio.run(read_full_file_guarded(_read_fn, "seismic_t28.json", chunk_lines=2))
    assert len(calls) == 2
    assert "line1" in full_text
    assert "line4" in full_text


def test_p06_cancel_stops_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-inflight")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_frame_and_malformed_json_intercepted() -> None:
    oversized = {"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 1024)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)

    malformed = {"type": "write_file", "val": float("nan")}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(malformed)


def test_p08_long_command_uses_command_timeout_not_ping() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=480.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 120.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
