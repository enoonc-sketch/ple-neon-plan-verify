"""Real protocol contract tests for Rev 4.0 §7.4 (P-01 to P-08), zero mocks."""

from __future__ import annotations

import asyncio
from typing import Any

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


class TestProtocolContract:
    """Protocol contract suite mapped 1-to-1 with docs/protocol_p01_p08_matrix.md."""

    def test_p01_valid_task_frame(self) -> None:
        frame: dict[str, Any] = {
            "type": "task",
            "protocol": SUPPORTED_PROTOCOL_VERSION,
            "session_id": "sess-t09-001",
            "instruction": "Calculate and verify LV cable schedule for underground duct bank.",
            "timeout_s": 21600.0,
        }
        ctx = validate_task_frame(frame)
        assert ctx.protocol == 1
        assert ctx.session_id == "sess-t09-001"
        assert "LV cable schedule" in ctx.instruction
        assert ctx.timeout_s == 21600.0

    def test_p02_unsupported_protocol_version(self) -> None:
        for bad_version in (0, 2, "1"):
            frame: dict[str, Any] = {
                "type": "task",
                "protocol": bad_version,
                "session_id": "sess-t09-bad",
                "instruction": "Verify LV cable sizing.",
            }
            with pytest.raises(ProtocolVersionError):
                validate_task_frame(frame)

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _scenario() -> None:
            router = InFlightRouter()
            fut1 = router.register("req_1")
            fut2 = router.register("req_2")

            assert router.resolve({"request_id": "req_2", "status": "ok", "seq": 2}) is True
            assert router.resolve({"request_id": "req_1", "status": "ok", "seq": 1}) is True
            assert router.resolve({"request_id": "req_unknown", "status": "ok"}) is False

            res1 = await fut1
            res2 = await fut2
            assert res1["request_id"] == "req_1"
            assert res1["seq"] == 1
            assert res2["request_id"] == "req_2"
            assert res2["seq"] == 2

        asyncio.run(_scenario())

    def test_p04_exec_timeout_handling(self) -> None:
        check_exec_timeout({"exit_code": 0, "timed_out": False})

        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})

        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})

    def test_p05_read_file_truncated_guard(self) -> None:
        chunks = [
            "line1\nline2\nline3",
            "line4\nline5\nline6",
            "line7\nline8",
        ]
        calls: list[tuple[str, int, int]] = []

        async def _real_chunked_reader(path: str, start_line: int, end_line: int) -> dict[str, Any]:
            calls.append((path, start_line, end_line))
            idx = len(calls) - 1
            return {
                "content": chunks[idx],
                "truncated": idx < len(chunks) - 1,
            }

        full_text = asyncio.run(
            read_full_file_guarded(_real_chunked_reader, "lv_cable_schedule.csv", chunk_lines=3)
        )
        assert full_text == "\n".join(chunks)
        assert calls == [
            ("lv_cable_schedule.csv", 1, 3),
            ("lv_cable_schedule.csv", 4, 6),
            ("lv_cable_schedule.csv", 7, 9),
        ]

    def test_p06_cancel_graceful_done(self) -> None:
        async def _scenario() -> None:
            router = InFlightRouter()
            pending = router.register("req_active")
            router.handle_cancel()
            assert router.cancelled is True
            assert pending.cancelled() is True

            with pytest.raises(asyncio.CancelledError):
                router.register("req_after_cancel")

        asyncio.run(_scenario())

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        valid_bytes = encode_guarded_frame({"type": "done", "status": "ok"})
        assert b'"done"' in valid_bytes

        oversized_payload: dict[str, Any] = {
            "type": "result",
            "blob": "X" * (MAX_FRAME_BYTES + 1024),
        }
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame(oversized_payload)

        nan_payload: dict[str, Any] = {"type": "result", "value": float("nan")}
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame(nan_payload)

    def test_p08_long_command_keepalive(self) -> None:
        kwargs = websocket_keepalive_kwargs(command_timeout_s=1800.0)
        assert kwargs["max_size"] == MAX_FRAME_BYTES
        assert kwargs["ping_interval"] == 20.0
        assert kwargs["ping_timeout"] == 180.0
        assert kwargs["ping_timeout"] < 1800.0
