from __future__ import annotations

import asyncio
import json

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


def test_p01_normal_task_first_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t10-001",
            "instruction": "Compare spread footing vs aggregate pier for 6 buildings.",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t10-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol_closes_session() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "invalid protocol",
            }
        )


def test_p03_out_of_order_results_routed_by_id() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        f1 = router.register("req-1")
        f2 = router.register("req-2")
        assert router.resolve({"request_id": "req-2", "exit_code": 0}) is True
        assert router.resolve({"request_id": "req-1", "content": "ok"}) is True
        r1 = await f1
        r2 = await f2
        assert r1["content"] == "ok"
        assert r2["exit_code"] == 0

    asyncio.run(_run())


def test_p04_exec_timeout_retry_then_replan() -> None:
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})
    check_exec_timeout({"exit_code": 0, "timed_out": False})


def test_p05_read_file_truncated_guard() -> None:
    pages = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _fake_reader(path: str, start: int, end: int) -> dict[str, object]:
        calls.append((path, start, end))
        return pages[len(calls) - 1]

    full = asyncio.run(read_full_file_guarded(_fake_reader, "geotech_log.csv", chunk_lines=2))
    assert full == "line1\nline2\nline3\nline4"
    assert len(calls) == 2


def test_p06_cancel_stops_requests_and_sends_done() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        pending = router.register("req-active")
        router.handle_cancel()
        assert router.cancelled is True
        assert pending.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_and_malformed_frames_blocked() -> None:
    raw = encode_guarded_frame({"type": "done", "ok": True})
    assert json.loads(raw.decode("utf-8"))["ok"] is True

    with pytest.raises(ProtocolFrameError, match="16 MiB"):
        encode_guarded_frame({"type": "write_file", "content": "A" * (MAX_FRAME_BYTES + 64)})

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"type": "result", "value": float("nan")})


def test_p08_long_command_keepalive_config() -> None:
    kw = websocket_keepalive_kwargs(command_timeout_s=1800.0)
    assert kw["ping_interval"] == 20.0
    assert kw["ping_timeout"] == 180.0
    assert kw["max_size"] == MAX_FRAME_BYTES
