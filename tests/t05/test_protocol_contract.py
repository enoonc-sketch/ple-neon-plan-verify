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
    def test_p01_valid_task_frame(self) -> None:
        ctx = validate_task_frame(
            {
                "session_id": "sess-t05-001",
                "protocol": 1,
                "instruction": "Prepare USACE Division 26 specifications.",
                "timeout_s": 21600.0,
                "workspace_dir": "/workspace",
            }
        )
        assert ctx.protocol == 1
        assert ctx.session_id == "sess-t05-001"
        assert ctx.timeout_s == 21600.0

    def test_p02_unsupported_protocol_version(self) -> None:
        with pytest.raises(ProtocolVersionError):
            validate_task_frame(
                {
                    "session_id": "sess-bad",
                    "protocol": 2,
                    "instruction": "test",
                }
            )

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut1 = router.register("req_1")
            fut2 = router.register("req_2")

            assert router.resolve({"request_id": "req_2", "payload": "panel_schedules"}) is True
            assert router.resolve({"request_id": "req_1", "payload": "bod_narrative"}) is True

            assert (await fut1)["payload"] == "bod_narrative"
            assert (await fut2)["payload"] == "panel_schedules"

        asyncio.run(_run())

    def test_p04_exec_timeout_handling(self) -> None:
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})
        with pytest.raises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})
        check_exec_timeout({"exit_code": 0, "timed_out": False})

    def test_p05_read_file_truncated_guard(self) -> None:
        calls: list[tuple[str, int, int]] = []

        async def _paged_reader(path: str, start: int, end: int) -> dict[str, Any]:
            calls.append((path, start, end))
            if start == 1:
                return {"content": "PART 1 GENERAL", "truncated": True}
            return {"content": "PART 2 PRODUCTS", "truncated": False}

        full_text = asyncio.run(read_full_file_guarded(_paged_reader, "26_20_00.sec", chunk_lines=400))
        assert len(calls) == 2
        assert "PART 1 GENERAL" in full_text
        assert "PART 2 PRODUCTS" in full_text

    def test_p06_cancel_graceful_done(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req_active")
            router.handle_cancel()
            assert router.cancelled is True
            assert fut.cancelled() is True
            with pytest.raises(asyncio.CancelledError):
                router.register("req_new_after_cancel")

        asyncio.run(_run())

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame({"type": "metric", "value": float("nan")})
        with pytest.raises(ProtocolFrameError):
            encode_guarded_frame({"type": "write", "data": "X" * (MAX_FRAME_BYTES + 64)})
        raw = encode_guarded_frame({"type": "done", "status": "ok"})
        assert b'"done"' in raw

    def test_p08_long_command_keepalive(self) -> None:
        kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
        assert kwargs["ping_interval"] == 20.0
        assert kwargs["ping_timeout"] >= 60.0
        assert kwargs["max_size"] == MAX_FRAME_BYTES
