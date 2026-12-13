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


def test_p01_valid_task_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t22-001",
            "instruction": "Diagnose FDS divergence",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t22-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-t22-002",
                "instruction": "Diagnose FDS divergence",
            }
        )


def test_p03_out_of_order_request_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "payload": "log_data"}) is True
        assert router.resolve({"request_id": "req-1", "payload": "fds_data"}) is True

        assert (await fut1)["payload"] == "fds_data"
        assert (await fut2)["payload"] == "log_data"

    asyncio.run(_run())


def test_p04_exec_timeout_detected() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})

    # Normal exit does not raise
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_paginates_to_completion() -> None:
    pages = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _real_paged_reader(path: str, start: int, end: int) -> dict[str, Any]:
        idx = len(calls)
        calls.append((path, start, end))
        return pages[idx]

    full = asyncio.run(read_full_file_guarded(_real_paged_reader, "case.out", chunk_lines=2))
    assert full == "line1\nline2\nline3\nline4"
    assert calls == [("case.out", 1, 2), ("case.out", 3, 4)]


def test_p06_cancel_stops_new_requests_and_cancels_inflight() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-inflight")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_and_malformed_frames_blocked_locally() -> None:
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "result", "bad": float("nan")})

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "write_file", "content": "A" * (MAX_FRAME_BYTES + 128)})


def test_p08_long_command_keepalive_kwargs() -> None:
    cfg = websocket_keepalive_kwargs(command_timeout_s=1800.0)
    assert cfg["ping_interval"] == 20.0
    assert cfg["ping_timeout"] == 180.0
    assert cfg["max_size"] == MAX_FRAME_BYTES
