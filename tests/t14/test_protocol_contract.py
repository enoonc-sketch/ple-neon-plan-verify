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
    frame = {
        "type": "task",
        "protocol": 1,
        "session_id": "sess-t14-001",
        "instruction": "Verify spread footing settlement on clay per FHWA-NHI-06-088.",
        "timeout_s": 21600.0,
        "workspace_dir": "/workspace/t14",
    }
    ctx = validate_task_frame(frame)
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t14-001"
    assert ctx.timeout_s == pytest.approx(21600.0)
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_version_rejected() -> None:
    bad_frame = {
        "type": "task",
        "protocol": 2,
        "session_id": "sess-t14-002",
        "instruction": "Test unsupported protocol.",
    }
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame(bad_frame)


def test_p03_out_of_order_responses_routed_by_request_id() -> None:
    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        router = InFlightRouter()
        fut_a = router.register("req-A")
        fut_b = router.register("req-B")

        # req-B arrives before req-A
        assert router.resolve({"request_id": "req-B", "value": "t90=7.539yr"}) is True
        assert router.resolve({"request_id": "req-A", "value": "q_net=172.25"}) is True
        return await fut_a, await fut_b

    res_a, res_b = asyncio.run(_run())
    assert res_a["value"] == "q_net=172.25"
    assert res_b["value"] == "t90=7.539yr"


def test_p04_exec_timeout_detected_via_exit_code_124_or_timed_out() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})


def test_p05_read_file_truncated_paginates_until_complete() -> None:
    calls: list[tuple[str, int, int]] = []

    async def _paged_read(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        if start == 1:
            return {"content": "chunk-1", "truncated": True}
        return {"content": "chunk-2", "truncated": False}

    full = asyncio.run(read_full_file_guarded(_paged_read, "settlement_t14.json", chunk_lines=100))
    assert full == "chunk-1\nchunk-2"
    assert calls == [("settlement_t14.json", 1, 100), ("settlement_t14.json", 101, 200)]


def test_p06_cancel_cancels_inflight_and_blocks_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-1")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-2")

    asyncio.run(_run())


def test_p07_oversized_or_malformed_json_blocked_locally() -> None:
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "bad", "value": float("nan")})

    oversized = {"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 64)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)


def test_p08_long_command_keepalive_kwargs() -> None:
    kw = websocket_keepalive_kwargs(command_timeout_s=900.0)
    assert kw["ping_interval"] == pytest.approx(20.0)
    assert kw["ping_timeout"] == pytest.approx(180.0)
    assert kw["max_size"] == MAX_FRAME_BYTES
