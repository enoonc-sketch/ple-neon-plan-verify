"""WP-01 protocol contract tests P-01 through P-08 against canonical ple.protocol.p01_p08_guards."""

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


def test_p01_valid_task_init_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t11-001",
            "instruction": "Revise street tree plan and plant schedule.",
            "timeout_s": 21600,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t11-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_version() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version: 2"):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "Revise sheet.",
            }
        )


def test_p03_out_of_order_request_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "result": {"ok": True}}) is True
        assert router.resolve({"request_id": "req-1", "result": {"trees": 18}}) is True

        res2 = await fut2
        res1 = await fut1
        assert res2["result"]["ok"] is True
        assert res1["result"]["trees"] == 18

    asyncio.run(_run())


def test_p04_exec_timeout_retry_and_replan() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})


def test_p05_read_file_truncated_guard() -> None:
    calls: list[tuple[str, int, int]] = []

    async def _chunked_reader(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        if start == 1:
            return {"content": "line-1..400", "truncated": True}
        return {"content": "line-401..520", "truncated": False}

    content = asyncio.run(read_full_file_guarded(_chunked_reader, "streetscape_t11.json", chunk_lines=400))
    assert content == "line-1..400\nline-401..520"
    assert len(calls) == 2
    assert calls[0] == ("streetscape_t11.json", 1, 400)
    assert calls[1] == ("streetscape_t11.json", 401, 800)


def test_p06_cancel_stops_requests_and_emits_done() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-active")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversize_and_malformed_json_blocked() -> None:
    valid_bytes = encode_guarded_frame({"type": "done", "status": "ok"})
    assert b'"done"' in valid_bytes

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"value": float("nan")})

    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB limit"):
        encode_guarded_frame({"type": "write_file", "data": "x" * (MAX_FRAME_BYTES + 128)})


def test_p08_long_command_keepalive_and_timeout() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 150.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
