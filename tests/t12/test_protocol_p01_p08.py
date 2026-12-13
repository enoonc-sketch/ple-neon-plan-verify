from __future__ import annotations

import asyncio
import json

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


def test_p01_valid_task_frame() -> None:
    frame = {
        "protocol": 1,
        "session_id": "sess-t12-001",
        "instruction": "Design data center site IFC model.",
        "timeout_s": 21600,
        "workspace_dir": "/workspace",
    }
    ctx = validate_task_frame(frame)
    assert ctx.protocol == SUPPORTED_PROTOCOL_VERSION
    assert ctx.session_id == "sess-t12-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.workspace_dir == "/workspace"


def test_p02_unsupported_protocol_version() -> None:
    bad_frame = {
        "protocol": 2,
        "session_id": "sess-t12-002",
        "instruction": "Design site",
    }
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(bad_frame)


def test_p03_out_of_order_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut1 = router.register("req-1")
        fut2 = router.register("req-2")

        assert router.resolve({"request_id": "req-2", "result": {"v_det": 3820.0}}) is True
        assert router.resolve({"request_id": "req-1", "result": {"coverage": 0.1389}}) is True

        r1 = await fut1
        r2 = await fut2
        assert r1["result"]["coverage"] == 0.1389
        assert r2["result"]["v_det"] == 3820.0

    asyncio.run(_run())


def test_p04_exec_timeout_and_retry_limit() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_guard() -> None:
    async def _run() -> str:
        pages = {
            1: {"content": "ISO-10303-21;\nHEADER;", "truncated": True},
            401: {"content": "DATA;\nEND-ISO-10303-21;", "truncated": False},
        }

        async def _reader(_path: str, start: int, _end: int) -> dict[str, object]:
            return pages[start]

        return await read_full_file_guarded(_reader, "data_center_site.ifc", chunk_lines=400)

    full_text = asyncio.run(_run())
    assert "ISO-10303-21;" in full_text
    assert "END-ISO-10303-21;" in full_text


def test_p06_cancel_stops_requests_and_emits_done() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-pending")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversize_and_malformed_json_blocked() -> None:
    valid_bytes = encode_guarded_frame({"id": "req-9", "ok": True})
    assert json.loads(valid_bytes.decode("utf-8")) == {"id": "req-9", "ok": True}

    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"bad_float": float("nan")})

    oversize_payload = {"blob": "x" * (MAX_FRAME_BYTES + 128)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversize_payload)


def test_p08_long_command_keepalive_no_premature_disconnect() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] >= 60.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
