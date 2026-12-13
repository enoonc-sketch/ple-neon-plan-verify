"""tests/test_protocol_contract.py — Real §7.4 Protocol Contract Tests (P-01 to P-08) on T17 v3 guards."""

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


def test_p01_valid_task_handshake() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "t29-v3-s1",
            "instruction": "Design roof deck per AISI S310-20",
            "timeout_s": 21600.0,
            "workspace_dir": "/tmp/ws",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "t29-v3-s1"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_rejected() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame({"protocol": 2, "session_id": "s2", "instruction": "noop"})


def test_p03_out_of_order_request_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req_1")
        fut2 = router.register("req_2")
        assert router.resolve({"request_id": "req_2", "payload": "B"}) is True
        assert router.resolve({"request_id": "req_1", "payload": "A"}) is True
        assert (await fut1)["payload"] == "A"
        assert (await fut2)["payload"] == "B"

    asyncio.run(_run())


def test_p04_exec_timeout_detected() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})


def test_p05_read_file_truncated_pagination() -> None:
    async def _fake_reader(_path: str, start: int, _end: int) -> dict[str, Any]:
        if start == 1:
            return {"content": "line1\nline2", "truncated": True}
        return {"content": "line3\nline4", "truncated": False}

    full = asyncio.run(read_full_file_guarded(_fake_reader, "deck.json", chunk_lines=2))
    assert full == "line1\nline2\nline3\nline4"


def test_p06_cancel_stops_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req_active")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req_after_cancel")

    asyncio.run(_run())


def test_p07_oversize_frame_and_malformed_json_blocked() -> None:
    raw = encode_guarded_frame({"type": "done", "status": "ok"})
    assert len(raw) < MAX_FRAME_BYTES

    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB"):
        encode_guarded_frame({"blob": "x" * (MAX_FRAME_BYTES + 128)})

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"val": float("nan")})


def test_p08_long_command_keepalive_kwargs() -> None:
    kw = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kw["ping_interval"] == 20.0
    assert 60.0 <= kw["ping_timeout"] <= 180.0
    assert kw["max_size"] == MAX_FRAME_BYTES
