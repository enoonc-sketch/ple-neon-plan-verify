"""Backward-compatible thin re-export shim for ``ple.mcp.client``.

Preserves all existing imports and signatures expected by ``tests/test_mcp_client.py``
and legacy callers after moving the MCP implementation into ``ple/mcp/``.
"""

from __future__ import annotations

from ple.mcp.client import (
    DEFAULT_PROTOCOL_VERSION as PROTOCOL_VERSION,
)
from ple.mcp.client import (
    McpClient,
    McpDispatcher,
    McpError,
    _parse_sse_or_json,
    build_mcp_tools,
    filter_tools,
    is_mutating,
    sanitize_tool_name,
)

# Original module constants (kept for import compatibility).
CLIENT_NAME = "ple-harness"
CLIENT_VERSION = "2.3.0"

__all__ = [
    "CLIENT_NAME",
    "CLIENT_VERSION",
    "McpClient",
    "McpDispatcher",
    "McpError",
    "PROTOCOL_VERSION",
    "_parse_sse_or_json",
    "build_mcp_tools",
    "filter_tools",
    "is_mutating",
    "sanitize_tool_name",
]
