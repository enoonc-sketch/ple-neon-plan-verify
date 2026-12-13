"""Merge-wiring tests: serve.py / taskbridge.py wired to the shared protocol guards.

These are merge tests, not segment tests: they prove the merged entrypoint
imports the guards (P-07 frame-cap cross-check in serve.py) and that the P1
reference guarded session handler (ple.protocol.guarded_session) actually
rejects a bad protocol version. Counted separately from the 565 segment
tests + 314 base regression tests.
"""

import asyncio
import json
import unittest

import fake_session

fake_session.ensure_env()

import serve  # noqa: E402
import taskbridge  # noqa: E402
from ple.protocol import guarded_bridge, guarded_session  # noqa: E402
from ple.protocol.p01_p08_guards import MAX_FRAME_BYTES  # noqa: E402


class FakeWS:
    """Minimal stand-in for a websockets connection."""

    def __init__(self, first_frame):
        self._first = first_frame
        self.sent = []
        self.closed = None

    async def recv(self):
        return self._first

    async def send(self, data):
        self.sent.append(data)

    async def close(self, code=None, reason=None):
        self.closed = (code, reason)

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def _frame(protocol):
    return json.dumps(
        {
            "type": "task",
            "protocol": protocol,
            "session_id": "wiring-test",
            "instruction": "do it",
        }
    )


class TestGuardedWiring(unittest.TestCase):
    def test_frame_cap_agrees(self):
        # serve.py asserts this at import time; re-check explicitly.
        self.assertEqual(MAX_FRAME_BYTES, taskbridge.MAX_FRAME)
        self.assertEqual(serve.MAX_FRAME_BYTES, taskbridge.MAX_FRAME)

    def test_guarded_modules_exist(self):
        self.assertTrue(hasattr(guarded_session, "handle_ws_session"))
        self.assertTrue(hasattr(guarded_session, "send_frame_guarded"))
        self.assertTrue(hasattr(guarded_session, "build_ws_server_kwargs"))
        self.assertTrue(hasattr(guarded_bridge, "GuardedTaskBridge"))

    def test_protocol_version_rejected(self):
        calls = []

        async def factory(ctx, ws, router, budget):
            calls.append(ctx)

        ws = FakeWS(_frame(2))
        asyncio.run(guarded_session.handle_ws_session(ws, factory))
        self.assertEqual(calls, [])
        self.assertEqual(ws.closed[0], 1002)
        self.assertTrue(any('"error"' in s for s in ws.sent))

    def test_protocol_version_accepted(self):
        async def factory(ctx, ws, router, budget):
            return None

        ws = FakeWS(_frame(1))
        asyncio.run(guarded_session.handle_ws_session(ws, factory))
        self.assertIsNone(ws.closed)
        self.assertFalse(any('"error"' in s for s in ws.sent))


if __name__ == "__main__":
    unittest.main()
