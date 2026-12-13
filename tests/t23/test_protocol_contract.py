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
            "session_id": "sess-t23-001",
            "instruction": "Verify LES mesh resolution for T23.",
            "timeout_s": 21600,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t23-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.workspace_dir == "/workspace"


def test_p02_unsupported_protocol() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "Unsupported protocol version",
            }
        )


def test_p03_out_of_order_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "exit_code": 0}) is True
        assert router.resolve({"request_id": "req-1", "content": "ok"}) is True

        res2 = await fut2
        res1 = await fut1
        assert res2["exit_code"] == 0
        assert res1["content"] == "ok"

    asyncio.run(_run())


def test_p04_exec_timeout_handling() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_truncated_read_pagination() -> None:
    chunks = [
        {"content": "line-1..400", "truncated": True},
        {"content": "line-401..600", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _reader(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        return chunks[len(calls) - 1]

    full = asyncio.run(read_full_file_guarded(_reader, "les_mesh_t23.json", chunk_lines=400))
    assert full == "line-1..400\nline-401..600"
    assert calls == [("les_mesh_t23.json", 1, 400), ("les_mesh_t23.json", 401, 800)]


def test_p06_cancel_graceful_done() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-live")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversize_and_malformed_guard() -> None:
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"value": float("nan")})

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"data": "x" * (MAX_FRAME_BYTES + 1024)})

    valid = encode_guarded_frame({"type": "done", "ok": True})
    assert len(valid) <= MAX_FRAME_BYTES


def test_p08_long_command_keepalive() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=1800.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 180.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
