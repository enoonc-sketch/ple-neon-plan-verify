# ple/protocol/p01_p08_guards.py
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

MAX_FRAME_BYTES = 16 * 1024 * 1024  # 16 MiB (Rev 4.0 §7.4 P-07)
SUPPORTED_PROTOCOL_VERSION = 1


class ProtocolVersionError(RuntimeError):
    """Raised on P-02: unsupported protocol version."""


class ProtocolFrameError(ValueError):
    """Raised on P-07: oversized frame or invalid JSON before transmit."""


class ToolTimeoutError(TimeoutError):
    """Raised on P-04: exec exit_code=124 or timed_out=True."""


@dataclass
class TaskContext:
    session_id: str
    protocol: int
    instruction: str
    timeout_s: float
    workspace_dir: str
    cancelled: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


def validate_task_frame(frame: dict[str, Any]) -> TaskContext:
    """P-01 / P-02: Validate initial task frame and enforce protocol == 1.

    Accepts the official evaluator frame (``kit/protocol.py`` ``task_message``):
    ``{"type": "task", "protocol": 1, "session": ..., "instruction": ...,
    "workdir": ..., "limits": {"agent_timeout_sec": ...}, "mcp_servers":
    [...]}``. Older in-repo frames used ``session_id`` / ``workspace_dir`` /
    ``timeout_s`` instead; those spellings are still accepted so the P1/P2
    protocol tests keep passing. A frame that is not a task frame, or that
    lacks an instruction or a session id, raises :class:`ProtocolFrameError`,
    never a bare ``KeyError`` (an uncaught ``KeyError`` closes the socket
    with 1011, which is what kit check's smoke stage hit on 2026-12-11).
    """
    if not isinstance(frame, dict):
        raise ProtocolFrameError("task frame must be a JSON object")
    if frame.get("type") not in (None, "task"):
        raise ProtocolFrameError(
            f"expected a task message first, got type {frame.get('type')!r}"
        )
    version = frame.get("protocol")
    if version != SUPPORTED_PROTOCOL_VERSION:
        raise ProtocolVersionError(
            f"Unsupported protocol version: {version!r} (expected {SUPPORTED_PROTOCOL_VERSION})"
        )
    instruction = frame.get("instruction")
    if not isinstance(instruction, str) or not instruction:
        raise ProtocolFrameError("task frame has no instruction")
    session = frame.get("session", frame.get("session_id"))
    if not isinstance(session, str) or not session:
        raise ProtocolFrameError("task frame has no session id")
    _limits = frame.get("limits")
    limits: dict[str, Any] = _limits if isinstance(_limits, dict) else {}
    timeout_raw = frame.get("timeout_s")
    if timeout_raw is None:
        timeout_raw = limits.get("agent_timeout_sec")
    if timeout_raw is None:
        timeout_raw = 21600.0
    try:
        timeout_s = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ProtocolFrameError(
            f"task frame timeout is not a number: {timeout_raw!r}"
        ) from exc
    workdir = frame.get("workdir", frame.get("workspace_dir", "."))
    metadata = frame.get("metadata", {})
    return TaskContext(
        session_id=str(session),
        protocol=int(version),
        instruction=instruction,
        timeout_s=timeout_s,
        workspace_dir=str(workdir),
        metadata=dict(metadata) if isinstance(metadata, dict) else {},
    )


def encode_guarded_frame(payload: dict[str, Any]) -> bytes:
    """P-07: Validate strict JSON serialization and <= 16 MiB frame limit locally."""
    try:
        raw = json.dumps(payload, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolFrameError(f"Malformed JSON payload blocked locally: {exc}") from exc
    if len(raw) > MAX_FRAME_BYTES:
        raise ProtocolFrameError(
            f"Outbound frame {len(raw)} bytes exceeds 16 MiB limit ({MAX_FRAME_BYTES})"
        )
    return raw


class InFlightRouter:
    """P-03 / P-06: Route out-of-order responses strictly by request_id and honor cancel."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._cancelled = False

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def register(self, request_id: str) -> asyncio.Future[dict[str, Any]]:
        if self._cancelled:
            raise asyncio.CancelledError("Session cancelled; no new requests allowed (P-06)")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[request_id] = fut
        return fut

    def resolve(self, frame: dict[str, Any]) -> bool:
        # Official protocol (kit/protocol.py): result frames carry the
        # request id in "id" (the same field the request used, and the
        # field taskbridge matches on). Older in-repo frames used
        # "request_id"; accept both so the P1/P2 router tests keep
        # passing. Reading only "request_id" deadlocked the first live
        # tool call: the relay's result {"type": "result", "id": "1"}
        # never matched, so snapshot()'s find exec awaited forever and
        # kit check's smoke stage timed out after 597 s on 2026-12-11.
        raw = frame.get("id")
        if raw is None:
            raw = frame.get("request_id", "")
        if raw is None or raw == "":
            return False
        req_id = str(raw)
        fut = self._pending.pop(req_id, None)
        if fut is None or fut.done():
            return False
        fut.set_result(frame)
        return True

    def handle_cancel(self) -> None:
        self._cancelled = True
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()


def check_exec_timeout(result: dict[str, Any]) -> None:
    """P-04: Detect exec timeout via exit_code=124 or timed_out=True."""
    if result.get("timed_out") is True or result.get("exit_code") == 124:
        raise ToolTimeoutError(
            f"Command timed out (exit_code={result.get('exit_code')}, timed_out={result.get('timed_out')})"
        )


async def read_full_file_guarded(
    read_fn: Callable[[str, int, int], Awaitable[dict[str, Any]]],
    path: str,
    chunk_lines: int = 400,
    max_chunks: int = 50,
) -> str:
    """P-05: Never treat truncated=True as complete; paginate deterministically."""
    parts: list[str] = []
    start = 1
    for _ in range(max_chunks):
        resp = await read_fn(path, start, start + chunk_lines - 1)
        parts.append(str(resp.get("content", "")))
        if not resp.get("truncated", False):
            return "\n".join(parts)
        start += chunk_lines
    raise RuntimeError(f"File {path} exceeded max_chunks={max_chunks}; switch to Python parser")


def websocket_keepalive_kwargs(command_timeout_s: float) -> dict[str, Any]:
    """P-08: Decouple WebSocket ping keepalive from long-running command timeout."""
    return {
        "ping_interval": 20.0,
        "ping_timeout": max(60.0, min(command_timeout_s * 0.25, 180.0)),
        "max_size": MAX_FRAME_BYTES,
    }
