"""Reproducible D3 dry-run simulation + 500KB catalog benchmark + 24-pair Precision@N.

Runs purely in-memory with httpx.MockTransport:
- Zero real evals, zero containers, zero LLM calls, zero real MCP servers.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ple.mcp import (  # noqa: E402 - sys.path bootstrap above must run first
    SafetyPolicy,
    ToolCatalog,
    ToolSelector,
    discover_mcp,
    evaluate_precision_at_n,
)
from tests.test_mcp_d3 import (  # noqa: E402 - sys.path bootstrap above must run first
    DummySession,
    _build_multi_server_catalog,
    _labeled_benchmark_24,
    _make_tool,
)


def run_benchmarks() -> dict[str, Any]:
    # 1. 500KB large catalog footprint measurement
    large_cat = ToolCatalog()
    for s_idx in range(8):
        tools: list[dict[str, Any]] = []
        for t_idx in range(50):
            props = {
                f"param_{p}": {
                    "type": "string",
                    "description": (
                        f"Engineering parameter {p} for server {s_idx} tool {t_idx} "
                        "with validation constraints"
                    ),
                }
                for p in range(8)
            }
            tools.append(
                _make_tool(
                    f"op_{s_idx}_{t_idx}",
                    f"Server {s_idx} operation {t_idx}: process engineering records and metadata payload "
                    + ("detail " * 12),
                    props,
                    ["param_0"],
                )
            )
        large_cat.register_server_tools(f"srv{s_idx}", tools)

    fp_full = large_cat.measure_footprint()
    sel_large = ToolSelector(default_top_n=8).select(
        large_cat,
        work_item={
            "id": "w1",
            "title": "Process server 3 operation 12",
            "description": "Run op_3_12",
            "depends_on": [],
        },
        plan_discipline="electrical",
        top_n=8,
    )
    fp_top8 = large_cat.measure_footprint(sel_large.selected)

    # 2. Precision@N on 24 human-labeled WorkItem-Tool pairs
    multi_cat = _build_multi_server_catalog()
    cases = _labeled_benchmark_24()
    p_metrics = evaluate_precision_at_n(ToolSelector(default_top_n=8), multi_cat, cases, top_n=8)

    return {
        "large_catalog_full": fp_full.__dict__,
        "large_catalog_top8": fp_top8.__dict__,
        "reduction_pct": round((1.0 - fp_top8.raw_json_bytes / fp_full.raw_json_bytes) * 100.0, 2),
        "precision_metrics_24_pairs": p_metrics,
    }


async def run_dry_runs() -> dict[str, Any]:
    # =========================================================================
    # Dry-Run Task 1: Electrical Engineering Word Report Update (R1 Write + Read-Back)
    # =========================================================================
    doc_store: dict[str, dict[str, Any]] = {
        "T03-LoadReport.docx": {
            "document_id": "T03-LoadReport.docx",
            "section": "4.2 Voltage Drop",
            "content": "TBD",
            "status": "draft",
        }
    }
    multi_cat = _build_multi_server_catalog()
    word_tools = [e.raw for e in multi_cat.list_entries(server_name="word")]
    excel_tools = [e.raw for e in multi_cat.list_entries(server_name="excel")]

    def make_server_handler(tools_list: list[dict[str, Any]]) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode())
            method = body["method"]
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": "dryrun-sid-01"},
                    json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-03-26"}},
                )
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools_list}})
            if method == "tools/call":
                tname = body["params"]["name"]
                args = body["params"]["arguments"]
                if tname == "update_document":
                    doc_store[args["document_id"]] = {
                        "document_id": args["document_id"],
                        "section": args.get("section", "4.2"),
                        "content": args["content"],
                        "status": "saved",
                    }
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps({"document_id": args["document_id"], "status": "saved"}),
                                    }
                                ]
                            },
                        },
                    )
                if tname == "read_document":
                    rec = doc_store.get(args["document_id"], {"found": False})
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {"content": [{"type": "text", "text": json.dumps(rec)}]},
                        },
                    )
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    session1 = DummySession(
        instruction="Update section 4.2 Voltage Drop in T03-LoadReport.docx and verify persistence",
        mcp_servers=[
            {"url": "http://mock.mcp/word", "name": "word"},
            {"url": "http://mock.mcp/excel", "name": "excel"},
        ],
    )
    t1_map = {"word": word_tools, "excel": excel_tools}
    disp1, wdefs1, rodefs1, _ = await discover_mcp(
        session1,
        work_item={
            "id": "wi-elec-02",
            "title": "Update Word voltage drop section",
            "description": "Write verified feeder voltage drop summary into Word docx report",
            "depends_on": ["wi-elec-01"],
        },
        plan_discipline="electrical",
        top_n=8,
        transport_factory=lambda srv: make_server_handler(t1_map[srv["name"]]),
    )
    out1 = await disp1.call(
        "mcp_word_update_document",
        {
            "document_id": "T03-LoadReport.docx",
            "section": "4.2 Voltage Drop",
            "content": "Max feeder voltage drop 2.4% (within 3.0% limit).",
        },
    )
    audit1 = disp1.safety_executor.audit_log[-1]  # type: ignore[union-attr]

    # =========================================================================
    # Dry-Run Task 2: MEP Clash Issue Creation + R2 Transmittal Email Check
    # =========================================================================
    issue_store: dict[str, dict[str, Any]] = {}
    issues_tools = [e.raw for e in multi_cat.list_entries(server_name="issues")]
    email_tools = [e.raw for e in multi_cat.list_entries(server_name="email")]
    email_sent_count = 0

    def make_task2_handler(srv_name: str, tools_list: list[dict[str, Any]]) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal email_sent_count
            body = json.loads(request.content.decode())
            method = body["method"]
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": f"dryrun-sid-{srv_name}"},
                    json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-03-26"}},
                )
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools_list}})
            if method == "tools/call":
                tname = body["params"]["name"]
                args = body["params"]["arguments"]
                if tname == "create_issue":
                    issue_id = "MEP-108"
                    issue_store[issue_id] = {
                        "issue_id": issue_id,
                        "project": args["project"],
                        "title": args["title"],
                        "severity": args.get("severity", "high"),
                        "status": "open",
                    }
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {
                                "content": [
                                    {"type": "text", "text": json.dumps({"issue_id": issue_id, "status": "open"})}
                                ]
                            },
                        },
                    )
                if tname == "get_issue":
                    rec = issue_store.get(args["issue_id"], {"found": False})
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {"content": [{"type": "text", "text": json.dumps(rec)}]},
                        },
                    )
                if tname == "send_email":
                    email_sent_count += 1
                    raise httpx.ReadTimeout("Simulated SMTP gateway timeout (unknown state)")
                if tname == "list_sent_emails":
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {
                                "content": [
                                    {"type": "text", "text": json.dumps({"status": "not_found", "found": False})}
                                ]
                            },
                        },
                    )
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    session2 = DummySession(
        instruction="Log MEP clash issue ticket and transmit summary email to coordinator",
        mcp_servers=[
            {"url": "http://mock.mcp/issues", "name": "issues"},
            {"url": "http://mock.mcp/email", "name": "email"},
        ],
    )
    t2_map = {"issues": issues_tools, "email": email_tools}
    policy2 = SafetyPolicy(
        r2_authorizations={
            "send_email": {
                "explicitly_requested": True,
                "allowed_targets": ["mep-lead@example.org"],
                "required_fields": {"subject": "MEP Clash Summary MEP-108"},
            }
        },
        readback_tool_map={"send_email": "list_sent_emails"},
    )
    disp2, wdefs2, _rodefs2, _ = await discover_mcp(
        session2,
        work_item={
            "id": "wi-mep-04",
            "title": "Create MEP clash issue and send email",
            "description": "Create defect issue ticket for CRAH duct clash and send email notification",
            "depends_on": ["wi-mep-03"],
        },
        plan_discipline="mep",
        top_n=8,
        safety_policy=policy2,
        transport_factory=lambda srv: make_task2_handler(srv["name"], t2_map[srv["name"]]),
    )
    out2_issue = await disp2.call(
        "mcp_issues_create_issue",
        {"project": "DATAHALL", "title": "CRAH-03 supply duct clash with beam B12", "severity": "high"},
    )
    out2_email = await disp2.call(
        "mcp_email_send_email",
        {
            "to": "mep-lead@example.org",
            "subject": "MEP Clash Summary MEP-108",
            "body": "Logged issue MEP-108 for CRAH-03 clash.",
        },
    )
    audit2_issue = disp2.safety_executor.audit_log[0]  # type: ignore[union-attr]
    audit2_email = disp2.safety_executor.audit_log[1]  # type: ignore[union-attr]

    return {
        "task1_electrical_word": {
            "selected_worker_tools": [d["function"]["name"] for d in wdefs1],
            "selected_readonly_tools": [d["function"]["name"] for d in rodefs1],
            "write_output": out1,
            "risk_level": audit1.risk_level.value,
            "readback_persisted": audit1.read_back.persisted if audit1.read_back else False,
            "readback_tool": audit1.read_back.read_tool if audit1.read_back else None,
        },
        "task2_mep_issue_and_email": {
            "selected_worker_tools": [d["function"]["name"] for d in wdefs2],
            "issue_write_output": out2_issue,
            "issue_readback_persisted": audit2_issue.read_back.persisted if audit2_issue.read_back else False,
            "email_send_attempts": email_sent_count,
            "email_output": out2_email,
            "email_unknown_state": audit2_email.unknown_state,
        },
    }


def main() -> None:
    report = {
        "benchmarks": run_benchmarks(),
        "dry_runs": asyncio.run(run_dry_runs()),
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
