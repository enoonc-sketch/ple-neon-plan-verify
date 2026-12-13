"""Real contract tests for shared protocol guards P-01 through P-08 (zero mocks).

Test class and method names match docs/protocol_p01_p08_matrix.md verbatim.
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


class TestProtocolContract:
    """8 real protocol contract tests mapped 1-to-1 to §7.4 P-01..P-08."""

    def test_p01_valid_task_frame(self) -> None:
        frame: dict[str, Any] = {
            "type": "task",
            "session_id": "sess-t06-001",
            "protocol": 1,
            "instruction": "Prepare Pre-Application Capacity Response Report per FERC Order 792.",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
        ctx = validate_task_frame(frame)
        assert ctx.session_id == "sess-t06-001"
        assert ctx.protocol == 1
        assert ctx.timeout_s == pytest.approx(21600.0)
        assert "FERC Order 792" in ctx.instruction

    def test_p02_unsupported_protocol_version(self) -> None:
        bad_frame: dict[str, Any] = {
            "type": "task",
            "session_id": "sess-t06-002",
            "protocol": 2,
            "instruction": "Run T06",
            "timeout_s": 600.0,
        }
        with pytest.raises(ProtocolVersionError, match="Unsupported protocol version: 2"):
            validate_task_frame(bad_frame)

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
            router = InFlightRouter()
            fut_a = router.register("req-A")
            fut_b = router.register("req-B")
            assert router.resolve({"request_id": "req-B", "ok": True, "order": 2}) is True
            assert router.resolve({"request_id": "req-A", "ok": True, "order": 1}) is True
            assert router.resolve({"request_id": "req-UNKNOWN", "ok": False}) is False
            return await fut_a, await fut_b

        res_a, res_b = asyncio.run(_run())
        assert res_a["request_id"] == "req-A"
        assert res_a["order"] == 1
        assert res_b["request_id"] == "req-B"
        assert res_b["order"] == 2

    def test_p04_exec_timeout_handling(self) -> None:
        check_exec_timeout({"exit_code": 0, "timed_out": False, "stdout": "done"})

        with pytest.raises(ToolTimeoutError, match="exit_code=124"):
            check_exec_timeout({"exit_code": 124, "timed_out": True, "stderr": "killed"})

    def test_p05_read_file_truncated_guard(self) -> None:
        lines = [f"line-{i:04d}" for i in range(1, 1001)]

        async def _chunked_reader(path: str, start_line: int, end_line: int) -> dict[str, Any]:
            assert path == "der_queue.csv"
            chunk = "\n".join(lines[start_line - 1 : end_line])
            return {"content": chunk, "truncated": end_line < len(lines)}

        full_text = asyncio.run(
            read_full_file_guarded(_chunked_reader, "der_queue.csv", chunk_lines=300, max_chunks=10)
        )
        assert "line-0001" in full_text
        assert "line-1000" in full_text
        assert len(full_text.splitlines()) == 1000

    def test_p06_cancel_graceful_done(self) -> None:
        async def _run() -> tuple[bool, bool, bool]:
            router = InFlightRouter()
            fut = router.register("req-cancel-1")
            router.handle_cancel()
            cancelled_flag = fut.cancelled()
            late = router.resolve({"request_id": "req-cancel-1", "ok": True})
            return router.cancelled, cancelled_flag, late

        is_cancelled, fut_cancelled, late_ok = asyncio.run(_run())
        assert is_cancelled is True
        assert fut_cancelled is True
        assert late_ok is False

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        small = encode_guarded_frame({"type": "done", "summary": "ok"})
        assert b'"done"' in small

        oversized = {"type": "result", "blob": "X" * (MAX_FRAME_BYTES + 1024)}
        with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB limit"):
            encode_guarded_frame(oversized)

        bad_json: dict[str, Any] = {"type": "result", "bad": object()}
        with pytest.raises(ProtocolFrameError, match="Malformed JSON payload blocked locally"):
            encode_guarded_frame(bad_json)

    def test_p08_long_command_keepalive(self) -> None:
        kw = websocket_keepalive_kwargs(command_timeout_s=300.0)
        assert kw["max_size"] == MAX_FRAME_BYTES
        assert kw["ping_interval"] == 20.0
        assert kw["ping_timeout"] == pytest.approx(75.0)
