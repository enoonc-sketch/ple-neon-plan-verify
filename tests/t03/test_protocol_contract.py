"""WP-01 Protocol Contract Tests (Rev 4.0 §7.4 P-01 through P-08) against T17 v3 canonical guards — zero mocks."""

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


class TestProtocolContract:
    """Maps 1-to-1 with docs/protocol_p01_p08_matrix.md."""

    def test_p01_valid_task_frame(self) -> None:
        frame = {
            "protocol": 1,
            "session_id": "sess-t03-001",
            "instruction": "Perform 13.8 kV MV conveyance study.",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
        ctx = validate_task_frame(frame)
        assert ctx.protocol == 1
        assert ctx.session_id == "sess-t03-001"
        assert ctx.timeout_s == 21600.0
        assert ctx.cancelled is False

    def test_p02_unsupported_protocol_version(self) -> None:
        with pytest.raises(ProtocolVersionError):
            validate_task_frame({"protocol": 2, "session_id": "sess-bad", "instruction": "Run"})
        with pytest.raises(ProtocolVersionError):
            validate_task_frame({"protocol": 0, "session_id": "sess-zero", "instruction": "Run"})

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut1 = router.register("req_1")
            fut2 = router.register("req_2")
            assert router.resolve({"request_id": "req_2", "result": "second"}) is True
            assert router.resolve({"request_id": "req_1", "result": "first"}) is True
            assert (await fut1)["result"] == "first"
            assert (await fut2)["result"] == "second"

        asyncio.run(_run())

    def test_p04_exec_timeout_handling(self) -> None:
        check_exec_timeout({"exit_code": 0, "timed_out": False})
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})

    def test_p05_read_file_truncated_guard(self) -> None:
        calls: list[tuple[int, int]] = []

        async def _chunked_reader(path: str, start: int, end: int) -> dict[str, Any]:
            calls.append((start, end))
            if start == 1:
                return {"content": f"{path}:chunk1", "truncated": True}
            return {"content": f"{path}:chunk2", "truncated": False}

        content = asyncio.run(read_full_file_guarded(_chunked_reader, "inputs_t03.json", chunk_lines=100))
        assert content == "inputs_t03.json:chunk1\ninputs_t03.json:chunk2"
        assert calls == [(1, 100), (101, 200)]

    def test_p06_cancel_graceful_done(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req_inflight")
            router.handle_cancel()
            assert router.cancelled is True
            assert fut.cancelled() is True
            with pytest.raises(asyncio.CancelledError):
                router.register("req_after_cancel")

        asyncio.run(_run())

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        raw = encode_guarded_frame({"type": "done", "status": "ok"})
        assert b'"status": "ok"' in raw
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame({"type": "result", "value": float("nan")})
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame({"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 128)})

    def test_p08_long_command_keepalive(self) -> None:
        opts = websocket_keepalive_kwargs(command_timeout_s=600.0)
        assert opts["ping_interval"] == 20.0
        assert opts["ping_timeout"] >= 60.0
        assert opts["max_size"] == MAX_FRAME_BYTES
