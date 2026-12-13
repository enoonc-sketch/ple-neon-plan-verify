"""Session lifecycle wrapper around taskbridge.Session (M1, Rev 4.0 §21.2).

Manages:
- TaskContext lifecycle: monotonic deadline, cancel flag/signal, usage
  accounting, and wrap-up window enforcement.
- Guarded wrappers around an existing ``taskbridge.Session`` instance without
  modifying ``taskbridge.py`` (byte-untouched).
- Loop-level protocol guard enforcement:
  - P-04: exec timeout (``exit_code == 124`` or ``timed_out=True``) -> bounded
    retry then ``ExecReplanRequired`` (never infinite retries).
  - P-05: ``read_file`` truncation (``truncated=True``) -> segmented re-read
    until full content is reconstructed (never treats truncated output as full).
  - P-06: cancel received -> immediately blocks new tool/model requests and
    allows emitting a concise ``done`` frame within the wrap-up window.
  - P-08: long-running command keepalive configuration using
    ``websocket_keepalive_kwargs(command_timeout_s)``.

P2-D4 local-verification repairs (the D4 draft was written against an
imagined Session API; this file targets the real one):
- ``exec`` is called with ``timeout_sec=`` (real ``Session.exec`` keyword),
  not ``timeout=``.
- ``read_file`` is called with no offset/limit first. A real
  ``taskbridge.Session`` returns ``bytes`` for a full read and raises
  ``TaskError`` (``"... over the 10 MB a read returns; read it in
  parts"``) for an oversize file; a dict-style session returns
  ``{"content", "truncated", "eof"}`` and supports segmented re-reads
  via ``read_file(path, offset=, limit=)``. Both shapes are handled:
  bytes are decoded, dicts follow the segmented path, and a truncation
  ``TaskError`` falls back to chunked ``dd`` + ``base64`` reads through
  ``exec`` (bounded by ``max_read_segments``).
- ``emit_done`` prefers ``send_done`` when the wrapped session offers
  it, falls back to ``send`` (real ``Session.send``), and otherwise
  records the payload only.
"""

from __future__ import annotations

import asyncio
import base64
import shlex
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


class SessionLifecycleError(RuntimeError):
    """Base error for session lifecycle violations."""


class SessionCancelledError(SessionLifecycleError):
    """Raised when a new request is attempted after cancellation."""


class SessionWrapupError(SessionLifecycleError):
    """Raised when a new non-final request is attempted during wrap-up."""


class ExecReplanRequired(SessionLifecycleError):
    """Raised after bounded retries on P-04 exec timeout to force replanning."""

    def __init__(self, command: str, attempts: int, last_result: Mapping[str, Any]) -> None:
        self.command = command
        self.attempts = attempts
        self.last_result = dict(last_result)
        super().__init__(
            f"Exec timed out after {attempts} bounded attempt(s); replan required: {command!r}"
        )


class TruncatedReadError(SessionLifecycleError):
    """Raised when segmented re-reading cannot assemble a complete file."""


# Bytes per chunk for the exec-based fallback read (P-05 on the real
# Session API, which raises instead of returning truncated content).
_EXEC_CHUNK_BYTES = 1024 * 1024


def _is_truncation_error(exc: BaseException) -> bool:
    """True when an exception reports a read truncated by the 10 MB limit."""
    msg = str(exc).lower()
    return "truncat" in msg or "10 mb" in msg or "read it in parts" in msg


@dataclass
class UsageTracker:
    """Tracks token and tool usage across a single task session."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    exec_calls: int = 0
    read_calls: int = 0
    write_calls: int = 0

    def add_llm_usage(
        self,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int | None = None,
    ) -> None:
        self.llm_calls += 1
        self.prompt_tokens += max(0, prompt_tokens)
        self.completion_tokens += max(0, completion_tokens)
        if total_tokens is not None:
            self.total_tokens += max(0, total_tokens)
        else:
            self.total_tokens += max(0, prompt_tokens) + max(0, completion_tokens)

    def record_tool_call(self, kind: str = "other") -> None:
        self.tool_calls += 1
        if kind == "exec":
            self.exec_calls += 1
        elif kind == "read":
            self.read_calls += 1
        elif kind == "write":
            self.write_calls += 1

    def to_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "exec_calls": self.exec_calls,
            "read_calls": self.read_calls,
            "write_calls": self.write_calls,
        }


@dataclass
class TaskSessionContext:
    """TaskContext lifecycle state: deadline, cancel flag, usage, wrap-up."""

    task_id: str
    timeout_s: float = 1800.0
    wrapup_window_s: float = 30.0
    cancel_window_s: float = 10.0
    clock: Callable[[], float] = time.monotonic
    started_at: float = field(init=False)
    deadline: float = field(init=False)
    cancelled: bool = False
    cancel_reason: str | None = None
    cancelled_at: float | None = None
    wrapping_up: bool = False
    wrapup_reason: str | None = None
    done_sent: bool = False
    usage: UsageTracker = field(default_factory=UsageTracker)
    _cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if self.wrapup_window_s < 0:
            raise ValueError("wrapup_window_s must be >= 0")
        if self.cancel_window_s <= 0:
            raise ValueError("cancel_window_s must be > 0")
        self.started_at = self.clock()
        self.deadline = self.started_at + self.timeout_s

    def elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.started_at)

    def remaining_s(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def is_expired(self) -> bool:
        return self.clock() >= self.deadline

    def in_wrapup_window(self) -> bool:
        return self.wrapping_up or self.remaining_s() <= self.wrapup_window_s

    def request_cancel(self, reason: str = "client_cancel") -> None:
        if not self.cancelled:
            self.cancelled = True
            self.cancel_reason = reason
            self.cancelled_at = self.clock()
            self._cancel_event.set()

    def enter_wrapup(self, reason: str = "deadline_approaching") -> None:
        if not self.wrapping_up:
            self.wrapping_up = True
            self.wrapup_reason = reason

    def can_start_new_request(self) -> bool:
        return not self.cancelled and not self.wrapping_up and not self.is_expired()

    def ensure_can_start_request(self) -> None:
        if self.cancelled:
            raise SessionCancelledError(
                f"Task {self.task_id} cancelled ({self.cancel_reason}); no new requests allowed"
            )
        if self.wrapping_up or self.is_expired():
            raise SessionWrapupError(
                f"Task {self.task_id} is in wrap-up/expired state; no new requests allowed"
            )

    def cancel_window_remaining_s(self) -> float:
        if not self.cancelled or self.cancelled_at is None:
            return self.cancel_window_s
        return max(0.0, (self.cancelled_at + self.cancel_window_s) - self.clock())

    def build_done_payload(
        self,
        summary: str,
        *,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Build a concise ``done`` message payload for normal or cancelled finish."""
        resolved_status = status
        if resolved_status is None:
            resolved_status = "cancelled" if self.cancelled else "completed"
        concise_summary = summary.strip()
        if len(concise_summary) > 1000:
            concise_summary = concise_summary[:997] + "..."
        return {
            "type": "done",
            "task_id": self.task_id,
            "status": resolved_status,
            "summary": concise_summary,
            "elapsed_s": round(self.elapsed_s(), 3),
            "usage": self.usage.to_dict(),
        }


def is_exec_timed_out(result: Mapping[str, Any]) -> bool:
    """Detect P-04 exec timeout via exit_code=124 or timed_out=True."""
    if bool(result.get("timed_out", False)):
        return True
    exit_code = result.get("exit_code")
    return exit_code == 124


class GuardedSessionWrapper:
    """Wraps a ``taskbridge.Session`` without modifying ``taskbridge.py``.

    Enforces P-04 (bounded exec timeout retry -> replan), P-05 (segmented
    re-read on truncated ``read_file``), P-06 (cancel stops new requests and
    emits concise ``done``), and P-08 (long command timeout / keepalive).
    """

    def __init__(
        self,
        raw_session: Any,
        context: TaskSessionContext,
        *,
        max_exec_retries: int = 1,
        default_read_chunk_bytes: int = 65536,
        max_read_segments: int = 128,
    ) -> None:
        if max_exec_retries < 0:
            raise ValueError("max_exec_retries must be >= 0")
        if default_read_chunk_bytes <= 0:
            raise ValueError("default_read_chunk_bytes must be > 0")
        if max_read_segments <= 0:
            raise ValueError("max_read_segments must be > 0")
        self._raw = raw_session
        self.context = context
        self.max_exec_retries = max_exec_retries
        self.default_read_chunk_bytes = default_read_chunk_bytes
        self.max_read_segments = max_read_segments

    @property
    def raw_session(self) -> Any:
        return self._raw

    async def exec_guarded(
        self,
        command: str,
        *,
        timeout_s: float | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """Execute a command with P-04 bounded retry on timeout.

        If ``exit_code == 124`` or ``timed_out == True`` persists past the
        bounded retry limit, raises ``ExecReplanRequired`` so the agent loop
        replans instead of retrying infinitely.
        """
        self.context.ensure_can_start_request()
        retries = self.max_exec_retries if max_retries is None else max_retries
        if retries < 0:
            raise ValueError("max_retries must be >= 0")

        effective_timeout = timeout_s
        if effective_timeout is None:
            effective_timeout = max(1.0, self.context.remaining_s())
        else:
            effective_timeout = min(effective_timeout, max(1.0, self.context.remaining_s()))

        last_result: dict[str, Any] = {}
        total_attempts = 1 + retries
        for attempt in range(1, total_attempts + 1):
            self.context.ensure_can_start_request()
            self.context.usage.record_tool_call("exec")
            result = await self._raw.exec(command, timeout_sec=effective_timeout)
            last_result = dict(result)
            if not is_exec_timed_out(last_result):
                return last_result
            if attempt >= total_attempts:
                raise ExecReplanRequired(command, attempt, last_result)

        raise ExecReplanRequired(command, total_attempts, last_result)

    async def read_file_guarded(
        self,
        path: str,
        *,
        chunk_bytes: int | None = None,
    ) -> str:
        """Read a file with P-05 segmented re-read when truncated.

        Never returns truncated content as if it were the complete file.
        Three session shapes are supported:
        - real ``taskbridge.Session``: ``read_file(path)`` returns bytes;
          an oversize file raises a truncation ``TaskError``, which falls
          back to chunked ``dd`` + ``base64`` reads through ``exec``.
        - dict-style sessions: ``read_file(path)`` returns
          ``{"content", "truncated", "eof"}`` and supports segmented
          re-reads via ``read_file(path, offset=, limit=)``.
        """
        self.context.ensure_can_start_request()
        step = self.default_read_chunk_bytes if chunk_bytes is None else chunk_bytes

        self.context.usage.record_tool_call("read")
        try:
            first = await self._raw.read_file(path)
        except Exception as exc:
            if _is_truncation_error(exc):
                return await self._read_file_via_exec(path)
            raise
        if isinstance(first, (bytes, bytearray)):
            return bytes(first).decode("utf-8", errors="replace")
        if not isinstance(first, Mapping):
            raise TruncatedReadError(
                f"read_file of {path!r} returned an unsupported shape: {type(first).__name__}"
            )
        if not bool(first.get("truncated", False)):
            return str(first.get("content", ""))

        # Truncated response: re-read in segments from offset 0 until complete.
        segments: list[str] = []
        offset = 0
        for _ in range(self.max_read_segments):
            self.context.ensure_can_start_request()
            self.context.usage.record_tool_call("read")
            chunk_resp = await self._raw.read_file(path, offset=offset, limit=step)
            piece = str(chunk_resp.get("content", ""))
            segments.append(piece)
            truncated = bool(chunk_resp.get("truncated", False))
            eof = bool(chunk_resp.get("eof", not truncated))
            if not truncated and eof:
                return "".join(segments)
            if not piece:
                raise TruncatedReadError(
                    f"Segmented read of {path!r} stalled at offset {offset} while still truncated"
                )
            offset += len(piece.encode("utf-8"))

        raise TruncatedReadError(
            f"Segmented read of {path!r} exceeded max_read_segments={self.max_read_segments}"
        )

    async def _read_file_via_exec(self, path: str) -> str:
        """P-05 fallback for the real Session API: read in 1 MiB base64 chunks.

        Used only when ``read_file`` raises a truncation error (file over
        the 10 MB single-read limit). Each chunk is verified (nonzero
        exit, no ``truncated`` flag) before decoding; a stalled or
        truncated chunk raises ``TruncatedReadError`` instead of
        returning partial content.
        """
        quoted = shlex.quote(path)
        pieces: list[bytes] = []
        for segment in range(self.max_read_segments):
            self.context.ensure_can_start_request()
            self.context.usage.record_tool_call("read")
            cmd = (
                f"dd if={quoted} bs={_EXEC_CHUNK_BYTES} skip={segment} "
                f"count=1 status=none 2>/dev/null | base64 -w0"
            )
            result = await self._raw.exec(cmd, timeout_sec=60)
            if not isinstance(result, Mapping):
                raise TruncatedReadError(
                    f"Chunked exec read of {path!r} returned an unsupported result shape"
                )
            if result.get("timed_out") or result.get("exit_code") not in (0, None):
                raise TruncatedReadError(
                    f"Chunked exec read of {path!r} failed at segment {segment}: {dict(result)}"
                )
            if result.get("truncated"):
                raise TruncatedReadError(
                    f"Chunked exec read of {path!r} returned truncated output at segment {segment}"
                )
            raw = base64.b64decode(str(result.get("output", "")).strip())
            if segment == 0 and not raw:
                raise TruncatedReadError(
                    f"Chunked exec read of {path!r} returned no data for the first segment"
                )
            pieces.append(raw)
            if len(raw) < _EXEC_CHUNK_BYTES:
                return b"".join(pieces).decode("utf-8", errors="replace")

        raise TruncatedReadError(
            f"Chunked exec read of {path!r} exceeded max_read_segments={self.max_read_segments}"
        )

    async def write_file_guarded(self, path: str, content: str) -> dict[str, Any]:
        """Write a file through the wrapped session while enforcing lifecycle checks."""
        self.context.ensure_can_start_request()
        self.context.usage.record_tool_call("write")
        res = await self._raw.write_file(path, content)
        return dict(res) if isinstance(res, Mapping) else {"ok": True, "result": res}

    async def emit_done(
        self,
        summary: str,
        *,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Emit a concise ``done`` payload (permitted during cancel/wrap-up)."""
        if self.context.done_sent:
            return self.context.build_done_payload(summary, status=status)
        if self.context.cancelled and self.context.cancel_window_remaining_s() <= 0.0:
            raise SessionCancelledError(
                f"Cancel wrap-up window ({self.context.cancel_window_s}s) expired before done"
            )
        payload = self.context.build_done_payload(summary, status=status)
        if hasattr(self._raw, "send_done"):
            await self._raw.send_done(payload)
        elif hasattr(self._raw, "send"):
            # Real taskbridge.Session: send the done frame over the socket.
            await self._raw.send(payload)
        self.context.done_sent = True
        return payload
