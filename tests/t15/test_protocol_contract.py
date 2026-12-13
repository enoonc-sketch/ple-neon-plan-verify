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


def _valid_task_frame() -> dict[str, Any]:
    return {
        "type": "task",
        "protocol": 1,
        "session_id": "sess-t15-001",
        "instruction": "Prepare T15 occupied building frame extension method package.",
        "timeout_s": 21600.0,
        "workspace_dir": "/workspace/t15",
    }


def test_p01_valid_initial_task_frame() -> None:
    ctx = validate_task_frame(_valid_task_frame())
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t15-001"
    assert ctx.timeout_s == 21600.0


def test_p02_reject_unsupported_protocol_version() -> None:
    bad_frame = _valid_task_frame()
    bad_frame["protocol"] = 2
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(bad_frame)


def test_p03_out_of_order_inflight_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "content": "file-data"}) is True
        assert router.resolve({"request_id": "req-1", "exit_code": 0}) is True
        assert (await fut1)["exit_code"] == 0
        assert (await fut2)["content"] == "file-data"

    asyncio.run(_run())


def test_p04_exec_timeout_exit_124_and_timed_out_flag() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_paginates_to_complete() -> None:
    pages = [
        {"content": "line-1..400", "truncated": True},
        {"content": "line-401..700", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _reader(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        return pages[len(calls) - 1]

    full = asyncio.run(read_full_file_guarded(_reader, "method_pkg_t15.json", chunk_lines=400))
    assert len(calls) == 2
    assert full == "line-1..400\nline-401..700"


def test_p06_cancel_blocks_new_requests_and_cancels_inflight() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-1")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-2")

    asyncio.run(_run())


def test_p07_intercept_oversized_frame_and_invalid_json_locally() -> None:
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "bad", "value": float("nan")})

    oversized = {"type": "write_file", "content": "A" * (MAX_FRAME_BYTES + 1024)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized)


def test_p08_long_command_keepalive_decouples_ping_timeout() -> None:
    kw = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kw["ping_interval"] == 20.0
    assert 60.0 <= kw["ping_timeout"] <= 180.0
    assert kw["max_size"] == MAX_FRAME_BYTES
