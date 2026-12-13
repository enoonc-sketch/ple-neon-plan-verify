"""Real protocol contract tests (P-01 through P-08) against T17 v3 ple.protocol.p01_p08_guards."""

from __future__ import annotations

import asyncio
import math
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
    """Maps 1-to-1 with docs/protocol_p01_p08_matrix.md (P-01 through P-08)."""

    def test_p01_valid_task_frame(self) -> None:
        ctx = validate_task_frame(
            {
                "protocol": 1,
                "session_id": "sess-t08",
                "instruction": "Determine Oak Ridge backfeed date.",
                "timeout_s": 21600.0,
                "workspace_dir": "/work",
            }
        )
        assert ctx.protocol == 1
        assert ctx.session_id == "sess-t08"
        assert ctx.workspace_dir == "/work"
        assert ctx.cancelled is False

    def test_p02_unsupported_protocol_version(self) -> None:
        with pytest.raises(ProtocolVersionError):
            validate_task_frame(
                {
                    "protocol": 2,
                    "session_id": "sess-bad",
                    "instruction": "Invalid version.",
                }
            )

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            f1 = router.register("req_1")
            f2 = router.register("req_2")
            assert router.resolve({"request_id": "req_2", "content": "B"}) is True
            assert router.resolve({"request_id": "req_1", "content": "A"}) is True
            assert (await f1)["content"] == "A"
            assert (await f2)["content"] == "B"

        asyncio.run(_run())

    def test_p04_exec_timeout_handling(self) -> None:
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})
        check_exec_timeout({"exit_code": 0, "timed_out": False})

    def test_p05_read_file_truncated_guard(self) -> None:
        async def _fake_read(_path: str, start: int, _end: int) -> dict[str, Any]:
            if start == 1:
                return {"content": "Baseline ETA: 2026-04-20", "truncated": True}
            return {"content": "Latest OEM Email (2026-04-04): ETA 2026-05-04", "truncated": False}

        full = asyncio.run(read_full_file_guarded(_fake_read, "emails.txt", chunk_lines=100))
        assert "2026-04-20" in full
        assert "2026-05-04" in full

    def test_p06_cancel_graceful_done(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            in_flight = router.register("req_1")
            router.handle_cancel()
            assert router.cancelled is True
            assert in_flight.cancelled() is True
            with pytest.raises(asyncio.CancelledError):
                router.register("req_after_cancel")

        asyncio.run(_run())

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        oversize = {"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 1024)}
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame(oversize)
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame({"bad_float": math.nan})

    def test_p08_long_command_keepalive(self) -> None:
        kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
        assert kwargs["ping_interval"] == 20.0
        assert kwargs["ping_timeout"] >= 60.0
        assert kwargs["max_size"] == MAX_FRAME_BYTES
