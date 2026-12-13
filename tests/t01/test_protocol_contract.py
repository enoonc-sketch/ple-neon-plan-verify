"""Real protocol contract tests P-01..P-08 against T17 v3 p01_p08_guards (zero mocks)."""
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
            "protocol": 1,
            "session_id": "sess-t01-001",
            "instruction": "Perform solar supplemental review per IEEE 1547-2018.",
            "timeout_s": 21600.0,
            "workspace_dir": "/tmp/t01",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t01-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_rejected() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "Test unsupported protocol.",
            }
        )


def test_p03_out_of_order_response_routing() -> None:
    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        router = InFlightRouter()
        fut_1 = router.register("req-1")
        fut_2 = router.register("req-2")
        assert router.resolve({"request_id": "req-2", "content": "feeder_data"}) is True
        assert router.resolve({"request_id": "req-1", "stdout": "ok"}) is True
        return await fut_1, await fut_2

    res_1, res_2 = asyncio.run(_run())
    assert res_1["stdout"] == "ok"
    assert res_2["content"] == "feeder_data"


def test_p04_exec_timeout_detection() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_paginates_to_completion() -> None:
    lines = [f"line-{i}" for i in range(1, 11)]

    async def _read_chunk(_path: str, start: int, end: int) -> dict[str, Any]:
        chunk = lines[start - 1 : end]
        return {"content": "\n".join(chunk), "truncated": end < len(lines)}

    full_text = asyncio.run(read_full_file_guarded(_read_chunk, "feeder.csv", chunk_lines=4))
    assert full_text.splitlines() == lines


def test_p06_cancel_stops_new_requests_and_cancels_inflight() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        pending = router.register("req-active")
        router.handle_cancel()
        assert router.cancelled is True
        assert pending.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversize_or_malformed_json_blocked() -> None:
    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"bad_value": float("nan")})

    oversize = {"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 128)}
    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB"):
        encode_guarded_frame(oversize)

    raw = encode_guarded_frame({"type": "done", "status": "ok"})
    assert b'"done"' in raw


def test_p08_long_command_keepalive_guard() -> None:
    cfg = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert cfg["ping_interval"] == 20.0
    assert cfg["ping_timeout"] >= 60.0
    assert cfg["max_size"] == MAX_FRAME_BYTES
