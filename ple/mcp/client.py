"""MCP client, transport parsing, tool definition builders, and dispatcher.

Implements Rev 4.0 §10.1 / §10.4 MCP JSON-RPC 2.0 over HTTP + SSE transport,
pagination, session tracking (Mcp-Session-Id), redirect handling, timeout and
truncation detection, pre-send schema/target interception, and structured logging.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Sequence
from typing import Any

import httpx

DEFAULT_PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_RESULT_CHARS = 200_000
MAX_TOOL_NAME_LEN = 64

_MUTATING_TOKENS: frozenset[str] = frozenset(
    {
        "create",
        "write",
        "update",
        "delete",
        "remove",
        "set",
        "add",
        "insert",
        "append",
        "patch",
        "put",
        "post",
        "send",
        "submit",
        "publish",
        "modify",
        "edit",
        "save",
        "move",
        "rename",
        "replace",
        "upload",
        "execute",
        "run",
        "apply",
        "merge",
        "close",
        "copy",
        "approve",
        "assign",
        "comment",
        "reply",
        "forward",
        "schedule",
        "cancel",
        "archive",
        "share",
        "invite",
        "deploy",
        "purge",
        "drop",
        "clear",
        "reset",
        "fill",
        "format",
        "style",
        "import",
        "export",
    }
)

_READ_ONLY_TOKENS: frozenset[str] = frozenset(
    {
        "get",
        "list",
        "read",
        "search",
        "find",
        "query",
        "describe",
        "inspect",
        "show",
        "view",
        "fetch",
        "check",
        "status",
        "info",
        "count",
        "head",
        "stat",
        "ping",
        "help",
        "schema",
        "lookup",
        "resolve",
        "validate",
        "verify",
        "preview",
        "diff",
        "summary",
        "summarize",
    }
)

_TARGET_ARG_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "file",
        "file_path",
        "filepath",
        "filename",
        "id",
        "item_id",
        "object_id",
        "entity_id",
        "record_id",
        "document_id",
        "doc_id",
        "page_id",
        "sheet_id",
        "spreadsheet_id",
        "workbook",
        "workbook_path",
        "presentation_id",
        "slide_id",
        "issue_id",
        "ticket_id",
        "task_id",
        "event_id",
        "message_id",
        "thread_id",
        "folder_id",
        "project_id",
        "channel",
        "channel_id",
        "target",
        "destination",
        "dest",
        "output_path",
        "url",
        "uri",
        "to",
        "recipient",
        "recipients",
        "email",
        "name",
        "title",
        "key",
        "range",
        "cell",
    }
)


class McpError(Exception):
    """Error raised during MCP protocol communication or tool execution."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        recoverable: bool = False,
        unknown_state: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.recoverable = recoverable
        self.unknown_state = unknown_state


def _tokenize_identifier(text: str) -> list[str]:
    """Split camelCase, snake_case, and kebab-case identifiers into lowercase tokens."""
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    return [tok for tok in re.split(r"[^a-zA-Z0-9]+", expanded.lower()) if tok]


def sanitize_tool_name(server_name: str, tool_name: str) -> str:
    """Build a sanitized, OpenAI-compatible MCP tool identifier.

    Matches the original ``ple.mcp_client`` contract: lowercased, every
    character outside ``[a-z0-9_-]`` replaced with ``_``, truncated to
    64 characters.
    """
    raw = f"mcp_{server_name}_{tool_name}".lower()
    return re.sub(r"[^a-z0-9_-]", "_", raw)[:MAX_TOOL_NAME_LEN]


def is_mutating(tool_name: str) -> bool:
    """Return True if a tool name indicates a state-mutating operation."""
    tokens = _tokenize_identifier(tool_name)
    if not tokens:
        return False
    # Ignore leading mcp / server prefix if passed a sanitized name.
    if tokens[0] == "mcp" and len(tokens) > 2:
        tokens = tokens[2:]
    if any(tok in _MUTATING_TOKENS for tok in tokens):
        return True
    if tokens[0] in _READ_ONLY_TOKENS:
        return False
    if any(tok in _READ_ONLY_TOKENS for tok in tokens):
        return False
    return False


def _parse_sse_or_json(
    body: str | bytes, *, request_id: str | int | None = None
) -> dict[str, Any]:
    """Parse an MCP response body formatted as plain JSON or Server-Sent Events (SSE).

    Supports multi-line ``data:`` payloads, multiple SSE events (returning the last
    JSON-RPC response payload containing ``result`` or ``error``), JSON batch
    (list) replies matched by request id, and comment lines.
    Raises ``McpError`` on empty, malformed, or truncated payloads.
    """
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    stripped = text.strip()
    if not stripped:
        raise McpError("Empty MCP response body", recoverable=True)

    def _match_batch(messages: list[Any]) -> dict[str, Any]:
        dicts = [m for m in messages if isinstance(m, dict)]
        if not dicts:
            raise McpError(
                "MCP batch reply has no JSON-RPC object message",
                recoverable=False,
                unknown_state=True,
            )
        if request_id is not None:
            for msg in dicts:
                if str(msg.get("id")) == str(request_id):
                    return {str(k): v for k, v in msg.items()}
            raise McpError(
                f"MCP batch reply has no message for id {request_id}",
                recoverable=False,
                unknown_state=True,
            )
        return {str(k): v for k, v in dicts[0].items()}

    # Fast path: plain JSON object or JSON batch (list).
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise McpError(
                f"Malformed or truncated JSON in MCP response: {exc}",
                recoverable=False,
                unknown_state=True,
            ) from exc
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items()}
        if isinstance(parsed, list):
            return _match_batch(parsed)
        raise McpError("MCP JSON response must be a JSON object")

    # SSE stream path: parse event blocks separated by blank lines.
    events: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush_event() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise McpError(
                f"Malformed or truncated SSE data payload: {exc}",
                recoverable=False,
                unknown_state=True,
            ) from exc
        if isinstance(obj, dict):
            events.append(obj)
        elif isinstance(obj, list):
            events.extend(m for m in obj if isinstance(m, dict))

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line == "":
            _flush_event()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
            continue
        # Ignore event:, id:, retry: lines per SSE spec.
        if ":" in line:
            field = line.split(":", 1)[0].strip()
            if field in {"event", "id", "retry"}:
                continue

    _flush_event()

    if not events:
        raise McpError(
            "No valid JSON-RPC events found in MCP SSE response",
            recoverable=False,
            unknown_state=True,
        )

    if request_id is not None:
        for ev in events:
            if str(ev.get("id")) == str(request_id):
                return {str(k): v for k, v in ev.items()}
    # Prefer the last JSON-RPC response carrying result or error.
    for ev in reversed(events):
        if "result" in ev or "error" in ev:
            return {str(k): v for k, v in ev.items()}
    return {str(k): v for k, v in events[-1].items()}


def build_mcp_tools(
    client: McpClient,
    tools: Sequence[dict[str, Any]],
    read_only: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Build OpenAI function tool definitions and dispatch map for MCP tools.

    Matches the original ``ple.mcp_client`` contract: returns
    ``(definitions, mapping)`` where ``mapping`` is
    ``sanitized_name -> original_tool_name`` (first sanitized name wins
    on collision), and fills ``client.tools_by_name`` /
    ``client.tool_schemas`` so ``McpDispatcher(session, [client])`` can
    route calls without a separate map.
    """
    definitions: list[dict[str, Any]] = []
    mapping: dict[str, str] = {}
    schemas: dict[str, dict[str, Any]] = {}

    for tool in tools or []:
        raw_name = str(tool.get("name") or "").strip()
        if not raw_name:
            continue
        if read_only and is_mutating(raw_name):
            continue
        clean = sanitize_tool_name(client.name, raw_name)
        if clean in mapping:
            continue
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        description = str(tool.get("description") or "")
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": clean,
                    "description": description,
                    "parameters": schema,
                },
            }
        )
        mapping[clean] = raw_name
        schemas[clean] = schema

    client.tools_by_name = mapping
    client.tool_schemas = schemas
    return definitions, mapping


_FILTER_STOPWORDS: frozenset[str] = frozenset(
    """
a an and are as at be by can do for from has have how if in into is it its
of on or our the their then there these they this to use used using was
we what when where which who will with you your task file files data
should please get list all new one two
""".split()
)


def _keywords(text: str) -> set[str]:
    """Lowercased words of length >= 3, minus common stopwords (original contract)."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in _FILTER_STOPWORDS}


def filter_tools(
    tools: Sequence[dict[str, Any]],
    instruction: str,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Legacy single-stage keyword-overlap tool filter (preserved for compatibility).

    Scores each tool by how many keywords its name + description shares
    with the instruction, ordered by score descending then tool name
    ascending, so the order is deterministic. Returns the top ``limit``.
    """
    wanted = _keywords(instruction)
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for tool in tools or []:
        haystack = _keywords(
            f"{tool.get('name') or ''} {tool.get('description') or ''}"
        )
        scored.append((len(wanted & haystack), tool.get("name") or "", tool))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [tool for _, _, tool in scored[:limit]]


class SessionHttpTransport(httpx.AsyncBaseTransport):
    """Routes MCP HTTP through ``taskbridge.Session.http`` (mcp_allows whitelist).

    The original ``ple.mcp_client`` spoke through ``session.http`` so the
    evaluator's MCP-server whitelist applies to every request. A raw
    httpx transport would bypass that whitelist (and the task container's
    egress proxy), so when no explicit transport is given and the session
    offers ``.http``, the live path uses this adapter instead. Tests keep
    passing an explicit ``httpx.MockTransport`` and are unaffected.
    """

    def __init__(self, session: Any) -> None:
        self.session = session

    async def handle_async_request(
        self, request: httpx.Request
    ) -> httpx.Response:
        body = bytes(await request.aread())
        reply = await self.session.http(
            str(request.url),
            method=request.method,
            headers=dict(request.headers),
            body=body,
        )
        status = reply.get("status")
        if status is None:
            raise McpError(
                "MCP session.http returned no status",
                recoverable=True,
                unknown_state=True,
            )
        resp_headers = reply.get("headers") or {}
        resp_body = reply.get("body") or b""
        if isinstance(resp_body, str):
            resp_body = resp_body.encode("utf-8")
        return httpx.Response(
            int(status),
            headers=resp_headers,
            content=bytes(resp_body),
            request=request,
        )


class McpClient:
    """Async MCP JSON-RPC 2.0 client supporting HTTP JSON and SSE responses."""

    def __init__(
        self,
        session: Any,
        url: str,
        name: str = "apps",
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
        transport: httpx.AsyncBaseTransport | None = None,
        protocol_version: str = DEFAULT_PROTOCOL_VERSION,
    ) -> None:
        self.session = session
        self.url = url
        self.name = name
        self.timeout = timeout
        self.max_redirects = max_redirects
        self.max_result_chars = max_result_chars
        if transport is None and callable(getattr(session, "http", None)):
            # Live path: keep the original session.http transport (whitelist).
            transport = SessionHttpTransport(session)
        self.transport = transport
        self.protocol_version = protocol_version
        self.session_id: str | None = None
        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}
        self.tools_by_name: dict[str, str] = {}
        self.tool_schemas: dict[str, dict[str, Any]] = {}
        self._req_id: int = 0
        self._tools_cache: list[dict[str, Any]] = []

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _log(self, msg: str) -> None:
        log_fn = getattr(self.session, "log", None)
        if callable(log_fn):
            # session.log may be sync (test stubs) or async (taskbridge.Session).
            res = log_fn(msg)
            if inspect.isawaitable(res):
                await res

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    async def _post_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        is_notification: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not is_notification:
            payload["id"] = self._next_id()
        if params is not None:
            payload["params"] = params

        effective_timeout = self.timeout if timeout is None else timeout
        headers = self._build_headers()

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(effective_timeout),
            "follow_redirects": True,
            "max_redirects": self.max_redirects,
        }
        if self.transport is not None:
            client_kwargs["transport"] = self.transport

        try:
            async with (
                httpx.AsyncClient(**client_kwargs) as http_client,
                http_client.stream(
                    "POST",
                    self.url,
                    json=payload,
                    headers=headers,
                ) as response,
            ):
                    if 300 <= response.status_code < 400:
                        location = response.headers.get("location", "")
                        raise McpError(
                            f"MCP HTTP {response.status_code} redirect not resolved"
                            + (f" (Location: {location})" if location else ""),
                            code=response.status_code,
                            recoverable=False,
                        )
                    if response.status_code < 200 or response.status_code >= 300:
                        err_body = (await response.aread()).decode("utf-8", errors="replace")
                        raise McpError(
                            f"MCP HTTP {response.status_code} on {method}: {err_body[:300]}",
                            code=response.status_code,
                            recoverable=response.status_code >= 500,
                            unknown_state=response.status_code >= 500,
                        )

                    new_sid = response.headers.get("mcp-session-id")
                    if new_sid:
                        self.session_id = new_sid

                    if is_notification or response.status_code == 202:
                        await response.aread()
                        return {}

                    chunks: list[bytes] = []
                    total_bytes = 0
                    async for chunk in response.aiter_bytes():
                        chunks.append(chunk)
                        total_bytes += len(chunk)

                    expected_len_header = response.headers.get("content-length")
                    if expected_len_header is not None:
                        try:
                            expected_len = int(expected_len_header)
                        except ValueError:
                            expected_len = -1
                        if expected_len >= 0 and total_bytes < expected_len:
                            raise McpError(
                                f"Truncated MCP HTTP response on {method}: "
                                f"received {total_bytes} of {expected_len} bytes",
                                recoverable=False,
                                unknown_state=True,
                            )

                    raw_body = b"".join(chunks)
        except McpError:
            raise
        except httpx.TooManyRedirects as exc:
            raise McpError(
                f"MCP redirect loop/limit exceeded on {method}: {exc}",
                recoverable=False,
            ) from exc
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise McpError(
                f"MCP timeout after {effective_timeout}s on {method}: {exc}",
                recoverable=True,
                unknown_state=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise McpError(
                f"MCP transport error on {method}: {exc}",
                recoverable=True,
                unknown_state=True,
            ) from exc

        parsed = _parse_sse_or_json(raw_body, request_id=payload.get("id"))
        if "error" in parsed and parsed["error"] is not None:
            err = parsed["error"]
            if isinstance(err, dict):
                code = err.get("code")
                msg = err.get("message", str(err))
                raise McpError(
                    f"MCP JSON-RPC error ({code}) on {method}: {msg}",
                    code=code if isinstance(code, int) else None,
                )
            raise McpError(f"MCP JSON-RPC error on {method}: {err}")
        return parsed

    async def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        expect_result: bool = True,
    ) -> Any:
        """Compatibility wrapper around ``_post_rpc`` (original ``ple.mcp_client`` API).

        Sends one JSON-RPC request and returns its ``result`` (``None`` for
        notifications). Raises ``McpError`` on transport / JSON-RPC errors.
        """
        parsed = await self._post_rpc(
            method, params, is_notification=not expect_result
        )
        if not expect_result:
            return None
        if "result" not in parsed:
            raise McpError(f"{method}: reply has neither result nor error")
        return parsed["result"]

    async def initialize(self) -> dict[str, Any]:
        """Perform MCP initialize handshake and store protocol/session metadata."""
        resp = await self._post_rpc(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "ple-harness", "version": "2.3.0"},
            },
        )
        result = resp.get("result")
        if not isinstance(result, dict):
            raise McpError("MCP initialize returned invalid result payload")

        negotiated = result.get("protocolVersion")
        if isinstance(negotiated, str) and negotiated:
            self.protocol_version = negotiated
        server_info = result.get("serverInfo")
        if isinstance(server_info, dict):
            self.server_info = server_info
        capabilities = result.get("capabilities")
        if isinstance(capabilities, dict):
            self.capabilities = capabilities

        # Best-effort notifications/initialized per MCP spec.
        try:
            await self._post_rpc("notifications/initialized", is_notification=True)
        except McpError:
            pass

        await self._log(
            f"[mcp:{self.name}] initialized protocol={self.protocol_version} "
            f"session_id={self.session_id or 'none'}"
        )
        return result

    async def list_tools(self, cursor: str | None = None) -> list[dict[str, Any]]:
        """List all tools on this MCP server, following pagination cursors."""
        all_tools: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        current_cursor = cursor

        while True:
            params: dict[str, Any] = {}
            if current_cursor is not None:
                params["cursor"] = current_cursor
            resp = await self._post_rpc("tools/list", params)
            result = resp.get("result")
            if not isinstance(result, dict):
                raise McpError("MCP tools/list returned invalid result payload")
            page_tools = result.get("tools", [])
            if not isinstance(page_tools, list):
                raise McpError("MCP tools/list 'tools' field is not a list")
            for item in page_tools:
                if isinstance(item, dict):
                    all_tools.append(item)

            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if next_cursor in seen_cursors:
                raise McpError(f"MCP tools/list pagination loop detected at cursor={next_cursor!r}")
            seen_cursors.add(next_cursor)
            current_cursor = next_cursor

        self._tools_cache = all_tools
        return all_tools

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> str:
        """Invoke an MCP tool and return concatenated text output.

        Raises ``McpError`` on JSON-RPC error, ``isError=True``, unknown tool,
        non-2xx status, timeout, or truncated transport response.
        """
        resp = await self._post_rpc(
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
        )
        result = resp.get("result")
        if not isinstance(result, dict):
            raise McpError(f"MCP tools/call({tool_name}) returned invalid result payload")

        content_blocks = result.get("content", [])
        text_parts: list[str] = []
        if isinstance(content_blocks, list):
            for block in content_blocks:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        text_parts.append(str(block.get("text", "")))
                    elif "text" in block:
                        text_parts.append(str(block["text"]))
                    else:
                        text_parts.append(json.dumps(block, ensure_ascii=False))
                elif isinstance(block, str):
                    text_parts.append(block)

        combined = "\n".join(text_parts)
        if not text_parts:
            # No text content: return the whole result as JSON (original contract).
            combined = json.dumps(result, ensure_ascii=False)

        if result.get("isError") is True:
            raise McpError(
                f"MCP tool '{tool_name}' returned error: {combined or 'unknown error'}"
            )

        truncated_flag = bool(result.get("truncated") or result.get("isTruncated"))
        if len(combined) > self.max_result_chars:
            truncated_flag = True
            combined = combined[: self.max_result_chars]

        if truncated_flag:
            combined = (
                f"{combined}\n[MCP_RESULT_TRUNCATED: output was truncated; "
                "do not treat as complete without paginated re-read]"
            )

        return combined


def _has_mutation_target(args: dict[str, Any]) -> bool:
    """Return True if arguments include a non-empty string target identifier.

    Non-string values (e.g. ``123``, ``True``) do not count: the original
    contract requires the model to name its target in text.
    """
    for key, value in args.items():
        if (
            key.lower() in _TARGET_ARG_KEYS
            or any(suffix in key.lower() for suffix in ("_id", "_path", "_file", "_url", "_uri"))
        ) and isinstance(value, str) and value.strip() != "":
            return True
    return False


class McpDispatcher:
    """Routes sanitized MCP tool calls to clients with validation, safety, and logging."""

    @staticmethod
    def _normalize_tool_maps(
        tool_maps: dict[Any, Any],
    ) -> dict[str, tuple[McpClient, str, dict[str, Any]]]:
        """Accept both tool-map shapes and normalize to ``{sanitized: (client, raw, meta)}``.

        Old style (original ``ple.mcp_client``): ``{client: {sanitized: original}}``.
        New style (``ple.mcp``): ``{sanitized: (client, raw, meta)}``.
        """
        normalized: dict[str, tuple[McpClient, str, dict[str, Any]]] = {}
        for key, val in tool_maps.items():
            if isinstance(key, McpClient):
                client = key
                cache = getattr(client, "_tools_cache", None) or []
                for clean, original in (val or {}).items():
                    raw = next(
                        (t for t in cache if str(t.get("name")) == original),
                        None,
                    )
                    meta = raw if isinstance(raw, dict) else {}
                    normalized[clean] = (client, original, meta)
            else:
                normalized[key] = val
        return normalized

    def __init__(
        self,
        session: Any,
        clients: Sequence[McpClient],
        tool_maps: dict[str, tuple[McpClient, str, dict[str, Any]]] | None = None,
        *,
        safety_executor: Any | None = None,
    ) -> None:
        self.session = session
        self.clients = list(clients)
        self.safety_executor = safety_executor
        self.tool_map: dict[str, tuple[McpClient, str, dict[str, Any]]] = {}
        self.call_history: list[dict[str, Any]] = []
        # Fix6: mutating-call records {tool, target, ok} for the
        # delivery gate's MCP landing check.
        self.write_log: list[dict[str, Any]] = []

        if tool_maps is not None:
            self.tool_map.update(self._normalize_tool_maps(tool_maps))
        else:
            for client in self.clients:
                _, mapping = build_mcp_tools(client, client._tools_cache, read_only=False)
                for clean, original in mapping.items():
                    raw = next(
                        (t for t in client._tools_cache if str(t.get("name")) == original),
                        None,
                    )
                    meta = raw if isinstance(raw, dict) else {}
                    self.tool_map[clean] = (client, original, meta)

    async def _log(self, msg: str) -> None:
        log_fn = getattr(self.session, "log", None)
        if callable(log_fn):
            # session.log may be sync (test stubs) or async (taskbridge.Session).
            res = log_fn(msg)
            if inspect.isawaitable(res):
                await res

    def handles(self, name: str) -> bool:
        """Return True if this dispatcher owns the given sanitized tool name."""
        return name in self.tool_map

    async def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        """Validate, safely execute, and log an MCP tool call.

        Returns the tool output text, or a diagnostic error string on validation
        failure or ``McpError``.
        """
        call_args = dict(args) if isinstance(args, dict) else {}
        if name not in self.tool_map:
            err = f"MCP error: unknown tool '{name}'"
            await self._log(f"[mcp:dispatch] {err}")
            self.call_history.append({"tool": name, "args": call_args, "ok": False, "error": err})
            return err

        client, raw_name, tool_meta = self.tool_map[name]
        mutating = is_mutating(raw_name)
        write_target = (
            " ".join(
                v for v in call_args.values()
                if isinstance(v, str) and v.strip()
            )[:300]
            if mutating else ""
        )

        def _record_write(ok: bool) -> None:
            if mutating:
                self.write_log.append(
                    {"tool": raw_name, "target": write_target, "ok": ok})
        schema = tool_meta.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}

        # Lazy import to avoid circular dependency while reusing unified validator.
        from ple.mcp.selector import validate_tool_arguments

        validation = validate_tool_arguments(schema, call_args)
        if not validation.valid:
            err = (
                f"MCP validation error for '{name}' ({raw_name}): "
                + "; ".join(validation.errors)
            )
            await self._log(f"[mcp:dispatch] BLOCKED {err}")
            self.call_history.append({"tool": name, "args": call_args, "ok": False, "error": err})
            _record_write(False)
            return err

        if is_mutating(raw_name) and not _has_mutation_target(call_args):
            err = (
                f"MCP safety error for '{name}' ({raw_name}): mutating call requires "
                "an explicit target identifier (e.g., path, id, document_id, recipient)"
            )
            await self._log(f"[mcp:dispatch] BLOCKED {err}")
            self.call_history.append({"tool": name, "args": call_args, "ok": False, "error": err})
            _record_write(False)
            return err

        await self._log(f"[mcp:dispatch] call {name} -> {client.name}.{raw_name} args={list(call_args)}")
        try:
            if self.safety_executor is not None:
                output = str(
                    await self.safety_executor.execute(
                        client=client,
                        raw_tool_name=raw_name,
                        qualified_name=name,
                        tool_meta=tool_meta,
                        arguments=call_args,
                        dispatcher=self,
                    )
                )
            else:
                output = await client.call_tool(raw_name, call_args)
        except McpError as exc:
            err = f"MCP error in '{name}' ({raw_name}): {exc}"
            await self._log(f"[mcp:dispatch] ERROR {err}")
            self.call_history.append(
                {
                    "tool": name,
                    "raw_tool": raw_name,
                    "args": call_args,
                    "ok": False,
                    "unknown_state": exc.unknown_state,
                    "error": err,
                }
            )
            _record_write(False)
            return err

        _record_write(
            not output.startswith(("error:", "MCP error", "MCP validation",
                                   "MCP safety")))
        self.call_history.append(
            {
                "tool": name,
                "raw_tool": raw_name,
                "args": call_args,
                "ok": True,
                "output_len": len(output),
            }
        )
        return output
