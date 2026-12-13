"""End-to-end tests for the integrated Phase 2 `solve()` flow.

The model client is stubbed (no network, no key): a scripted fake
returns canned planner / worker / verifier replies, while the session
is the real `FakeSession` backed by a temporary directory (and, for the
MCP test, a real local mock MCP server over HTTP). These tests prove
the wiring -- JSON plan parsing and repair, the write guard, MCP
discovery through `session.http`, and the honest final message -- not
model behavior.
"""

import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import fake_session

fake_session.ensure_env()

import ple.agent as agent_mod  # noqa: E402
from ple.solve import solve  # noqa: E402
from ple.tools import run_tool  # noqa: E402
from ple.workspace import WorkspaceInspector  # noqa: E402

WORD = "MCP-TESTWORD"
MCP_TOOL = {
    "name": "secret_word",
    "description": "Returns the secret word.",
    "inputSchema": {"type": "object", "properties": {}},
}
MCP_TASK = (
    "The task's MCP server `apps` has a tool named `secret_word`. Call it, then"
    " create a file named `mcp.txt` in the current working directory (`/app`)"
    " whose entire content is the single word the tool returns. Do not create"
    " any other files. When the file exists, reply with the word done and stop."
)


class FakeMessage:
    """A stub OpenAI chat message with a working `model_dump`."""

    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []

    def model_dump(self, exclude_none=True):
        out = {"role": "assistant"}
        if self.content is not None:
            out["content"] = self.content
        if self.tool_calls:
            out["tool_calls"] = self.tool_calls
        return out


def _reply(content=None, tool_calls=None):
    """Builds a stub completion reply (content answer or tool calls)."""
    message = FakeMessage(content, tool_calls)
    finish = "tool_calls" if tool_calls else "stop"
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=None,
    )


def _tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


class FakeCompletions:
    """Scripted `chat.completions`: pops one canned reply per call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.index = 0

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.index >= len(self.script):
            raise AssertionError("model called more times than scripted")
        reply = self.script[self.index]
        self.index += 1
        return reply


class FakeClient:
    """Stub for `ple.agent.client`."""

    def __init__(self, script):
        self.chat = SimpleNamespace(completions=FakeCompletions(script))


class MockMcpHandler(BaseHTTPRequestHandler):
    """Minimal Streamable HTTP MCP server: one `secret_word` tool."""

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        batch = body if isinstance(body, list) else [body]
        answers = []
        for message in batch:
            if not isinstance(message, dict) or "id" not in message:
                continue
            method = message.get("method")
            if method == "initialize":
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "apps", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": [MCP_TOOL]}
            elif method == "tools/call":
                result = {
                    "content": [{"type": "text", "text": WORD}],
                    "isError": False,
                }
            else:
                answers.append({
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "unknown"},
                })
                continue
            answers.append(
                {"jsonrpc": "2.0", "id": message["id"], "result": result}
            )
        if not answers:
            self._reply(202, b"")
            return
        data = answers if isinstance(body, list) else answers[0]
        self._reply(
            200,
            b"event: message\ndata: " + json.dumps(data).encode() + b"\n\n",
            sse=True,
        )

    def _reply(self, code, body, sse=False):
        self.send_response(code)
        self.send_header(
            "Content-Type",
            "text/event-stream" if sse else "application/json",
        )
        self.send_header("Mcp-Session-Id", "test-session")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _plan_json(deliverables):
    return (
        "```json\n"
        + json.dumps({
            "task_id": None,
            "deliverables": deliverables,
            "method": "read the inputs, then write the deliverable",
            "assumptions": [],
            "unresolved_questions": [],
        })
        + "\n```"
    )


class TestSolve(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_client = agent_mod.client

    def tearDown(self):
        agent_mod.client = self._old_client
        self._tmp.cleanup()

    def _session(self, instruction, **kwargs):
        return fake_session.FakeSession(
            self.root, instruction=instruction, **kwargs
        )

    def test_structured_plan_end_to_end(self):
        """Planner JSON -> worker writes -> verifier PASS -> honest final."""
        (self.root / "input.txt").write_text("input data\n")
        session = self._session(
            "Write a short summary of input.txt into report.md with a"
            " section 'Findings'."
        )
        plan = _plan_json([{
            "path": "report.md",
            "format": "md",
            "required_sections": ["Findings"],
            "verification": "file exists and contains Findings",
            "source_files": ["input.txt"],
        }])
        script = [
            _reply(content=plan),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "report.md",
                 "content": "# Report\n\n## Findings\n\ninput summarized.\n"},
            )]),
            _reply(content="Delivered report.md with a Findings section."),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertEqual(
            (self.root / "report.md").read_text(),
            "# Report\n\n## Findings\n\ninput summarized.\n",
        )
        self.assertIn("- report.md: PASS", final)
        self.assertIn("Delivered report.md", final)
        self.assertIn("final check: 1/1", " ".join(session.logs))
        planner_call = agent_mod.client.chat.completions.calls[0]
        planner_text = planner_call["messages"][1]["content"]
        self.assertIn("Workspace manifest", planner_text)
        self.assertIn("```json", planner_text)

    def test_plan_repair_round(self):
        """An invalid first plan is repaired, then the run proceeds."""
        (self.root / "input.txt").write_text("input data\n")
        session = self._session("Write report.md with a 'Findings' section.")
        plan = _plan_json([{
            "path": "report.md",
            "format": "md",
            "required_sections": ["Findings"],
            "verification": "file exists and contains Findings",
            "source_files": [],
        }])
        script = [
            _reply(content="Here is my plan in words, no JSON."),
            _reply(content=plan),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "report.md",
                 "content": "# Report\n\n## Findings\n\nok.\n"},
            )]),
            _reply(content="Delivered report.md."),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertIn("- report.md: PASS", final)
        self.assertTrue((self.root / "report.md").exists())

    def test_unstructured_plan_falls_back(self):
        """No JSON after repair: free-text plan, no final check."""
        session = self._session("Write report.md.")
        script = [
            _reply(content="Plan: write report.md, then stop."),
            _reply(content="Plan: write report.md, then stop."),
            _reply(content="Done, wrote report.md."),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertEqual(final, "Done, wrote report.md.")
        self.assertNotIn("Deliverables:", final)
        self.assertIn("plan unstructured", " ".join(session.logs))

    def test_write_guard_refuses_protected_input(self):
        """write_file to a snapshot input is refused; plan paths pass."""
        (self.root / "input.txt").write_text("input data\n")
        session = self._session("test")
        inspector = WorkspaceInspector(session)
        asyncio.run(inspector.snapshot())
        guard = lambda p: inspector.guard_write(p, {"report.md"})  # noqa: E731
        refused = asyncio.run(run_tool(session, {
            "name": "write_file",
            "arguments": json.dumps(
                {"path": "input.txt", "content": "overwrite"}),
        }, guard=guard))
        self.assertIn("refusing", refused)
        self.assertEqual(
            (self.root / "input.txt").read_text(), "input data\n"
        )
        allowed = asyncio.run(run_tool(session, {
            "name": "write_file",
            "arguments": json.dumps(
                {"path": "report.md", "content": "new"}),
        }, guard=guard))
        self.assertIn("wrote", allowed)

    def test_mcp_kit_check_flow(self):
        """The kit check MCP stage, end to end over real HTTP.

        The model calls `mcp_apps_secret_word` through `session.http`
        (the kit check requires an http request), writes mcp.txt, and
        the final message reports it as passed.
        """
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcpHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            session = self._session(
                MCP_TASK,
                mcp_servers=[{
                    "name": "apps",
                    "url": f"http://127.0.0.1:{port}/mcp/",
                }],
            )
            plan = _plan_json([{
                "path": "mcp.txt",
                "format": "txt",
                "required_sections": ["MCP"],
                "verification": "file content is the secret word",
                "source_files": [],
            }])
            script = [
                _reply(content=plan),
                _reply(tool_calls=[_tool_call(
                    "c1", "mcp_apps_secret_word", {})]),
                _reply(tool_calls=[_tool_call(
                    "c2", "write_file",
                    {"path": "mcp.txt", "content": WORD},
                )]),
                _reply(content="Done. mcp.txt contains the secret word."),
                _reply(content="PASS"),
            ]
            agent_mod.client = FakeClient(script)
            final = asyncio.run(solve(session))
            self.assertEqual(
                (self.root / "mcp.txt").read_text(), WORD
            )
            http_urls = [call[0] for call in session.http_calls]
            self.assertTrue(
                all(u.startswith(f"http://127.0.0.1:{port}/mcp/")
                    for u in http_urls),
                f"all MCP traffic must go through session.http: {http_urls}",
            )
            self.assertGreaterEqual(len(http_urls), 4)  # init + ack + list + call
            self.assertIn("- mcp.txt: PASS", final)
        finally:
            server.shutdown()
            server.server_close()

    def test_mcp_discovery_failure_degrades(self):
        """A dead MCP server loses only the MCP tools, never the task."""
        session = self._session(
            "Write report.md.",
            mcp_servers=[{"name": "apps",
                          "url": "http://127.0.0.1:9/mcp/"}],
        )
        plan = _plan_json([{
            "path": "report.md",
            "format": "md",
            "required_sections": ["Findings"],
            "verification": "file exists",
            "source_files": [],
        }])
        script = [
            _reply(content=plan),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "report.md",
                 "content": "# Report\n\n## Findings\n\nok.\n"},
            )]),
            _reply(content="Delivered report.md."),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertIn("- report.md: PASS", final)
        self.assertIn("mcp discovery failed", " ".join(session.logs))


if __name__ == "__main__":
    unittest.main()
