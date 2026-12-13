from __future__ import annotations

import asyncio
import unittest
from typing import Any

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


class TestProtocolP01ToP08(unittest.TestCase):
    """Rev 4.0 §7.4 P-01 至 P-08 协议合同测试（直接调用 T17 原字节模块，无 Mock）。"""

    def test_p01_valid_task_first_frame(self) -> None:
        frame = {
            "type": "task",
            "protocol": 1,
            "session_id": "sess-t19-001",
            "instruction": "Route clash-free MEP services and write solution.py",
            "workspace_dir": "/app",
            "timeout_s": 21600.0,
            "metadata": {"task": "data-hall-mep-routing"},
        }
        ctx = validate_task_frame(frame)
        self.assertEqual(ctx.protocol, 1)
        self.assertEqual(ctx.session_id, "sess-t19-001")
        self.assertEqual(ctx.workspace_dir, "/app")
        self.assertEqual(ctx.timeout_s, 21600.0)

    def test_p02_unsupported_protocol_version_rejected(self) -> None:
        bad_frame = {
            "type": "task",
            "protocol": 2,
            "session_id": "sess-bad",
            "instruction": "x",
            "workspace_dir": "/app",
        }
        with self.assertRaises(ProtocolVersionError):
            validate_task_frame(bad_frame)

    def test_p03_out_of_order_request_id_routing(self) -> None:
        async def _run() -> tuple[dict[str, Any], dict[str, Any], bool]:
            router = InFlightRouter()
            f1 = router.register("req-001")
            f2 = router.register("req-002")
            self.assertTrue(router.resolve({"request_id": "req-002", "ok": 2}))
            self.assertTrue(router.resolve({"request_id": "req-001", "ok": 1}))
            unmatched = router.resolve({"request_id": "req-999", "ok": 0})
            return await f1, await f2, unmatched

        r1, r2, unmatched = asyncio.run(_run())
        self.assertFalse(unmatched)
        self.assertEqual(r1["ok"], 1)
        self.assertEqual(r2["ok"], 2)

    def test_p04_exec_timeout_exit_code_124_and_flag(self) -> None:
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})
        check_exec_timeout({"exit_code": 0, "timed_out": False})

    def test_p05_read_file_truncated_detection(self) -> None:
        chunks = [
            {"content": "line1\nline2", "truncated": True},
            {"content": "line3\nline4", "truncated": False},
        ]
        calls: list[tuple[str, int, int]] = []

        async def _fake_read(path: str, start: int, end: int) -> dict[str, Any]:
            idx = len(calls)
            calls.append((path, start, end))
            return chunks[idx]

        full_text = asyncio.run(
            read_full_file_guarded(_fake_read, "hall_spec.json", chunk_lines=2)
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ("hall_spec.json", 1, 2))
        self.assertEqual(calls[1], ("hall_spec.json", 3, 4))
        self.assertEqual(full_text, "line1\nline2\nline3\nline4")

    def test_p06_cancel_stops_new_requests(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req-001")
            router.handle_cancel()
            self.assertTrue(router.cancelled)
            self.assertTrue(fut.cancelled())
            with self.assertRaises(asyncio.CancelledError):
                router.register("req-002")

        asyncio.run(_run())

    def test_p07_oversized_and_malformed_frames_blocked_locally(self) -> None:
        ok_raw = encode_guarded_frame({"type": "done", "final_message": "ok"})
        self.assertIn(b'"done"', ok_raw)

        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"type": "log", "val": float("nan")})

        oversized = {"type": "write_file", "data": "A" * (MAX_FRAME_BYTES + 10)}
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame(oversized)

    def test_p08_long_command_keepalive_policy(self) -> None:
        kwargs = websocket_keepalive_kwargs(600.0)
        self.assertEqual(kwargs["ping_interval"], 20.0)
        self.assertEqual(kwargs["ping_timeout"], 150.0)
        self.assertEqual(kwargs["max_size"], MAX_FRAME_BYTES)


if __name__ == "__main__":
    unittest.main()
