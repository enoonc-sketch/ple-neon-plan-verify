# tests/test_protocol_contract.py
from __future__ import annotations

import asyncio
import unittest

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


class TestProtocolContractP01ToP08(unittest.TestCase):
    def test_p01_init(self) -> None:
        ctx = validate_task_frame({
            "protocol": 1,
            "session_id": "sess-t17-001",
            "instruction": "Verify revised shoring design",
            "timeout_s": 21600,
            "workspace_dir": "/work",
        })
        self.assertEqual(ctx.protocol, 1)
        self.assertEqual(ctx.session_id, "sess-t17-001")
        self.assertEqual(ctx.timeout_s, 21600.0)

    def test_p02_bad_protocol(self) -> None:
        with self.assertRaises(ProtocolVersionError):
            validate_task_frame({"protocol": 2, "session_id": "s1", "instruction": "x"})

    def test_p03_ooo_routing(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            f1 = router.register("req-1")
            f2 = router.register("req-2")
            self.assertTrue(router.resolve({"request_id": "req-2", "value": "second"}))
            self.assertTrue(router.resolve({"request_id": "req-1", "value": "first"}))
            self.assertEqual((await f1)["value"], "first")
            self.assertEqual((await f2)["value"], "second")

        asyncio.run(_run())

    def test_p04_exec_timeout(self) -> None:
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": False})
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 0, "timed_out": True})
        check_exec_timeout({"exit_code": 0, "timed_out": False})

    def test_p05_truncated_read(self) -> None:
        async def _fake_read(path: str, start: int, end: int) -> dict[str, object]:
            if start == 1:
                return {"content": "part1", "truncated": True}
            return {"content": "part2", "truncated": False}

        text = asyncio.run(read_full_file_guarded(_fake_read, "calc.txt", chunk_lines=10))
        self.assertEqual(text, "part1\npart2")

    def test_p06_cancel_graceful(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req-a")
            router.handle_cancel()
            self.assertTrue(router.cancelled)
            self.assertTrue(fut.cancelled())
            with self.assertRaises(asyncio.CancelledError):
                router.register("req-b")

        asyncio.run(_run())

    def test_p07_frame_guard(self) -> None:
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"val": float("nan")})
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"blob": "a" * (MAX_FRAME_BYTES + 10)})
        raw = encode_guarded_frame({"ok": True})
        self.assertIn(b"true", raw)

    def test_p08_long_cmd_keepalive(self) -> None:
        kw = websocket_keepalive_kwargs(command_timeout_s=1800.0)
        self.assertEqual(kw["ping_interval"], 20.0)
        self.assertGreaterEqual(kw["ping_timeout"], 60.0)
        self.assertEqual(kw["max_size"], MAX_FRAME_BYTES)


if __name__ == "__main__":
    unittest.main()
