from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ple.protocol.p01_p08_guards import (
    MAX_FRAME_BYTES,
    SUPPORTED_PROTOCOL_VERSION,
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


def test_p01_validate_task_frame_accepts_protocol_v1() -> None:
    ctx = validate_task_frame(
        {
            "session_id": "sess-t07-001",
            "protocol": SUPPORTED_PROTOCOL_VERSION,
            "instruction": "Audit Apex Tower PV PTO package under NEC 690 and 705.",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace/t07",
            "metadata": {"task_id": "T07"},
        }
    )
    assert ctx.session_id == "sess-t07-001"
    assert ctx.protocol == 1
    assert ctx.timeout_s == 21600.0
    assert ctx.workspace_dir == "/workspace/t07"
    assert ctx.cancelled is False
    assert ctx.metadata["task_id"] == "T07"


def test_p02_validate_task_frame_rejects_unsupported_protocol() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "session_id": "sess-t07-002",
                "protocol": 2,
                "instruction": "Audit PV system",
            }
        )


def test_p03_inflight_router_routes_out_of_order_responses() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut_a = router.register("req-a")
        fut_b = router.register("req-b")

        assert router.resolve({"request_id": "req-b", "status": "ok", "value": 2}) is True
        assert router.resolve({"request_id": "req-a", "status": "ok", "value": 1}) is True
        assert router.resolve({"request_id": "req-unknown"}) is False

        res_a = await fut_a
        res_b = await fut_b
        assert res_a["value"] == 1
        assert res_b["value"] == 2

    asyncio.run(_run())


def test_p04_check_exec_timeout_detects_exit_124_and_timed_out_flag() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})


def test_p05_read_full_file_guarded_paginates_until_complete() -> None:
    lines = [f"line-{idx:03d}" for idx in range(1, 13)]

    async def _chunked_reader(_path: str, start_line: int, end_line: int) -> dict[str, Any]:
        chunk = lines[start_line - 1 : end_line]
        return {
            "content": "\n".join(chunk),
            "truncated": end_line < len(lines),
        }

    full_text = asyncio.run(
        read_full_file_guarded(_chunked_reader, "commissioning_log.csv", chunk_lines=5, max_chunks=5)
    )
    assert full_text.splitlines() == lines


def test_p06_inflight_router_handle_cancel_cancels_pending_and_blocks_new() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-cancel-1")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_encode_guarded_frame_blocks_nan_and_oversized_payloads() -> None:
    valid_bytes = encode_guarded_frame({"type": "tool_call", "request_id": "r1", "ok": True})
    assert b'"request_id": "r1"' in valid_bytes

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"bad_float": float("nan")})

    oversized = {"blob": "x" * (MAX_FRAME_BYTES + 128)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)


def test_p08_websocket_keepalive_kwargs_decouples_ping_timeout() -> None:
    short_cfg = websocket_keepalive_kwargs(60.0)
    long_cfg = websocket_keepalive_kwargs(3600.0)

    assert short_cfg["ping_interval"] == 20.0
    assert short_cfg["ping_timeout"] == 60.0
    assert short_cfg["max_size"] == MAX_FRAME_BYTES

    assert long_cfg["ping_interval"] == 20.0
    assert long_cfg["ping_timeout"] == 180.0
    assert long_cfg["max_size"] == MAX_FRAME_BYTES
