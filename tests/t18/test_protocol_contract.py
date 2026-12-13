"""Real Protocol Contract Tests (P-01 through P-08) against canonical ple.protocol.p01_p08_guards."""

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


class TestProtocolContract(unittest.TestCase):
    def test_p01_valid_task_frame(self) -> None:
        ctx = validate_task_frame(
            {"protocol": 1, "session_id": "sess-01", "instruction": "Solve T18", "timeout_s": 21600.0}
        )
        self.assertEqual(ctx.session_id, "sess-01")
        self.assertEqual(ctx.protocol, 1)
        self.assertFalse(ctx.cancelled)

    def test_p02_unsupported_protocol_version(self) -> None:
        with self.assertRaises(ProtocolVersionError):
            validate_task_frame({"protocol": 2, "session_id": "sess-02", "instruction": "Solve T18"})

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut1 = router.register("req_1")
            fut2 = router.register("req_2")
            self.assertTrue(router.resolve({"request_id": "req_2", "payload": "file_b"}))
            self.assertTrue(router.resolve({"request_id": "req_1", "payload": "out_a"}))
            res1 = await fut1
            res2 = await fut2
            self.assertEqual(res1["payload"], "out_a")
            self.assertEqual(res2["payload"], "file_b")

        asyncio.run(_run())

    def test_p04_exec_timeout_handling(self) -> None:
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124})
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"timed_out": True, "exit_code": -1})
        check_exec_timeout({"exit_code": 0, "timed_out": False})

    def test_p05_read_file_truncated_guard(self) -> None:
        async def _run() -> None:
            calls: list[tuple[int, int]] = []

            async def _fake_read(path: str, start: int, end: int) -> dict[str, Any]:
                calls.append((start, end))
                if len(calls) == 1:
                    return {"content": f"{path}:chunk1", "truncated": True}
                return {"content": f"{path}:chunk2", "truncated": False}

            full = await read_full_file_guarded(_fake_read, "spillway_t18.json", chunk_lines=100)
            self.assertEqual(len(calls), 2)
            self.assertIn("chunk1", full)
            self.assertIn("chunk2", full)

        asyncio.run(_run())

    def test_p06_cancel_graceful_done(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req_active")
            router.handle_cancel()
            self.assertTrue(router.cancelled)
            self.assertTrue(fut.cancelled())
            with self.assertRaises(asyncio.CancelledError):
                router.register("req_after_cancel")

        asyncio.run(_run())

    def test_p07_oversized_frame_and_bad_json(self) -> None:
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"val": float("nan")})
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"data": "A" * (MAX_FRAME_BYTES + 1024)})
        ok_bytes = encode_guarded_frame({"type": "done", "status": "ok"})
        self.assertLessEqual(len(ok_bytes), MAX_FRAME_BYTES)

    def test_p08_long_command_keepalive(self) -> None:
        kw = websocket_keepalive_kwargs(command_timeout_s=600.0)
        self.assertEqual(kw["ping_interval"], 20.0)
        self.assertGreaterEqual(kw["ping_timeout"], 60.0)
        self.assertEqual(kw["max_size"], MAX_FRAME_BYTES)


if __name__ == "__main__":
    unittest.main()
