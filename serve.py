# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Plan-work-verify harness entrypoint (thin).

P1 merge note (2026-12-11): the entrypoint cross-checks the P-07 16 MiB
frame cap between the shared protocol guards
(``ple.protocol.p01_p08_guards.MAX_FRAME_BYTES``) and the transport
(``taskbridge.MAX_FRAME``) at import time, so the two can never drift
apart silently. The full guarded session handling from the P1 reference
implementation lives in ``ple.protocol.guarded_session`` /
``ple.protocol.guarded_bridge``.

The implementation lives in the ``ple`` package (Rev 3.0 section 5.1):
``ple.solve`` runs the planner, worker, and verifier loop per task;
``taskbridge`` (byte-identical to the official sample) speaks the serve
protocol. This file only wires them together so the kit's
``serve: ... python {src}/serve.py`` command keeps working unchanged.

P2-D4 wiring (live path):
- ``run()`` serves live WebSocket traffic through
  ``ple.protocol.guarded_session.handle_ws_session`` (P-01/P-02/P-06
  guards, P-08 keepalive) by default, and still falls back to
  ``taskbridge.run(solve)`` when ``use_guarded_ws=False``.
- Real ``ple.solve.solve`` takes one argument (a ``taskbridge.Session``),
  while ``handle_ws_session`` calls its factory as
  ``factory(ctx, ws, router, budget)``. :class:`_RoutedSession` bridges
  the two: it exposes the ``taskbridge.Session`` API (``exec`` /
  ``read_file`` / ``write_file`` / ``http`` / ``log`` / ``usage`` /
  ``cancelled`` / ``time_left``) on top of the guarded router, and the
  adapter sends the ``done`` frame when the solve returns (or an
  ``error`` frame when it raises). A 4-argument factory is passed
  through unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import itertools
import logging
import os
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, cast

import ple.protocol.guarded_session
import ple.protocol.p01_p08_guards
import taskbridge
from ple.protocol.p01_p08_guards import MAX_FRAME_BYTES  # noqa: F401 - re-exported (baseline test uses serve.MAX_FRAME_BYTES)

# P-07 cross-check: keep guard frame cap synchronized with taskbridge.MAX_FRAME (16 MiB).
assert ple.protocol.p01_p08_guards.MAX_FRAME_BYTES == taskbridge.MAX_FRAME, (
    f"Frame cap mismatch: guards={ple.protocol.p01_p08_guards.MAX_FRAME_BYTES} "
    f"vs taskbridge={taskbridge.MAX_FRAME}"
)

logger = logging.getLogger(__name__)

DEFAULT_COMMAND_TIMEOUT_S: float = float(os.environ.get("COMMAND_TIMEOUT_S", "1800.0"))
DEFAULT_HOST: str = os.environ.get("PLE_HOST", "0.0.0.0")
# Same default port semantics as taskbridge.run: $PORT or 8765.
DEFAULT_PORT: int = int(os.environ.get("PLE_PORT", os.environ.get("PORT", "8765")))

_WRITE_CHUNK = taskbridge.WRITE_CHUNK
_MAX_TIMEOUT_SEC = taskbridge.MAX_TIMEOUT_SEC
ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    getattr(
        taskbridge,
        "ALLOWED_HTTP_METHODS",
        ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"),
    )
)
MAX_HTTP_BYTES: int = int(getattr(taskbridge, "MAX_HTTP_BYTES", 8 * 1024 * 1024))


def build_live_server_kwargs(
    command_timeout_s: float = DEFAULT_COMMAND_TIMEOUT_S,
) -> dict[str, Any]:
    """Build WebSocket server kwargs enforcing P-07 frame cap and P-08 keepalive."""
    kwargs = dict(ple.protocol.guarded_session.build_ws_server_kwargs(command_timeout_s=command_timeout_s))
    # Guarantee P-07 max_size matches taskbridge.MAX_FRAME even if defaults shift.
    kwargs.setdefault("max_size", ple.protocol.p01_p08_guards.MAX_FRAME_BYTES)
    return kwargs


class _RoutedSession:
    """``taskbridge.Session``-compatible facade over a guarded WebSocket.

    The real ``ple.solve.solve(session)`` expects a ``Session`` with
    ``exec`` / ``read_file`` / ``read_result`` / ``write_file`` /
    ``http`` / ``log`` / ``usage`` / ``send`` / ``time_left`` /
    ``cancelled`` / ``final_message``. This class implements that API
    by issuing guarded ``request`` frames through the
    :class:`~ple.protocol.p01_p08_guards.InFlightRouter` (P-03 routing
    by ``request_id``) and sending every frame through
    ``send_frame_guarded`` (P-07 16 MiB cap). ``mcp_servers`` and the
    ``http`` whitelist come from the task frame metadata, exactly as
    ``taskbridge.Session`` does.
    """

    def __init__(self, ws: Any, ctx: Any, router: Any, budget: Any) -> None:
        self.ws = ws
        self._ctx = ctx
        self._router = router
        self._budget = budget
        self._ids = itertools.count(1)
        self.task = {
            "instruction": ctx.instruction,
            "session_id": ctx.session_id,
            "timeout_s": ctx.timeout_s,
        }
        self.instruction = ctx.instruction
        self.workdir = ctx.workspace_dir
        metadata = dict(getattr(ctx, "metadata", {}) or {})
        self.mcp_servers = list(metadata.get("mcp_servers") or [])
        self.limits = dict(metadata.get("limits") or {})
        self.deadline = (
            time.monotonic() + ctx.timeout_s if ctx.timeout_s and ctx.timeout_s > 0 else None
        )
        self.final_message = ""
        self.cancelled = asyncio.Event()

    def time_left(self) -> float | None:
        return None if self.deadline is None else self.deadline - time.monotonic()

    async def send(self, message: dict[str, Any]) -> None:
        await ple.protocol.guarded_session.send_frame_guarded(self.ws, message)

    async def _request(self, kind: str, **fields: Any) -> dict[str, Any]:
        rid = str(next(self._ids))
        fut: asyncio.Future[dict[str, Any]] = self._router.register(rid)
        message = {"type": kind, "id": rid, **{k: v for k, v in fields.items() if v is not None}}
        try:
            await self.send(message)
        except Exception:
            fut.cancel()
            raise
        return await fut

    async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
        result = await self._request(
            "exec",
            command=command,
            timeout_sec=max(1, min(_MAX_TIMEOUT_SEC, int(timeout_sec))),
        )
        if not result.get("ok", True):
            raise taskbridge.TaskError(result.get("error"))
        return result

    async def read_result(self, path: str) -> dict[str, Any]:
        return await self._request("read_file", path=path)

    async def read_file(self, path: str) -> bytes:
        result = await self.read_result(path)
        if not result.get("ok"):
            raise taskbridge.TaskError(result.get("error"))
        if result.get("truncated"):
            raise taskbridge.TaskError(
                f"{path} is {result.get('size')} bytes, over the 10 MB a read"
                " returns; read it in parts"
            )
        return base64.b64decode(result["content_b64"])

    async def write_file(self, path: str, data: bytes | str, append: bool = False) -> int:
        if not isinstance(data, (bytes, bytearray, str)):
            raise taskbridge.TaskError("write_file: the data is bytes or text")
        data = data.encode() if isinstance(data, str) else bytes(data)
        size = 0
        for start in range(0, max(len(data), 1), _WRITE_CHUNK):
            chunk = data[start : start + _WRITE_CHUNK]
            result = await self._request(
                "write_file",
                path=path,
                append=bool(append) or start > 0,
                content_b64=base64.b64encode(chunk).decode(),
            )
            if not result.get("ok"):
                raise taskbridge.TaskError(result.get("error"))
            size = result.get("size", size)
        return size

    async def http(
        self,
        url: str,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        body: bytes | bytearray | str = b"",
        timeout_sec: int = 120,
    ) -> dict[str, Any]:
        if not isinstance(method, str) or method.strip().upper() not in ALLOWED_HTTP_METHODS:
            raise taskbridge.TaskError(
                f"http: method {method!r} is not in allowed methods {sorted(ALLOWED_HTTP_METHODS)}"
            )
        norm_method = method.strip().upper()
        if not isinstance(body, (bytes, bytearray, str)):
            raise taskbridge.TaskError("http: body must be bytes or text")
        body_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        if len(body_bytes) > MAX_HTTP_BYTES:
            raise taskbridge.TaskError(
                f"http: body size {len(body_bytes)} exceeds MAX_HTTP_BYTES ({MAX_HTTP_BYTES})"
            )
        if not taskbridge.mcp_allows(url, self.mcp_servers):
            raise taskbridge.TaskError(f"http: {url} is not under a configured MCP server")
        result = await self._request(
            "http",
            url=url,
            method=norm_method,
            headers=headers or {},
            body_b64=base64.b64encode(body_bytes).decode(),
            timeout_sec=max(1, min(_MAX_TIMEOUT_SEC, int(timeout_sec))),
        )
        if not result.get("ok", True):
            raise taskbridge.TaskError(result.get("error"))
        return {
            "status": result.get("status"),
            "headers": result.get("headers", {}),
            "body": base64.b64decode(result.get("body_b64", "")),
            "truncated": bool(result.get("truncated", False)),
        }

    async def log(self, text: str) -> None:
        await self.send({"type": "log", "text": text[:20000]})

    async def usage(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> None:
        await self.send(
            {
                "type": "usage",
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
            }
        )


async def _watch_router_cancel(router: Any, session: _RoutedSession) -> None:
    """Mirror the router's cancel flag onto ``session.cancelled`` (P-06)."""
    try:
        while True:
            if router.cancelled:
                session.cancelled.set()
                return
            await asyncio.sleep(0.05)
    except asyncio.CancelledError:
        raise


async def _adapt_session_handler(
    ctx: Any,
    ws: Any,
    router: Any,
    budget: Any,
    solve_fn: Callable[..., Awaitable[Any]],
) -> None:
    """Run a 1-arg ``solve(session)`` inside ``handle_ws_session``.

    Sends a ``done`` frame with the solve's final message on success,
    or an ``error`` frame (plus the final message as ``done`` when one
    was set) when the solve raises, mirroring ``taskbridge._session``.
    """
    session = _RoutedSession(ws, ctx, router, budget)
    watcher = asyncio.create_task(_watch_router_cancel(router, session))
    try:
        answer = await solve_fn(session)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - report harness errors to the evaluator
        logger.exception("Guarded solve failed: %s", exc)
        if session.final_message:
            await ple.protocol.guarded_session.send_frame_guarded(
                ws, {"type": "done", "final_message": session.final_message}
            )
        else:
            await ple.protocol.guarded_session.send_frame_guarded(
                ws, {"type": "error", "error": f"{type(exc).__name__}: {exc}"}
            )
        return
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
    final = answer if isinstance(answer, str) and answer else session.final_message
    await ple.protocol.guarded_session.send_frame_guarded(
        ws, {"type": "done", "final_message": final}
    )


def make_guarded_ws_handler(
    solve_fn: Callable[..., Awaitable[Any]],
) -> Callable[[Any], Coroutine[Any, Any, Any]]:
    """Return an async WebSocket connection handler wired through ``handle_ws_session``.

    A 1-argument solve (``solve(session)``, the real ``ple.solve.solve``)
    is wrapped in the :class:`_RoutedSession` adapter; a 4-argument
    factory (``factory(ctx, ws, router, budget)``) is passed through
    unchanged. Anything else is a programming error.
    """
    params = list(inspect.signature(solve_fn).parameters.values())
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) == 1:

        async def _ws_handler_1arg(ws: Any) -> Any:
            return await ple.protocol.guarded_session.handle_ws_session(
                ws,
                lambda ctx, ws_, router, budget: _adapt_session_handler(
                    ctx, ws_, router, budget, solve_fn
                ),
            )

        return _ws_handler_1arg
    if len(positional) == 4:

        async def _ws_handler_4arg(ws: Any) -> Any:
            return await ple.protocol.guarded_session.handle_ws_session(ws, solve_fn)

        return _ws_handler_4arg
    raise TypeError(
        f"make_guarded_ws_handler expects a 1-arg solve(session) or a "
        f"4-arg factory(ctx, ws, router, budget); got {len(positional)} positional parameters"
    )


def _resolve_default_solve() -> Callable[..., Awaitable[Any]]:
    from ple.solve import solve

    return cast(Callable[..., Awaitable[Any]], solve)


def run(
    solve_fn: Callable[..., Awaitable[Any]] | None = None,
    *,
    host: str | None = None,
    port: int | None = None,
    command_timeout_s: float = DEFAULT_COMMAND_TIMEOUT_S,
    use_guarded_ws: bool = True,
) -> Any:
    """Start the PLE server on the live path.

    When ``use_guarded_ws=True`` (default), starts the guarded WebSocket
    listener using ``ple.protocol.guarded_session.handle_ws_session``
    and ``build_ws_server_kwargs(command_timeout_s=...)`` with the same
    listen host/port semantics as ``taskbridge.run`` (``0.0.0.0:$PORT``,
    default port 8765). When ``use_guarded_ws=False``, delegates
    directly to ``taskbridge.run(solve_fn)`` (the ``kit check listen``
    fallback path).
    """
    target_solve = _resolve_default_solve() if solve_fn is None else solve_fn

    if not use_guarded_ws:
        return taskbridge.run(target_solve)

    ws_handler = make_guarded_ws_handler(target_solve)
    server_kwargs = build_live_server_kwargs(command_timeout_s=command_timeout_s)

    resolved_host = host or os.environ.get("HOST", DEFAULT_HOST)
    resolved_port = port or int(os.environ.get("PORT", str(DEFAULT_PORT)))

    async def _serve_forever() -> None:
        import websockets

        logger.info(
            "Starting guarded PLE WebSocket server on %s:%d (max_size=%s, ping_timeout=%s)",
            resolved_host,
            resolved_port,
            server_kwargs.get("max_size"),
            server_kwargs.get("ping_timeout"),
        )
        async with websockets.serve(ws_handler, resolved_host, resolved_port, **server_kwargs):
            await asyncio.Future()

    return asyncio.run(_serve_forever())


if __name__ == "__main__":
    run()
