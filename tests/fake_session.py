"""Shared test scaffolding for the PLE harness.

- :func:`ensure_env` sets dummy model credentials so importing
  ``ple.config`` (which builds the OpenAI client at import time) works
  without a real key. No real key is ever read or used here.
- :class:`FakeSession` mimics the ``taskbridge.Session`` surface the
  harness uses (exec / read_file / write_file / http / log / usage /
  time_left), backed by a real temporary directory on this machine and,
  for ``http``, by an optional handler (usually real HTTP to a local
  mock MCP server).
"""

import asyncio
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_CANDIDATE = _ROOT / "harness"
# Base layout: tests/ sits next to harness/; merged layout: tests/ sits
# inside the harness root itself. Prefer harness/ when it holds serve.py.
HARNESS_DIR = _CANDIDATE if (_CANDIDATE / "serve.py").exists() else _ROOT
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))


def ensure_env():
    """Sets dummy model env vars when absent (tests never need a real key)."""
    os.environ.setdefault("MODEL_NAME", "test/dummy-model")
    os.environ.setdefault("OPENAI_API_KEY", "test-dummy-key")
    os.environ.setdefault("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")


ensure_env()


class TaskError(Exception):
    """Local stand-in for ``taskbridge.TaskError`` in tests."""


class FakeSession:
    """A local stand-in for ``taskbridge.Session``.

    Args:
        root: Working directory backing exec / read_file / write_file.
        instruction: The task text.
        mcp_servers: MCP server descriptors (``{"name", "url"}``).
        deadline_sec: Seconds until ``time_left()`` hits zero (``None``:
            no deadline).
        http_handler: Optional ``async (url, method, headers, body)``
            callable returning ``(status, headers, body_bytes)``. When
            ``None``, ``http`` performs a real ``urllib`` request (used
            with a local mock MCP server).
    """

    def __init__(self, root, instruction="test task", mcp_servers=None,
                 deadline_sec=None, http_handler=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.instruction = instruction
        self.workdir = str(self.root)
        self.mcp_servers = list(mcp_servers or [])
        self.final_message = ""
        self.logs = []
        self.usage_calls = []
        self._deadline = (
            None if deadline_sec is None
            else time.monotonic() + deadline_sec
        )
        self.http_handler = http_handler
        self.http_calls = []

    def time_left(self):
        if self._deadline is None:
            return None
        return self._deadline - time.monotonic()

    def _resolve(self, path):
        p = Path(path)
        if not p.is_absolute():
            p = self.root / p
        return p

    async def exec(self, command, timeout_sec=120):
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                ["bash", "-c", command],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            return {
                "exit_code": proc.returncode,
                "output": proc.stdout + proc.stderr,
                "truncated": False,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired:
            return {
                "exit_code": 124,
                "output": "",
                "truncated": False,
                "timed_out": True,
            }

    async def read_file(self, path):
        p = self._resolve(path)
        if not p.is_file():
            raise TaskError(f"read_file: no such file: {path}")
        data = p.read_bytes()
        if len(data) > 10 * 1024 * 1024:
            raise TaskError(f"{path} is over the 10 MB a read returns")
        return data

    async def write_file(self, path, data, append=False):
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = data.encode() if isinstance(data, str) else bytes(data)
        mode = "ab" if append else "wb"
        with open(p, mode) as f:
            f.write(raw)
        return p.stat().st_size

    async def http(self, url, method="POST", headers=None, body=b"",
                   timeout_sec=120):
        self.http_calls.append((url, method, headers, body))
        if self.http_handler is not None:
            status, resp_headers, resp_body = await self.http_handler(
                url, method, headers or {}, body
            )
            return {
                "status": status,
                "headers": resp_headers,
                "body": resp_body,
                "truncated": False,
            }
        req = urllib.request.Request(
            url, data=body or None, method=method,
            headers=headers or {},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                return {
                    "status": resp.status,
                    "headers": dict(resp.headers),
                    "body": resp.read(),
                    "truncated": False,
                }
        except urllib.error.HTTPError as exc:
            return {
                "status": exc.code,
                "headers": dict(exc.headers),
                "body": exc.read(),
                "truncated": False,
            }

    async def log(self, text):
        self.logs.append(text)

    async def usage(self, model, input_tokens=0, output_tokens=0,
                    cache_read_tokens=0):
        self.usage_calls.append(
            (model, input_tokens, output_tokens, cache_read_tokens)
        )
