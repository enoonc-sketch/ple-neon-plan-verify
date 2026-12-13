"""Protocol contract tests P-01 through P-08 (PLE Rev 4.0 §7.4).

Exercises canonical `ple.protocol.p01_p08_guards` directly with zero mocks.
"""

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


def test_p01_happy_path_valid_task_frame() -> None:
    ctx = validate_task_frame(
        {
            "protocol": 1,
            "session_id": "sess-t20-001",
            "instruction": "Validate fire model against ASTM E119",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
            "metadata": {"task": "T20"},
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t20-001"
    assert ctx.timeout_s == 21600.0
    assert ctx.metadata["task"] == "T20"


def test_p02_unsupported_protocol_version_rejected() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame(
            {
                "protocol": 2,
                "session_id": "sess-t20-bad",
                "instruction": "Should fail fast",
            }
        )


def test_p03_out_of_order_request_id_routing() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut_a = router.register("req-A")
        fut_b = router.register("req-B")
        assert router.resolve({"request_id": "req-B", "result": "B_ok"}) is True
        assert router.resolve({"request_id": "req-A", "result": "A_ok"}) is True
        assert router.resolve({"request_id": "req-unknown"}) is False
        assert (await fut_a)["result"] == "A_ok"
        assert (await fut_b)["result"] == "B_ok"

    asyncio.run(_run())


def test_p04_exec_timeout_exit_code_124_and_timed_out_flag() -> None:
    check_exec_timeout({"exit_code": 0, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": False})
    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 0, "timed_out": True})


def test_p05_read_file_truncation_paginates_to_completion() -> None:
    chunks = [
        {"content": "line1\nline2", "truncated": True},
        {"content": "line3\nline4", "truncated": True},
        {"content": "line5", "truncated": False},
    ]
    calls: list[tuple[str, int, int]] = []

    async def _fake_read(path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((path, start, end))
        return chunks[len(calls) - 1]

    full_text = asyncio.run(read_full_file_guarded(_fake_read, "data.csv", chunk_lines=2))
    assert len(calls) == 3
    assert calls[0] == ("data.csv", 1, 2)
    assert calls[1] == ("data.csv", 3, 4)
    assert calls[2] == ("data.csv", 5, 6)
    assert "line1" in full_text and "line5" in full_text


def test_p06_cancel_aborts_pending_and_blocks_new_requests() -> None:
    async def _run() -> None:
        router = InFlightRouter()
        fut = router.register("req-inflight")
        router.handle_cancel()
        assert router.cancelled is True
        assert fut.cancelled() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-after-cancel")

    asyncio.run(_run())


def test_p07_oversized_and_malformed_json_blocked_locally() -> None:
    ok_bytes = encode_guarded_frame({"type": "result", "value": 42})
    assert b"42" in ok_bytes

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"bad": float("nan")})

    oversized = {"blob": "x" * (MAX_FRAME_BYTES + 1024)}
    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB"):
        encode_guarded_frame(oversized)


def test_p08_long_command_keepalive_decoupled_from_command_timeout() -> None:
    kw_short = websocket_keepalive_kwargs(command_timeout_s=120.0)
    assert kw_short["ping_interval"] == 20.0
    assert kw_short["ping_timeout"] == 60.0
    assert kw_short["max_size"] == MAX_FRAME_BYTES

    kw_long = websocket_keepalive_kwargs(command_timeout_s=3600.0)
    assert kw_long["ping_interval"] == 20.0
    assert kw_long["ping_timeout"] == 180.0
