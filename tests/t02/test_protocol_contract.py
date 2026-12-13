"""T2 Protocol Contract Tests P-01 through P-08 against T17 v3 ple/protocol/p01_p08_guards.py (zero mocks)."""

from __future__ import annotations

import asyncio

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
            "session_id": "sess-t02-001",
            "instruction": "Prepare solar witness test scope and schedule.",
            "timeout_s": 21600,
            "workspace_dir": "/workspace/t02",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t02-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_rejected() -> None:
    with pytest.raises(ProtocolVersionError):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-t02-002",
                "instruction": "Prepare solar witness test scope.",
            }
        )


def test_p03_out_of_order_response_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut_a = router.register("req-A")
        fut_b = router.register("req-B")

        assert router.resolve({"request_id": "req-B", "exit_code": 0, "stdout": "ok"}) is True
        assert router.resolve({"request_id": "req-A", "content": "inputs_t02.json"}) is True
        assert router.resolve({"request_id": "req-unknown"}) is False

        res_b = await fut_b
        res_a = await fut_a
        assert res_b["stdout"] == "ok"
        assert res_a["content"] == "inputs_t02.json"

    asyncio.run(_run())


def test_p04_exec_timeout_classification() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 1, "timed_out": True})


def test_p05_read_file_truncated_guard() -> None:
    chunks = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _reader(path: str, start: int, end: int) -> dict[str, object]:
        calls.append((path, start, end))
        return chunks[len(calls) - 1]

    content = asyncio.run(read_full_file_guarded(_reader, "inputs_t02.json", chunk_lines=2))
    assert content == "line1\nline2\nline3\nline4"
    assert calls == [("inputs_t02.json", 1, 2), ("inputs_t02.json", 3, 4)]


def test_p06_cancel_stops_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut_a = router.register("req-A")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut_a.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_frame_and_malformed_json_intercepted() -> None:
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame({"type": "result", "bad": float("nan")})

    oversized_payload = {"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 128)}
    with pytest.raises(ProtocolFrameError):
        encode_guarded_frame(oversized_payload)

    valid_raw = encode_guarded_frame({"type": "done", "status": "ok"})
    assert b'"status": "ok"' in valid_raw


def test_p08_long_command_keepalive_config() -> None:
    cfg = websocket_keepalive_kwargs(command_timeout_s=900.0)
    assert cfg["ping_interval"] == 20.0
    assert cfg["ping_timeout"] == 180.0
    assert cfg["max_size"] == MAX_FRAME_BYTES
