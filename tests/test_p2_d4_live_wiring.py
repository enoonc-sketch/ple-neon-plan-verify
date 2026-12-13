"""P2-D4 live-wiring tests (added by local verification, not from Gemini).

These tests run against the REAL modules, never the D4 stubs (which are
excluded from this copy):
- ``serve._RoutedSession`` round-trips a 1-arg ``solve(session)`` through
  the real ``handle_ws_session`` against a scripted evaluator socket
  (exec / read_file / write_file / log / usage, routed by request_id,
  done frame at the end).
- P-02 rejection and P-06 cancel through the real ``handle_ws_session``.
- ``GuardedSessionWrapper`` against the real ``FakeSession`` API
  (``exec(timeout_sec=)``, ``read_file`` -> bytes, ``write_file`` -> int),
  including the P-05 exec-chunk fallback for a file over the 10 MB
  single-read limit.
- ``ple.config`` keeps every P1/D1-D3 symbol and value.
- ``serve.run`` guarded wiring (host/port/kwargs) and the package /
  shim shadowing behaviour of ``ple.workspace``.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any

import fake_session
import pytest

import serve
import taskbridge
from ple import config
from ple.protocol.session import (
    GuardedSessionWrapper,
    TaskSessionContext,
)

fake_session.ensure_env()
FakeSession = fake_session.FakeSession


def _task_frame(session_id: str = "LIVE-1", protocol: int = 1) -> dict[str, Any]:
    return {
        "type": "task",
        "protocol": protocol,
        "session_id": session_id,
        "instruction": "live wiring check",
        "timeout_s": 300,
        "workspace_dir": ".",
    }


class _ScriptedEvaluatorWS:
    """Plays the evaluator side of the serve protocol for one solve.

    ``recv`` returns the first task frame; ``__aiter__`` answers each
    request the solve makes with a canned ``result`` frame (matched by
    ``request_id``) and ends once a ``done`` frame is sent.
    """

    def __init__(self, frame: dict[str, Any]) -> None:
        self._frame = json.dumps(frame)
        self.sent: list[dict[str, Any]] = []
        self._answered: set[str] = set()
        self.closed: tuple[int | None, str | None] | None = None

    async def recv(self) -> str:
        return self._frame

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code, reason)

    def _canned_result(self, req: dict[str, Any]) -> dict[str, Any]:
        rid = str(req["id"])
        kind = req["type"]
        if kind == "exec":
            return {
                "type": "result",
                "request_id": rid,
                "ok": True,
                "exit_code": 0,
                "output": "hi\n",
                "truncated": False,
                "timed_out": False,
            }
        if kind == "read_file":
            return {
                "type": "result",
                "request_id": rid,
                "ok": True,
                "content_b64": base64.b64encode(b"hello world").decode(),
                "size": 11,
                "truncated": False,
            }
        if kind == "write_file":
            return {
                "type": "result",
                "request_id": rid,
                "ok": True,
                "size": 5,
            }
        if kind == "http":
            return {
                "type": "result",
                "request_id": rid,
                "ok": True,
                "status": 200,
                "headers": {},
                "body_b64": base64.b64encode(b"{}").decode(),
                "truncated": False,
            }
        raise AssertionError(f"unexpected request kind {kind!r}")

    async def __aiter__(self):  # noqa: ANN202 - async generator
        if False:
            yield
        for _ in range(400):
            if any(f.get("type") == "done" for f in self.sent):
                return
            pending = next(
                (
                    f
                    for f in self.sent
                    if f.get("type") in ("exec", "read_file", "write_file", "http")
                    and str(f.get("id")) not in self._answered
                ),
                None,
            )
            if pending is not None:
                self._answered.add(str(pending["id"]))
                yield json.dumps(self._canned_result(pending))
            else:
                await asyncio.sleep(0.005)


def test_routed_session_round_trip_through_real_handle_ws_session() -> None:
    """A real 1-arg solve(session) runs end-to-end through the guarded live path."""

    async def _stub_solve(session: Any) -> str:
        res = await session.exec("echo hi", timeout_sec=5)
        assert res["exit_code"] == 0
        assert res["output"] == "hi\n"
        data = await session.read_file("inputs/a.txt")
        assert data == b"hello world"
        size = await session.write_file("output/b.txt", b"hello")
        assert size == 5
        await session.log("did work")
        await session.usage("test-model", input_tokens=10, output_tokens=5)
        assert session.instruction == "live wiring check"
        assert session.time_left() is not None and session.time_left() > 0
        return "stub done"

    ws = _ScriptedEvaluatorWS(_task_frame())
    handler = serve.make_guarded_ws_handler(_stub_solve)
    result: None = asyncio.run(handler(ws))

    assert result is None  # real handle_ws_session returns None
    done_frames = [f for f in ws.sent if f.get("type") == "done"]
    assert len(done_frames) == 1
    assert done_frames[0]["final_message"] == "stub done"
    assert not [f for f in ws.sent if f.get("type") == "error"]
    kinds = [f.get("type") for f in ws.sent]
    assert "exec" in kinds and "read_file" in kinds and "write_file" in kinds
    assert "log" in kinds and "usage" in kinds
    # Requests were routed by sequential ids.
    req_ids = [f["id"] for f in ws.sent if f.get("type") in ("exec", "read_file", "write_file")]
    assert req_ids == ["1", "2", "3"]


def test_handle_ws_session_rejects_bad_protocol_p02_live() -> None:
    """P-02 through the real loop: bad protocol -> error + close(1002), solve never runs."""
    called = False

    async def _solve(ctx: Any, ws: Any, router: Any, budget: Any) -> None:
        nonlocal called
        called = True

    ws = _ScriptedEvaluatorWS(_task_frame(protocol=99))
    handler = serve.make_guarded_ws_handler(_solve)
    asyncio.run(handler(ws))

    assert called is False
    assert ws.sent and ws.sent[0]["type"] == "error"
    assert ws.closed == (1002, "Unsupported protocol version")


def test_handle_ws_session_cancel_sends_done_p06_live() -> None:
    """P-06 through the real loop: cancel frame -> done(cancelled) + solve cancelled."""

    class _CancelWS(_ScriptedEvaluatorWS):
        async def __aiter__(self):  # noqa: ANN202 - async generator
            if False:
                yield
            await asyncio.sleep(0.05)
            yield json.dumps({"type": "cancel"})

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _slow_solve(session: Any) -> str:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    ws = _CancelWS(_task_frame())
    handler = serve.make_guarded_ws_handler(_slow_solve)
    asyncio.run(handler(ws))

    assert started.is_set()
    assert cancelled.is_set()
    done_frames = [f for f in ws.sent if f.get("type") == "done"]
    assert len(done_frames) == 1
    assert done_frames[0]["status"] == "cancelled"


def test_wrapper_against_real_fake_session_api(tmp_path: Path) -> None:
    """GuardedSessionWrapper works with the real Session API shapes."""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    raw = FakeSession(root)
    ctx = TaskSessionContext(task_id="LIVE", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx)

    res = asyncio.run(wrapper.exec_guarded("echo hi", timeout_s=30.0))
    assert res["exit_code"] == 0
    assert "hi" in res["output"]

    content = asyncio.run(wrapper.read_file_guarded("a.txt"))
    assert content == "hello"

    out = asyncio.run(wrapper.write_file_guarded("b.txt", "written"))
    assert out["ok"] is True and out["result"] == 7
    assert (root / "b.txt").read_text(encoding="utf-8") == "written"

    done = asyncio.run(wrapper.emit_done("ok"))
    assert done["type"] == "done" and done["status"] == "completed"


def test_wrapper_p05_exec_chunk_fallback_over_10mb(tmp_path: Path) -> None:
    """P-05 on the real API: a >10 MB file is read back whole via exec chunks."""
    root = tmp_path / "ws"
    root.mkdir()
    big = root / "big.bin"
    size = 11 * 1024 * 1024 + 123
    with big.open("wb") as fh:
        fh.write(b"START-MARKER")
        fh.truncate(size)
        fh.seek(size - 11)
        fh.write(b"END-MARKER!")
    assert big.stat().st_size == size

    raw = FakeSession(root)
    ctx = TaskSessionContext(task_id="LIVE-BIG", timeout_s=300.0)
    wrapper = GuardedSessionWrapper(raw, ctx)

    content = asyncio.run(wrapper.read_file_guarded("big.bin"))
    assert len(content.encode("utf-8", errors="ignore")) == size
    assert content.startswith("START-MARKER")
    assert content.endswith("END-MARKER!")


def test_config_keeps_all_pre_d4_symbols_and_values() -> None:
    """Three-way diff check, executable: no D3 symbol lost, no value changed.

    Note on import order: ``ple.config`` is imported once per process
    (by whichever test module is collected first), so ``config.MODEL``
    reflects the environment at that first import, not the current
    ``os.environ``. The env-pickup behaviour is verified separately in
    ``test_config_picks_up_model_name_at_import`` (subprocess).
    """
    assert config.MODEL == config._BOOT_CONFIG.model_name
    assert isinstance(config.MODEL, str)
    assert config.EFFORT in ("high", "max")
    assert config.WRAP_UP_SEC == 240
    assert config.MIN_WRAP_UP_SEC == 240
    assert config.WRAP_UP_FRACTION == 0.06
    assert config.wrap_up_sec(None) == 240
    assert config.WRAP_UP["content"].startswith("Time is up")
    assert config.RESULT_CHARS == 20_000
    assert config.RETRY_WAITS == (5, 15, 30, 60, 120, 240, 480)
    assert config.CUT_KEEP == 1000
    assert config.MAX_NUDGES == 3
    assert config.MAX_OUTPUT_TOKENS == 32000
    assert config.CACHE_MARK == ("claude" in config.MODEL.lower())
    assert config.PLAN_SHARE == 0.1
    assert config.WORK_SHARE == 0.65
    assert config.VERIFY_SHARE == 0.17
    assert config.FINALIZE_SHARE == 0.08
    assert config.CHECK_SHARE == 0.25
    assert config.LEDGER_FILENAME == "engineering_ledger.json"
    assert config.MIN_STEP_SEC == 120
    assert config.MAX_FIX_ROUNDS == 2
    # D4 additions are present alongside, not instead.
    assert config.ModelConfigError is not None
    assert "max" in config.VALID_REASONING_EFFORTS
    with pytest.raises(config.ModelConfigError, match="MODEL_NAME"):
        config.validate_model_config(env={}, require_model=True)
    # The client builder works from an explicit env without network calls.
    built = config.build_async_openai_client(
        env={
            "MODEL_NAME": "gemini/gemini-3.5-flash-lite",
            "OPENAI_API_KEY": "test-only-dummy-value",
            "OPENAI_BASE_URL": "http://127.0.0.1:9/v1",
        }
    )
    assert built is not None


def test_config_picks_up_model_name_at_import() -> None:
    """MODEL_NAME present at import time becomes config.MODEL (subprocess).

    Proves the lazy-MODEL change end to end: the old code raised a bare
    KeyError here when MODEL_NAME was unset, and read the value only at
    import time when it was set.
    """
    import subprocess

    root = Path(__file__).resolve().parent.parent
    code = (
        "from ple import config; "
        "print(config.MODEL); "
        "print(config.RETRY_WAITS); "
        "print(config.client is not None)"
    )
    env = dict(os.environ)
    env["MODEL_NAME"] = "env-model"
    env["OPENAI_API_KEY"] = "test-only-dummy-value"
    env["OPENAI_BASE_URL"] = "http://127.0.0.1:9/v1"
    env.pop("RETRY_WAITS", None)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(root),
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == "env-model"
    assert lines[1] == "(5.0, 15.0, 30.0, 60.0, 120.0, 240.0, 480.0)"
    assert lines[2] == "True"


def test_serve_run_guarded_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run(use_guarded_ws=True)`` serves via websockets with guard kwargs on 0.0.0.0:$PORT."""

    class _StopTest(Exception):
        pass

    class _FakeServer:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args
            self.kwargs = kwargs

        async def __aenter__(self) -> _FakeServer:
            raise _StopTest("stop here")

        async def __aexit__(self, *exc: Any) -> bool:
            return False

    calls: list[dict[str, Any]] = []

    def _fake_serve(*args: Any, **kwargs: Any) -> _FakeServer:
        calls.append({"args": args, "kwargs": kwargs})
        return _FakeServer(*args, **kwargs)

    fake_ws_module = type(sys)("websockets")
    fake_ws_module.serve = _fake_serve  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "websockets", fake_ws_module)
    monkeypatch.delenv("PORT", raising=False)

    async def _dummy_solve(session: Any) -> str:
        return "ok"

    with pytest.raises(_StopTest):
        serve.run(_dummy_solve, use_guarded_ws=True)

    assert len(calls) == 1
    args, kwargs = calls[0]["args"], calls[0]["kwargs"]
    assert args[1] == "0.0.0.0"
    assert args[2] == 8765  # taskbridge default port, not the D4 draft's 8080
    assert kwargs["max_size"] == taskbridge.MAX_FRAME
    # P-08 keepalive is capped at 180s by the canonical guard (decoupled
    # from the command timeout), with pings every 20s.
    assert kwargs["ping_timeout"] == 180.0
    assert kwargs["ping_interval"] == 20.0
    assert callable(args[0])  # the guarded ws handler


def test_workspace_package_shadowing_keeps_legacy_imports() -> None:
    """``import ple.workspace`` resolves to the package; old imports still work."""
    import ple.workspace as ws_pkg

    assert ws_pkg.__file__ is not None and ws_pkg.__file__.endswith("__init__.py")
    from ple.workspace import WorkspaceInspector, kind_of

    params = list(inspect.signature(WorkspaceInspector.__init__).parameters)
    assert params == ["self", "session"]  # canonical session-based inspector
    assert kind_of("x.xlsx") == "table"
    assert kind_of("x.ifc") == "cad"
    assert kind_of("x.png") == "drawing"
    assert kind_of("x.unknown") == "other"
    assert ws_pkg.LocalWorkspaceInspector is not None
