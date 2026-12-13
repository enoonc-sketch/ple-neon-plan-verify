from __future__ import annotations

import asyncio
import unittest
from typing import Any

from ple.planner.budget import BudgetManager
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


class TestProtocolContract(unittest.IsolatedAsyncioTestCase):
    """Real Rev 4.0 §7.4 P-01..P-08 contract tests bound to ple.protocol.p01_p08_guards."""

    def test_p01_valid_task_frame(self) -> None:
        ctx = validate_task_frame(
            {
                "type": "task",
                "protocol": SUPPORTED_PROTOCOL_VERSION,
                "session_id": "sess-t25-v3",
                "instruction": "Prepare T25 PCW flushing & passivation plan",
                "timeout_s": 21600.0,
                "workspace_dir": ".",
            }
        )
        self.assertEqual(ctx.protocol, 1)
        self.assertEqual(ctx.session_id, "sess-t25-v3")
        self.assertEqual(ctx.timeout_s, 21600.0)
        self.assertFalse(ctx.cancelled)

    def test_p02_unsupported_protocol_version(self) -> None:
        with self.assertRaises(ProtocolVersionError):
            validate_task_frame(
                {
                    "type": "task",
                    "protocol": 2,
                    "session_id": "sess-bad",
                    "instruction": "bad",
                }
            )

    async def test_p03_out_of_order_request_routing(self) -> None:
        router = InFlightRouter()
        fut_1 = router.register("req_1")
        fut_2 = router.register("req_2")
        self.assertTrue(router.resolve({"request_id": "req_2", "result": "second"}))
        self.assertTrue(router.resolve({"request_id": "req_1", "result": "first"}))
        self.assertEqual((await fut_1)["result"], "first")
        self.assertEqual((await fut_2)["result"], "second")

    def test_p04_exec_timeout_handling(self) -> None:
        check_exec_timeout({"exit_code": 0, "timed_out": False})
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": True})

    async def test_p05_read_file_truncated_guard(self) -> None:
        chunks: list[tuple[int, int]] = []

        async def _fake_read(path: str, start: int, end: int) -> dict[str, Any]:
            chunks.append((start, end))
            if start == 1:
                return {"content": "line1\nline2", "truncated": True}
            return {"content": "line3", "truncated": False}

        full_text = await read_full_file_guarded(_fake_read, "pcw.json", chunk_lines=2)
        self.assertEqual(full_text, "line1\nline2\nline3")
        self.assertEqual(chunks, [(1, 2), (3, 4)])

    async def test_p06_cancel_graceful_done(self) -> None:
        budget = BudgetManager(21600.0)
        router = InFlightRouter()
        in_flight = router.register("req_active")

        budget.mark_cancelled()
        router.handle_cancel()

        self.assertTrue(router.cancelled)
        self.assertTrue(in_flight.cancelled())
        self.assertTrue(budget.must_enter_finalize())
        self.assertLessEqual(budget.safe_call_timeout_s(60.0, "FINALIZE"), 60.0)
        with self.assertRaises(asyncio.CancelledError):
            router.register("req_after_cancel")

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        ok_bytes = encode_guarded_frame({"type": "done", "status": "ok"})
        self.assertIn(b'"done"', ok_bytes)
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"bad_nan": float("nan")})
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"blob": "x" * (MAX_FRAME_BYTES + 10)})

    def test_p08_long_command_keepalive(self) -> None:
        kw = websocket_keepalive_kwargs(command_timeout_s=1200.0)
        self.assertEqual(kw["ping_interval"], 20.0)
        self.assertEqual(kw["ping_timeout"], 180.0)
        self.assertEqual(kw["max_size"], MAX_FRAME_BYTES)
