"""Live-wiring tests for P2-D3 (local additions, like D2's live-wiring tests).

These run the REAL ``ple.solve._discover_mcp`` (not the overlay's
``discover_mcp`` helper alone) against a ``FakeSession`` whose ``http``
is backed by a canned handler. The MCP server URL is deliberately
non-routable (``http://mcp.local/...``): if the client used raw httpx
instead of the ``session.http`` adapter, DNS would fail and discovery
would raise. A passing test therefore proves the live path routes
through ``session.http`` (mcp_allows whitelist preserved), applies
two-stage top-8 selection, and executes writes through SafeMcpExecutor
with post-write read-back. No network, no model call, no container.
"""

import asyncio
import json
import tempfile

import fake_session

fake_session.ensure_env()

from ple.mcp_client import is_mutating  # noqa: E402
from ple.solve import _discover_mcp  # noqa: E402


def _handler_with_tools(tools, store=None):
    """Canned MCP server handler for FakeSession.http.

    Answers initialize / notifications/initialized / tools/list /
    tools/call with plain JSON bodies. ``store`` backs read/write tools.
    """
    store = store if store is not None else {}

    async def handler(url, method, headers, body):
        try:
            msg = json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            msg = {}
        rpc_method = msg.get("method")
        rpc_id = msg.get("id")
        if rpc_method == "initialize":
            payload = {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "word", "version": "1"},
                },
            }
            return 200, {"Mcp-Session-Id": "live-sid-1"}, json.dumps(payload).encode()
        if rpc_method == "notifications/initialized":
            return 202, {}, b""
        if rpc_method == "tools/list":
            payload = {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"tools": tools},
            }
            return 200, {}, json.dumps(payload).encode()
        if rpc_method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "update_document":
                store[args["document_id"]] = {
                    "document_id": args["document_id"],
                    "content": args.get("content", ""),
                    "status": "saved",
                }
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "document_id": args["document_id"],
                                    "status": "saved",
                                }
                            ),
                        }
                    ]
                }
            elif name == "read_document":
                rec = store.get(
                    args.get("document_id"), {"found": False}
                )
                result = {
                    "content": [{"type": "text", "text": json.dumps(rec)}]
                }
            else:
                result = {
                    "content": [
                        {"type": "text", "text": f"ok:{name}"}
                    ]
                }
            payload = {"jsonrpc": "2.0", "id": rpc_id, "result": result}
            return 200, {}, json.dumps(payload).encode()
        payload = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32601, "message": "unknown method"},
        }
        return 200, {}, json.dumps(payload).encode()

    return handler


def _word_tools():
    tools = [
        {
            "name": f"tool_{i}",
            "description": f"General utility {i}",
            "inputSchema": {"type": "object", "properties": {}},
        }
        for i in range(18)
    ]
    tools.extend(
        [
            {
                "name": "read_document",
                "description": "Read Word docx report",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "document_id": {"type": "string"}
                    },
                    "required": ["document_id"],
                },
            },
            {
                "name": "update_document",
                "description": "Update Word docx report",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "document_id": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["document_id", "content"],
                },
            },
        ]
    )
    return tools


def test_discover_mcp_live_path_uses_session_http_and_top8():
    tmp = tempfile.TemporaryDirectory()
    session = fake_session.FakeSession(
        tmp.name,
        instruction="Update the Word docx report with electrical load results",
        mcp_servers=[{"url": "http://mcp.local/word", "name": "word"}],
        http_handler=_handler_with_tools(_word_tools()),
    )
    dispatcher, worker_defs, ro_defs, catalog_text = asyncio.run(
        _discover_mcp(session)
    )
    # Proves the session.http adapter: the URL is non-routable, so raw
    # httpx would have failed DNS; the canned handler only runs via http.
    assert len(session.http_calls) >= 2
    assert all(call[0].startswith("http://mcp.local/word") for call in session.http_calls)
    assert len(worker_defs) == 8
    top_names = [d["function"]["name"] for d in worker_defs]
    assert "mcp_word_update_document" in top_names[:3]
    assert len(ro_defs) <= 8
    assert all(not is_mutating(d["function"]["name"]) for d in ro_defs)
    assert "- mcp_word_" in catalog_text
    assert dispatcher.handles("mcp_word_read_document")
    assert dispatcher.handles("mcp_word_update_document")
    out = asyncio.run(
        dispatcher.call(
            "mcp_word_read_document", {"document_id": "missing-doc"}
        )
    )
    assert "found" in out
    assert any("[mcp:discover]" in line for line in session.logs)
    tmp.cleanup()


def test_discover_mcp_write_goes_through_safety_with_readback():
    tmp = tempfile.TemporaryDirectory()
    store = {
        "doc-9": {
            "document_id": "doc-9",
            "content": "OLD",
            "status": "saved",
        }
    }
    session = fake_session.FakeSession(
        tmp.name,
        instruction="Update the Word docx report section",
        mcp_servers=[{"url": "http://mcp.local/word", "name": "word"}],
        http_handler=_handler_with_tools(_word_tools(), store),
    )
    dispatcher, _w, _r, _c = asyncio.run(_discover_mcp(session))
    assert dispatcher.safety_executor is not None
    out = asyncio.run(
        dispatcher.call(
            "mcp_word_update_document",
            {"document_id": "doc-9", "content": "NEW_VERIFIED_TEXT"},
        )
    )
    assert "[READBACK" in out
    assert "persisted=True" in out
    assert store["doc-9"]["content"] == "NEW_VERIFIED_TEXT"
    rec = dispatcher.safety_executor.audit_log[-1]
    assert rec.ok is True
    assert rec.read_back is not None
    assert rec.read_back.persisted is True
    assert rec.read_back.read_tool == "read_document"
    tmp.cleanup()


def test_discover_mcp_failure_propagates_for_caller_degraded_mode():
    tmp = tempfile.TemporaryDirectory()

    async def failing_handler(url, method, headers, body):
        return 500, {}, b"server broke"

    session = fake_session.FakeSession(
        tmp.name,
        instruction="Update the Word docx report",
        mcp_servers=[{"url": "http://mcp.local/word", "name": "word"}],
        http_handler=failing_handler,
    )
    try:
        asyncio.run(_discover_mcp(session))
    except Exception as exc:  # noqa: BLE001 - the contract is "raises"
        assert "500" in str(exc)
    else:
        raise AssertionError("discover_mcp should have raised on HTTP 500")
    tmp.cleanup()
