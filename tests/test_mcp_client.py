"""Tests for ple.mcp_client (WP2-2).

A local mock MCP server (``http.server`` on a thread, 127.0.0.1, an
ephemeral port) stands in for a task MCP server. It answers
``initialize`` / ``tools/list`` (with one page of pagination) /
``tools/call`` in SSE ``event: message`` form, like FastMCP, plus a
pure-JSON variant and a batch-list variant. ``FakeSession.http`` with
no handler performs real ``urllib`` requests against it, so the client
is exercised end to end. No real key is ever read: ``fake_session``
sets dummy model credentials.
"""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fake_session

fake_session.ensure_env()

from ple.mcp_client import (  # noqa: E402
    McpClient,
    McpDispatcher,
    McpError,
    build_mcp_tools,
    filter_tools,
    is_mutating,
    sanitize_tool_name,
)

WORD = "MOCK-SECRET-7F3A"

TOOLS_PAGE1 = [
    {"name": "get_word", "description": "Returns the secret word.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "search_docs",
     "description": "Search project documents by keyword.",
     "inputSchema": {"type": "object",
                     "properties": {"query": {"type": "string"}},
                     "required": ["query"]}},
]
TOOLS_PAGE2 = [
    {"name": "create_record",
     "description": "Create a record in the project register.",
     "inputSchema": {"type": "object",
                     "properties": {"title": {"type": "string"}},
                     "required": ["title"]}},
    {"name": "fail_tool", "description": "Always fails.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "echo_multi", "description": "Returns two text blocks.",
     "inputSchema": {"type": "object", "properties": {}}},
]
ALL_TOOLS = TOOLS_PAGE1 + TOOLS_PAGE2


def _answer(message):
    """One JSON-RPC reply (or None for a notification)."""
    if "id" not in message:
        return None
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion",
                                               "2025-06-18"),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "apps", "version": "1"}}
    elif method == "tools/list":
        if params.get("cursor") == "page2":
            result = {"tools": TOOLS_PAGE2}
        else:
            result = {"tools": TOOLS_PAGE1, "nextCursor": "page2"}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "get_word":
            result = {"content": [{"type": "text", "text": WORD}],
                      "isError": False}
        elif name == "search_docs":
            result = {"content": [{"type": "text",
                                   "text": f"found docs for: {args.get('query')}"}],
                      "isError": False}
        elif name == "create_record":
            result = {"content": [{"type": "text",
                                   "text": f"created: {args.get('title')}"}],
                      "isError": False}
        elif name == "fail_tool":
            result = {"content": [{"type": "text", "text": "boom"}],
                      "isError": True}
        elif name == "echo_multi":
            result = {"content": [{"type": "text", "text": "first"},
                                  {"type": "text", "text": "second"}],
                      "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": -32602, "message": "unknown tool"}}
    else:
        return {"jsonrpc": "2.0", "id": message["id"],
                "error": {"code": -32601, "message": "unknown method"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


class MockMcpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[bytes] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        MockMcpHandler.seen_headers.append(dict(self.headers))
        MockMcpHandler.seen_bodies.append(raw)
        if self.path == "/mcp-500/":
            return self._reply(500, b"server broke",
                               "application/json")
        body = json.loads(raw or b"{}")
        batch = body if isinstance(body, list) else [body]
        answers = [a for a in (_answer(m) for m in batch) if a is not None]
        if not answers:
            return self._reply(202, b"", "application/json")
        data = answers if isinstance(body, list) else answers[0]
        if self.path == "/mcp-json/":
            self._reply(200, json.dumps(data).encode(), "application/json")
        elif self.path == "/mcp-batch/":
            payload = b"event: message\ndata: " + json.dumps(answers).encode() + b"\n\n"
            self._reply(200, payload, "text/event-stream")
        else:  # /mcp/ : SSE, as FastMCP answers
            payload = b"event: message\ndata: " + json.dumps(data).encode() + b"\n\n"
            self._reply(200, payload, "text/event-stream")

    def _reply(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Mcp-Session-Id", "mock-session-1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class McpClientTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcpHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        MockMcpHandler.seen_headers.clear()
        MockMcpHandler.seen_bodies.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.session = fake_session.FakeSession(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def url(self, path="/mcp/"):
        return f"http://127.0.0.1:{self.port}{path}"

    async def _client(self, path="/mcp/"):
        client = McpClient(self.session, self.url(path))
        await client.initialize()
        return client

    async def test_initialize_stores_session_id_and_protocol_version(self):
        client = McpClient(self.session, self.url())
        result = await client.initialize()
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(client.session_id, "mock-session-1")
        self.assertEqual(client.protocol_version, "2025-06-18")
        init_body = json.loads(MockMcpHandler.seen_bodies[0])
        self.assertEqual(init_body["params"]["clientInfo"]["name"],
                         "ple-harness")
        self.assertEqual(init_body["params"]["protocolVersion"],
                         "2025-06-18")

    async def test_initialize_pure_json_variant(self):
        client = await self._client("/mcp-json/")
        self.assertEqual(client.session_id, "mock-session-1")
        self.assertEqual(client.protocol_version, "2025-06-18")

    async def test_requests_carry_session_id_and_protocol_version(self):
        client = await self._client()
        await client.list_tools()
        # urllib capitalizes header names on the wire; HTTP header
        # names are case-insensitive, so look them up that way.
        lowered = {k.lower(): v
                   for k, v in MockMcpHandler.seen_headers[-1].items()}
        self.assertEqual(lowered.get("mcp-session-id"), "mock-session-1")
        self.assertEqual(lowered.get("mcp-protocol-version"), "2025-06-18")
        self.assertEqual(
            lowered.get("accept"), "application/json, text/event-stream")

    async def test_list_tools_follows_cursor(self):
        client = await self._client()
        tools = await client.list_tools()
        self.assertEqual([t["name"] for t in tools],
                         [t["name"] for t in ALL_TOOLS])

    async def test_call_tool_returns_text(self):
        client = await self._client()
        self.assertEqual(await client.call_tool("get_word", {}), WORD)

    async def test_call_tool_joins_multiple_text_blocks(self):
        client = await self._client()
        self.assertEqual(await client.call_tool("echo_multi", {}),
                         "first\nsecond")

    async def test_call_tool_is_error_raises(self):
        client = await self._client()
        with self.assertRaises(McpError):
            await client.call_tool("fail_tool", {})

    async def test_unknown_method_raises_mcp_error(self):
        client = await self._client()
        with self.assertRaises(McpError):
            await client._rpc("bogus/method")

    async def test_unknown_tool_raises_mcp_error(self):
        client = await self._client()
        with self.assertRaises(McpError):
            await client.call_tool("no_such_tool", {})

    async def test_non_2xx_raises_mcp_error(self):
        client = McpClient(self.session, self.url("/mcp-500/"))
        with self.assertRaises(McpError):
            await client.initialize()

    async def test_batch_list_reply_matched_by_id(self):
        client = await self._client("/mcp-batch/")
        self.assertEqual(await client.call_tool("get_word", {}), WORD)

    async def test_dispatcher_flow(self):
        client = await self._client()
        tools = await client.list_tools()
        definitions, mapping = build_mcp_tools(client, tools)
        dispatcher = McpDispatcher(self.session, [client])
        clean_search = sanitize_tool_name("apps", "search_docs")
        self.assertTrue(dispatcher.handles(clean_search))
        self.assertEqual(
            await dispatcher.call(clean_search, {"query": "cable"}),
            "found docs for: cable")
        self.assertTrue(any("search_docs" in line
                            for line in self.session.logs))

    async def test_dispatcher_missing_required_argument(self):
        client = await self._client()
        tools = await client.list_tools()
        _, mapping = build_mcp_tools(client, tools)
        dispatcher = McpDispatcher(self.session, [client])
        clean = sanitize_tool_name("apps", "search_docs")
        result = await dispatcher.call(clean, {})
        self.assertIn("error", result)
        self.assertIn("query", result)

    async def test_dispatcher_mutating_guard_blocks_empty_target(self):
        client = await self._client()
        tools = await client.list_tools()
        build_mcp_tools(client, tools)
        dispatcher = McpDispatcher(self.session, [client])
        clean = sanitize_tool_name("apps", "create_record")
        self.assertIn("error", await dispatcher.call(clean, {"title": ""}))
        self.assertIn("error", await dispatcher.call(clean, {"title": 123}))
        self.assertEqual(
            await dispatcher.call(clean, {"title": "R-1"}), "created: R-1")

    async def test_dispatcher_unknown_tool(self):
        client = await self._client()
        dispatcher = McpDispatcher(self.session, [client])
        self.assertFalse(dispatcher.handles("mcp_apps_nope"))
        self.assertIn("error",
                      await dispatcher.call("mcp_apps_nope", {}))

    async def test_dispatcher_with_explicit_tool_maps(self):
        client = await self._client()
        tools = await client.list_tools()
        _, mapping = build_mcp_tools(client, tools)
        plain = McpClient(self.session, self.url())
        plain.tools_by_name = {}
        dispatcher = McpDispatcher(self.session, [plain],
                                   tool_maps={plain: mapping})
        clean = sanitize_tool_name("apps", "get_word")
        self.assertTrue(dispatcher.handles(clean))
        self.assertEqual(await dispatcher.call(clean, {}), WORD)

    async def test_dispatcher_mcp_error_becomes_error_string(self):
        client = await self._client()
        tools = await client.list_tools()
        build_mcp_tools(client, tools)
        dispatcher = McpDispatcher(self.session, [client])
        clean = sanitize_tool_name("apps", "fail_tool")
        result = await dispatcher.call(clean, {})
        self.assertIn("error", result)


class PureFunctionTest(unittest.TestCase):
    def test_sanitize_tool_name(self):
        self.assertEqual(sanitize_tool_name("apps", "secret_word"),
                         "mcp_apps_secret_word")
        self.assertEqual(sanitize_tool_name("My Server", "Get.Doc!"),
                         "mcp_my_server_get_doc_")
        long_name = sanitize_tool_name("apps", "x" * 100)
        self.assertEqual(len(long_name), 64)
        self.assertTrue(long_name.startswith("mcp_apps_"))

    def test_is_mutating(self):
        for name in ("create_record", "update_file", "delete_row",
                     "send_email", "set_value", "write_report",
                     "move_item", "copy_doc", "remove_tag",
                     "append_line", "insert_row", "publish_page"):
            self.assertTrue(is_mutating(name), name)
        for name in ("get_word", "search_docs", "read_file", "list_items"):
            self.assertFalse(is_mutating(name), name)

    def test_build_mcp_tools_definitions_and_mapping(self):
        session = fake_session.FakeSession(tempfile.mkdtemp())
        client = McpClient(session, "http://127.0.0.1:9/mcp/")
        definitions, mapping = build_mcp_tools(client, ALL_TOOLS)
        self.assertEqual(len(definitions), len(ALL_TOOLS))
        self.assertEqual(mapping["mcp_apps_search_docs"], "search_docs")
        search = next(d for d in definitions
                      if d["function"]["name"] == "mcp_apps_search_docs")
        self.assertEqual(search["function"]["parameters"]["required"],
                         ["query"])
        self.assertEqual(client.tools_by_name, mapping)
        self.assertIn("mcp_apps_search_docs", client.tool_schemas)

    def test_build_mcp_tools_read_only_drops_mutating(self):
        session = fake_session.FakeSession(tempfile.mkdtemp())
        client = McpClient(session, "http://127.0.0.1:9/mcp/")
        definitions, mapping = build_mcp_tools(client, ALL_TOOLS,
                                               read_only=True)
        names = [d["function"]["name"] for d in definitions]
        self.assertNotIn("mcp_apps_create_record", names)
        self.assertNotIn("mcp_apps_create_record", mapping)
        self.assertIn("mcp_apps_get_word", names)

    def test_build_mcp_tools_missing_input_schema_defaults(self):
        session = fake_session.FakeSession(tempfile.mkdtemp())
        client = McpClient(session, "http://127.0.0.1:9/mcp/")
        definitions, _ = build_mcp_tools(client, [{"name": "bare"}])
        self.assertEqual(definitions[0]["function"]["parameters"],
                         {"type": "object", "properties": {}})

    def test_filter_tools_ranks_by_keyword_overlap(self):
        ranked = filter_tools(ALL_TOOLS,
                              "search the project documents for keywords")
        self.assertEqual(ranked[0]["name"], "search_docs")
        self.assertEqual(len(ranked), len(ALL_TOOLS))

    def test_filter_tools_deterministic_ties_and_limit(self):
        tools = [
            {"name": "b_tool", "description": "cable schedule"},
            {"name": "a_tool", "description": "cable schedule"},
            {"name": "c_tool", "description": "nothing relevant here"},
        ]
        ranked = filter_tools(tools, "cable schedule", limit=2)
        self.assertEqual([t["name"] for t in ranked], ["a_tool", "b_tool"])


if __name__ == "__main__":
    unittest.main()
