"""Comprehensive D3 test suite for ple/mcp/ (Rev 4.0 §10, §10.4, §21.4 WP-03).

Covers:
1. Thin re-export shim backward compatibility (ple/mcp_client.py)
2. ToolCatalog metadata storage, SHA-256 hashing, incremental refresh, 500KB footprint
3. Two-stage ToolSelector (Stage 1 coarse + Stage 2 BM25 top N=8), G-1 compliance,
   pre-call inputSchema validation, and Precision@N on 24 labeled WorkItem-Tool pairs
4. Safety tiers R0/R1/R2: bounded R0 retry, R1 pre-write target/hash/backup & post-write
   read-back, R1/R2 unknown-state no-blind-retry, R2 explicit task checklist
5. Rev 4.0 §10.4 contract tests: SSE, chunked SSE, HTTP 3xx, timeout, truncated payloads,
   pagination, Mcp-Session-Id, pre-send schema interception, and discover_mcp integration
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

import ple.mcp_client as legacy_mcp_client
from ple.mcp import (
    BenchmarkCase,
    McpClient,
    McpDispatcher,
    McpError,
    RiskLevel,
    SafeMcpExecutor,
    SafetyPolicy,
    ToolCatalog,
    ToolSelector,
    _parse_sse_or_json,
    build_mcp_tools,
    classify_risk,
    discover_mcp,
    evaluate_precision_at_n,
    filter_tools,
    is_mutating,
    sanitize_tool_name,
    validate_tool_arguments,
)


class DummySession:
    """Minimal session stub matching verified D2 interface (instruction, mcp_servers, log)."""

    def __init__(
        self,
        instruction: str = "",
        mcp_servers: list[dict[str, Any]] | None = None,
    ) -> None:
        self.instruction = instruction
        self.mcp_servers = mcp_servers or []
        self.logs: list[str] = []

    def log(self, msg: str) -> None:
        self.logs.append(msg)


def _make_tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    annotations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tool: dict[str, Any] = {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
        },
    }
    if annotations is not None:
        tool["annotations"] = annotations
    return tool


def _build_multi_server_catalog() -> ToolCatalog:
    """Build a realistic 8-server MCP catalog (48 tools) for selector & Precision@N tests."""
    catalog = ToolCatalog()
    servers: dict[str, list[dict[str, Any]]] = {
        "word": [
            _make_tool(
                "read_document",
                "Read full text and sections from a Word docx document",
                {"document_id": {"type": "string"}},
                ["document_id"],
            ),
            _make_tool(
                "update_document",
                "Update a section or paragraph in an existing Word docx report",
                {"document_id": {"type": "string"}, "section": {"type": "string"}, "content": {"type": "string"}},
                ["document_id", "content"],
            ),
            _make_tool(
                "create_document",
                "Create a new Word docx engineering report document",
                {"path": {"type": "string"}, "title": {"type": "string"}},
                ["path", "title"],
            ),
            _make_tool(
                "insert_table",
                "Insert a formatted data table into a Word docx document",
                {"document_id": {"type": "string"}, "rows": {"type": "array"}},
                ["document_id", "rows"],
            ),
            _make_tool(
                "list_documents", "List Word docx documents in the workspace folder", {"folder": {"type": "string"}}
            ),
            _make_tool(
                "export_pdf",
                "Export a Word docx document to PDF format",
                {"document_id": {"type": "string"}, "output_path": {"type": "string"}},
                ["document_id", "output_path"],
            ),
        ],
        "excel": [
            _make_tool(
                "read_sheet",
                "Read cells and formulas from an Excel xlsx spreadsheet worksheet",
                {"workbook_path": {"type": "string"}, "sheet": {"type": "string"}},
                ["workbook_path"],
            ),
            _make_tool(
                "write_cell",
                "Write a value or formula into an Excel xlsx spreadsheet cell",
                {"workbook_path": {"type": "string"}, "cell": {"type": "string"}, "value": {"type": "string"}},
                ["workbook_path", "cell", "value"],
            ),
            _make_tool(
                "create_workbook",
                "Create a new Excel xlsx workbook for engineering calculations",
                {"workbook_path": {"type": "string"}},
                ["workbook_path"],
            ),
            _make_tool(
                "list_sheets",
                "List worksheet names inside an Excel xlsx workbook",
                {"workbook_path": {"type": "string"}},
                ["workbook_path"],
            ),
            _make_tool(
                "append_rows",
                "Append calculation rows to an Excel spreadsheet table",
                {"workbook_path": {"type": "string"}, "sheet": {"type": "string"}, "rows": {"type": "array"}},
                ["workbook_path", "rows"],
            ),
            _make_tool(
                "evaluate_formulas",
                "Recalculate and inspect formula outputs in an Excel workbook",
                {"workbook_path": {"type": "string"}},
                ["workbook_path"],
            ),
        ],
        "email": [
            _make_tool(
                "search_emails",
                "Search inbox emails by sender, subject, or keywords",
                {"query": {"type": "string"}},
                ["query"],
            ),
            _make_tool(
                "get_email",
                "Read a specific email message and its attachments by message_id",
                {"message_id": {"type": "string"}},
                ["message_id"],
            ),
            _make_tool(
                "send_email",
                "Send an email message to external recipients",
                {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
                ["to", "subject", "body"],
            ),
            _make_tool(
                "draft_email",
                "Create a draft email message without sending",
                {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
                ["to", "subject"],
            ),
            _make_tool(
                "list_sent_emails",
                "List recently sent email messages for delivery verification",
                {"limit": {"type": "integer"}},
            ),
            _make_tool(
                "download_attachment",
                "Download an email attachment to local workspace",
                {"message_id": {"type": "string"}, "filename": {"type": "string"}},
                ["message_id", "filename"],
            ),
        ],
        "issues": [
            _make_tool(
                "list_issues",
                "List engineering defect issues and tickets in the tracker",
                {"project": {"type": "string"}},
            ),
            _make_tool(
                "get_issue",
                "Get full details and status of an issue ticket by issue_id",
                {"issue_id": {"type": "string"}},
                ["issue_id"],
            ),
            _make_tool(
                "create_issue",
                "Create a new clash or defect issue ticket in the project tracker",
                {"project": {"type": "string"}, "title": {"type": "string"}, "severity": {"type": "string"}},
                ["project", "title"],
            ),
            _make_tool(
                "update_issue",
                "Update status, assignee, or resolution notes of an issue ticket",
                {"issue_id": {"type": "string"}, "status": {"type": "string"}},
                ["issue_id", "status"],
            ),
            _make_tool(
                "close_issue",
                "Close a resolved engineering defect issue ticket",
                {"issue_id": {"type": "string"}},
                ["issue_id"],
            ),
            _make_tool(
                "search_issues",
                "Search defect tickets by discipline, tag, or clash keyword",
                {"query": {"type": "string"}},
                ["query"],
            ),
        ],
        "calendar": [
            _make_tool(
                "list_events",
                "List scheduled meetings, site inspections, and witness tests",
                {"start_date": {"type": "string"}, "end_date": {"type": "string"}},
                ["start_date"],
            ),
            _make_tool(
                "create_event",
                "Schedule a new witness test or design review calendar event",
                {"title": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}},
                ["title", "start", "end"],
            ),
            _make_tool(
                "get_event",
                "Fetch details and attendees of a calendar event by event_id",
                {"event_id": {"type": "string"}},
                ["event_id"],
            ),
            _make_tool(
                "update_event",
                "Reschedule or update an existing calendar event",
                {"event_id": {"type": "string"}, "start": {"type": "string"}},
                ["event_id"],
            ),
            _make_tool(
                "cancel_event",
                "Cancel a scheduled calendar event and notify attendees",
                {"event_id": {"type": "string"}},
                ["event_id"],
            ),
            _make_tool(
                "find_free_slots",
                "Find available time slots across engineers for witness scheduling",
                {"date": {"type": "string"}},
                ["date"],
            ),
        ],
        "files": [
            _make_tool(
                "list_directory",
                "List files and subdirectories in a workspace directory",
                {"path": {"type": "string"}},
                ["path"],
            ),
            _make_tool(
                "read_file", "Read text contents of a local file by path", {"path": {"type": "string"}}, ["path"]
            ),
            _make_tool(
                "write_file",
                "Write text content to an output file path",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"],
            ),
            _make_tool(
                "file_stat",
                "Inspect file size, modified time, and SHA-256 checksum",
                {"path": {"type": "string"}},
                ["path"],
            ),
            _make_tool(
                "search_files",
                "Search files matching a glob pattern or keyword",
                {"pattern": {"type": "string"}},
                ["pattern"],
            ),
            _make_tool(
                "copy_file",
                "Copy a file to a backup or output location",
                {"source": {"type": "string"}, "destination": {"type": "string"}},
                ["source", "destination"],
            ),
        ],
        "bim": [
            _make_tool(
                "inspect_ifc_model",
                "Inspect IFC BIM model entities, storeys, and spatial hierarchy",
                {"model_path": {"type": "string"}},
                ["model_path"],
            ),
            _make_tool(
                "query_ifc_elements",
                "Query structural beams, columns, ducts, or pipes in an IFC model",
                {"model_path": {"type": "string"}, "entity_type": {"type": "string"}},
                ["model_path", "entity_type"],
            ),
            _make_tool(
                "check_mep_clashes",
                "Run clash detection between HVAC ducts, pipes, and structural elements",
                {"model_path": {"type": "string"}},
                ["model_path"],
            ),
            _make_tool(
                "extract_cad_layers",
                "Extract layer list and polylines from a CAD DWG/DXF drawing",
                {"drawing_path": {"type": "string"}},
                ["drawing_path"],
            ),
            _make_tool(
                "get_panel_schedule",
                "Extract electrical panel load schedule from BIM model",
                {"model_path": {"type": "string"}, "panel_id": {"type": "string"}},
                ["model_path", "panel_id"],
            ),
            _make_tool(
                "export_ifc_quantities",
                "Export quantity takeoff CSV from IFC BIM building model",
                {"model_path": {"type": "string"}, "output_path": {"type": "string"}},
                ["model_path", "output_path"],
            ),
        ],
        "pdf": [
            _make_tool(
                "extract_pdf_text",
                "Extract text and page layout from a PDF engineering specification",
                {"pdf_path": {"type": "string"}},
                ["pdf_path"],
            ),
            _make_tool(
                "extract_pdf_tables",
                "Extract structured tables from a PDF code or datasheet",
                {"pdf_path": {"type": "string"}, "page": {"type": "integer"}},
                ["pdf_path"],
            ),
            _make_tool(
                "search_pdf",
                "Search keywords and standard clauses inside a PDF document",
                {"pdf_path": {"type": "string"}, "query": {"type": "string"}},
                ["pdf_path", "query"],
            ),
            _make_tool(
                "merge_pdfs",
                "Merge multiple PDF reports into a single submission package",
                {"inputs": {"type": "array"}, "output_path": {"type": "string"}},
                ["inputs", "output_path"],
            ),
            _make_tool(
                "get_pdf_metadata",
                "Read page count and metadata fields of a PDF file",
                {"pdf_path": {"type": "string"}},
                ["pdf_path"],
            ),
            _make_tool(
                "render_pdf_page",
                "Render a specific PDF drawing page to PNG image",
                {"pdf_path": {"type": "string"}, "page": {"type": "integer"}},
                ["pdf_path", "page"],
            ),
        ],
    }
    for srv, tools in servers.items():
        catalog.register_server_tools(srv, tools)
    return catalog


def _labeled_benchmark_24() -> list[BenchmarkCase]:
    """24 human-labeled WorkItem-Tool pairs (D2 WorkItem schema: id/title/description/depends_on)."""
    return [
        BenchmarkCase(
            "B01",
            {
                "id": "w1",
                "title": "Read Word design basis",
                "description": "Read the existing Word docx specification document to extract project parameters",
                "depends_on": [],
            },
            "electrical",
            ("read_document",),
            "read_only",
        ),
        BenchmarkCase(
            "B02",
            {
                "id": "w2",
                "title": "Update Word report section",
                "description": "Update the load calculation summary section in the Word docx report",
                "depends_on": ["w1"],
            },
            "electrical",
            ("update_document",),
        ),
        BenchmarkCase(
            "B03",
            {
                "id": "w3",
                "title": "Insert load table into Word",
                "description": "Insert formatted transformer load table into Word docx report",
                "depends_on": ["w2"],
            },
            "electrical",
            ("insert_table",),
        ),
        BenchmarkCase(
            "B04",
            {
                "id": "w4",
                "title": "Export Word report to PDF",
                "description": "Export the finalized Word docx engineering report to PDF",
                "depends_on": ["w3"],
            },
            "electrical",
            ("export_pdf",),
        ),
        BenchmarkCase(
            "B05",
            {
                "id": "w5",
                "title": "Read Excel load schedule",
                "description": "Read cells and formulas from the Excel xlsx spreadsheet load schedule",
                "depends_on": [],
            },
            "electrical",
            ("read_sheet",),
            "read_only",
        ),
        BenchmarkCase(
            "B06",
            {
                "id": "w6",
                "title": "Write Excel settlement cell",
                "description": "Write computed settlement value and formula into Excel xlsx cell B14",
                "depends_on": ["w5"],
            },
            "civil",
            ("write_cell",),
        ),
        BenchmarkCase(
            "B07",
            {
                "id": "w7",
                "title": "Append calculation rows to Excel",
                "description": "Append soil consolidation layer rows to the Excel spreadsheet table",
                "depends_on": ["w6"],
            },
            "civil",
            ("append_rows",),
        ),
        BenchmarkCase(
            "B08",
            {
                "id": "w8",
                "title": "Recalculate Excel formulas",
                "description": "Evaluate and inspect formula outputs in the Excel workbook",
                "depends_on": ["w7"],
            },
            "civil",
            ("evaluate_formulas",),
            "read_only",
        ),
        BenchmarkCase(
            "B09",
            {
                "id": "w9",
                "title": "Search client clarification emails",
                "description": "Search inbox emails from structural reviewer about concrete grade",
                "depends_on": [],
            },
            "structural",
            ("search_emails",),
            "read_only",
        ),
        BenchmarkCase(
            "B10",
            {
                "id": "w10",
                "title": "Download email datasheet attachment",
                "description": "Download the pump curve attachment from the vendor email message",
                "depends_on": ["w9"],
            },
            "mep",
            ("download_attachment",),
        ),
        BenchmarkCase(
            "B11",
            {
                "id": "w11",
                "title": "Send final transmittal email",
                "description": "Send final engineering review email to the client project manager",
                "depends_on": ["w10"],
            },
            "mep",
            ("send_email",),
        ),
        BenchmarkCase(
            "B12",
            {
                "id": "w12",
                "title": "Verify sent email delivery",
                "description": "List recently sent emails to confirm transmittal delivery",
                "depends_on": ["w11"],
            },
            "mep",
            ("list_sent_emails",),
            "read_only",
        ),
        BenchmarkCase(
            "B13",
            {
                "id": "w13",
                "title": "Create MEP clash defect ticket",
                "description": "Create a new clash defect issue ticket in the project tracker",
                "depends_on": [],
            },
            "mep",
            ("create_issue",),
        ),
        BenchmarkCase(
            "B14",
            {
                "id": "w14",
                "title": "Update issue resolution status",
                "description": "Update status and resolution notes of an existing defect issue ticket",
                "depends_on": ["w13"],
            },
            "mep",
            ("update_issue",),
        ),
        BenchmarkCase(
            "B15",
            {
                "id": "w15",
                "title": "Inspect issue ticket status",
                "description": "Get full details and current status of issue ticket by issue_id",
                "depends_on": ["w14"],
            },
            "mep",
            ("get_issue",),
            "read_only",
        ),
        BenchmarkCase(
            "B16",
            {
                "id": "w16",
                "title": "List scheduled witness tests",
                "description": "List upcoming site inspections and witness test calendar events",
                "depends_on": [],
            },
            "fire",
            ("list_events",),
            "read_only",
        ),
        BenchmarkCase(
            "B17",
            {
                "id": "w17",
                "title": "Schedule fire witness test",
                "description": "Create a new calendar event for the fire pump witness inspection",
                "depends_on": ["w16"],
            },
            "fire",
            ("create_event",),
        ),
        BenchmarkCase(
            "B18",
            {
                "id": "w18",
                "title": "Find engineer free time slots",
                "description": "Find available free slots across engineers for witness scheduling",
                "depends_on": [],
            },
            "fire",
            ("find_free_slots",),
            "read_only",
        ),
        BenchmarkCase(
            "B19",
            {
                "id": "w19",
                "title": "Inspect IFC building hierarchy",
                "description": "Inspect IFC BIM model storeys and spatial hierarchy",
                "depends_on": [],
            },
            "structural",
            ("inspect_ifc_model",),
            "read_only",
        ),
        BenchmarkCase(
            "B20",
            {
                "id": "w20",
                "title": "Query IFC structural beams",
                "description": "Query structural beams and columns in the IFC BIM model",
                "depends_on": ["w19"],
            },
            "structural",
            ("query_ifc_elements",),
            "read_only",
        ),
        BenchmarkCase(
            "B21",
            {
                "id": "w21",
                "title": "Run MEP clash detection",
                "description": "Check HVAC duct and pipe clashes against structural beams in IFC model",
                "depends_on": ["w20"],
            },
            "mep",
            ("check_mep_clashes",),
            "read_only",
        ),
        BenchmarkCase(
            "B22",
            {
                "id": "w22",
                "title": "Extract CAD drawing layers",
                "description": "Extract layer list and polylines from the CAD DWG drawing",
                "depends_on": [],
            },
            "civil",
            ("extract_cad_layers",),
            "read_only",
        ),
        BenchmarkCase(
            "B23",
            {
                "id": "w23",
                "title": "Extract tables from code PDF",
                "description": "Extract structured design tables from the PDF building code standard",
                "depends_on": [],
            },
            "structural",
            ("extract_pdf_tables",),
            "read_only",
        ),
        BenchmarkCase(
            "B24",
            {
                "id": "w24",
                "title": "Verify output file checksum",
                "description": "Inspect output file size and SHA-256 checksum via file_stat",
                "depends_on": [],
            },
            "electrical",
            ("file_stat",),
            "read_only",
        ),
    ]


# =============================================================================
# 1. Thin re-export shim backward compatibility tests (ple/mcp_client.py)
# =============================================================================


def test_shim_exports_all_verified_symbols() -> None:
    assert legacy_mcp_client.McpError is McpError
    assert legacy_mcp_client.McpClient is McpClient
    assert legacy_mcp_client.McpDispatcher is McpDispatcher
    assert legacy_mcp_client._parse_sse_or_json is _parse_sse_or_json
    assert legacy_mcp_client.sanitize_tool_name is sanitize_tool_name
    assert legacy_mcp_client.is_mutating is is_mutating
    assert legacy_mcp_client.build_mcp_tools is build_mcp_tools
    assert legacy_mcp_client.filter_tools is filter_tools


def test_sanitize_and_mutating_classification() -> None:
    assert sanitize_tool_name("word-app", "update.document/v1") == "mcp_word-app_update_document_v1"
    assert len(sanitize_tool_name("very_long_server_name", "x" * 80)) <= 64
    assert is_mutating("update_document") is True
    assert is_mutating("send_email") is True
    assert is_mutating("read_document") is False
    assert is_mutating("list_issues") is False


def test_legacy_build_mcp_tools_and_filter_tools() -> None:
    client = McpClient(DummySession(), "http://mcp.local/rpc", name="word")
    tools = [
        _make_tool("read_document", "Read a Word document"),
        _make_tool("update_document", "Update a Word document"),
    ]
    ro_defs, ro_map = build_mcp_tools(client, tools, read_only=True)
    full_defs, full_map = build_mcp_tools(client, tools, read_only=False)
    assert len(ro_defs) == 1
    assert "mcp_word_read_document" in ro_map
    assert len(full_defs) == 2
    assert "mcp_word_update_document" in full_map

    many = [_make_tool(f"tool_{i}", f"generic helper {i}") for i in range(60)]
    many.append(_make_tool("read_voltage", "Measure electrical voltage"))
    kept = filter_tools(many, "electrical voltage check", limit=40)
    assert len(kept) == 40
    assert kept[0]["name"] == "read_voltage"


# =============================================================================
# 2. ToolCatalog tests: metadata, hash, incremental refresh, 500KB footprint
# =============================================================================


def test_catalog_incremental_refresh_and_hash_stability() -> None:
    cat = ToolCatalog()
    t1 = _make_tool("read_doc", "Read doc", {"id": {"type": "string"}}, ["id"])
    t2 = _make_tool("write_doc", "Write doc", {"id": {"type": "string"}}, ["id"])

    diff1 = cat.register_server_tools("word", [t1, t2])
    assert diff1.added == ("mcp_word_read_doc", "mcp_word_write_doc")
    assert diff1.updated == ()
    assert diff1.removed == ()
    h1 = cat.catalog_hash
    v1 = cat.version

    diff2 = cat.register_server_tools("word", [t1, t2])
    assert not diff2.has_changes
    assert diff2.unchanged == ("mcp_word_read_doc", "mcp_word_write_doc")
    assert cat.version == v1
    assert cat.catalog_hash == h1

    t2_v2 = _make_tool("write_doc", "Write doc v2 with tables", {"id": {"type": "string"}}, ["id"])
    t3 = _make_tool("export_pdf", "Export doc to PDF", {"id": {"type": "string"}}, ["id"])
    diff3 = cat.register_server_tools("word", [t2_v2, t3])
    assert diff3.added == ("mcp_word_export_pdf",)
    assert diff3.updated == ("mcp_word_write_doc",)
    assert diff3.removed == ("mcp_word_read_doc",)
    assert cat.version == v1 + 1
    assert cat.catalog_hash != h1
    assert cat.get("mcp_word_read_doc") is None


def test_catalog_large_500kb_footprint_and_top8_reduction() -> None:
    """Measure ~500KB large catalog (400 tools across 8 servers) vs Stage-2 top-8 selection."""
    cat = ToolCatalog()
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
        cat.register_server_tools(f"srv{s_idx}", tools)

    fp_full = cat.measure_footprint()
    assert fp_full.tool_count == 400
    assert fp_full.server_count == 8
    assert fp_full.raw_json_bytes >= 400_000
    assert fp_full.python_memory_bytes > fp_full.raw_json_bytes

    selector = ToolSelector(default_top_n=8)
    sel = selector.select(
        cat,
        work_item={
            "id": "w1",
            "title": "Process server 3 operation 12",
            "description": "Run op_3_12 on engineering records",
            "depends_on": [],
        },
        plan_discipline="electrical",
        top_n=8,
    )
    assert len(sel.selected) == 8
    fp_sel = cat.measure_footprint(sel.selected)
    assert fp_sel.raw_json_bytes < fp_full.raw_json_bytes * 0.05


# =============================================================================
# 3. Two-stage ToolSelector, G-1 compliance, schema validation, Precision@N
# =============================================================================


def test_selector_stage1_operation_and_schema_satisfiability_filters() -> None:
    cat = ToolCatalog()
    cat.register_server_tools(
        "app",
        [
            _make_tool("read_item", "Read item details", {"id": {"type": "string"}}, ["id"]),
            _make_tool("update_item", "Update item details", {"id": {"type": "string"}}, ["id"]),
            _make_tool(
                "broken_enum_tool",
                "Read item with unsatisfiable empty enum",
                {"mode": {"type": "string", "enum": []}},
                ["mode"],
            ),
            _make_tool(
                "needs_secret_token",
                "Read item requiring unavailable parameter",
                {"id": {"type": "string"}, "secret_key": {"type": "string"}},
                ["id", "secret_key"],
            ),
        ],
    )
    selector = ToolSelector()
    res = selector.select(
        cat,
        work_item={"id": "w1", "title": "Read item", "description": "Inspect item details", "depends_on": []},
        plan_discipline="mep",
        operation_filter="read_only",
        available_inputs={"id"},
    )
    names = [e.tool_name for e in res.selected]
    assert names == ["read_item"]


def test_selector_honors_d2_gap_g1_no_per_item_discipline() -> None:
    cat = _build_multi_server_catalog()
    selector = ToolSelector()
    work_item = {
        "id": "wi-1",
        "title": "Check panel load schedule",
        "description": "Inspect panel schedule in the building model",
        "depends_on": [],
    }
    res = selector.select(cat, work_item=work_item, plan_discipline="electrical", top_n=8)
    assert len(res.selected) <= 8
    assert res.selected[0].tool_name == "get_panel_schedule"


def test_selector_precision_at_n_on_24_labeled_pairs() -> None:
    cat = _build_multi_server_catalog()
    selector = ToolSelector(default_top_n=8)
    cases = _labeled_benchmark_24()
    assert len(cases) >= 20

    metrics = evaluate_precision_at_n(selector, cat, cases, top_n=8)
    assert metrics["cases"] == 24.0
    assert metrics["hit_rate_at_n"] >= 0.90
    assert metrics["recall_at_n"] >= 0.90
    assert metrics["precision_at_1"] >= 0.70


def test_selector_cjk_work_item_retrieval() -> None:
    cat = _build_multi_server_catalog()
    selector = ToolSelector(default_top_n=8)
    res = selector.select(
        cat,
        work_item={
            "id": "w-cn",
            "title": "修改电气报告Word文档",
            "description": "将电压降计算结果写入报告文档",
            "depends_on": [],
        },
        plan_discipline="电气",
        top_n=8,
    )
    top_names = [e.tool_name for e in res.selected]
    assert "update_document" in top_names[:3]


def test_validate_tool_arguments_diagnostic_errors() -> None:
    schema = {
        "type": "object",
        "properties": {
            "document_id": {"type": "string", "minLength": 2},
            "page": {"type": "integer", "minimum": 1, "maximum": 500},
            "mode": {"type": "string", "enum": ["draft", "final"]},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["document_id", "page"],
        "additionalProperties": False,
    }
    r1 = validate_tool_arguments(schema, {"document_id": "doc-1"})
    assert not r1.valid
    assert any("missing required parameter 'page'" in e for e in r1.errors)

    r2 = validate_tool_arguments(schema, {"document_id": "doc-1", "page": True, "mode": "bad"})
    assert not r2.valid
    assert any("expected type 'integer'" in e for e in r2.errors)
    assert any("not in allowed enum" in e for e in r2.errors)

    r3 = validate_tool_arguments(
        schema,
        {"document_id": "doc-1", "page": 3, "tags": ["ok", 99], "extra": 1},
    )
    assert not r3.valid
    assert any("tags[1]" in e for e in r3.errors)
    assert any("unexpected parameter 'extra'" in e for e in r3.errors)

    r4 = validate_tool_arguments(
        schema,
        {"document_id": "doc-1", "page": 3, "mode": "final", "tags": ["elec"]},
    )
    assert r4.valid
    assert r4.errors == ()


# =============================================================================
# 4. Safety tests: R0 / R1 / R2 classification, backup, read-back, no blind retry
# =============================================================================


def test_classify_risk_r0_r1_r2_and_annotations() -> None:
    assert classify_risk("read_document") == RiskLevel.R0
    assert classify_risk("list_sent_emails") == RiskLevel.R0
    assert classify_risk("update_document") == RiskLevel.R1
    assert classify_risk("write_cell") == RiskLevel.R1
    assert classify_risk("send_email") == RiskLevel.R2
    assert classify_risk("publish_report") == RiskLevel.R2
    assert classify_risk("delete_issue") == RiskLevel.R2
    assert classify_risk("custom_op", annotations={"readOnlyHint": True}) == RiskLevel.R0
    assert classify_risk("custom_op", annotations={"destructiveHint": True}) == RiskLevel.R2


def test_r0_bounded_retry_on_transient_error() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        body = json.loads(request.content.decode())
        if body["method"] == "tools/call" and attempts < 3:
            return httpx.Response(503, text="Service temporarily unavailable")
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": "ok_r0"}]}},
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="files", transport=httpx.MockTransport(handler))
    executor = SafeMcpExecutor(SafetyPolicy(r0_max_retries=2, r0_retry_delay_seconds=0.0))
    out = asyncio.run(
        executor.execute(
            client=client,
            raw_tool_name="read_file",
            qualified_name="mcp_files_read_file",
            tool_meta=_make_tool("read_file", "Read file"),
            arguments={"path": "/tmp/a.txt"},
        )
    )
    assert out == "ok_r0"
    assert attempts == 3
    assert executor.audit_log[-1].risk_level == RiskLevel.R0
    assert executor.audit_log[-1].attempts == 3


def test_r0_stops_after_max_retries_without_infinite_loop() -> None:
    attempts = 0

    def always_503(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, text="overloaded")

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="files", transport=httpx.MockTransport(always_503))
    executor = SafeMcpExecutor(SafetyPolicy(r0_max_retries=2, r0_retry_delay_seconds=0.0))
    with pytest.raises(McpError, match="503"):
        asyncio.run(
            executor.execute(
                client=client,
                raw_tool_name="read_file",
                qualified_name="mcp_files_read_file",
                tool_meta=_make_tool("read_file", "Read file"),
                arguments={"path": "/tmp/x"},
            )
        )
    assert attempts == 3
    assert executor.audit_log[-1].ok is False
    assert executor.audit_log[-1].attempts == 3


def test_r1_pre_write_backup_hash_and_post_write_readback(tmp_path: Path) -> None:
    target_file = tmp_path / "calc.xlsx"
    target_file.write_bytes(b"original-xlsx-bytes")
    backup_dir = tmp_path / "_backup"

    store: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        method = body["method"]
        if method == "tools/call":
            params = body["params"]
            tname = params["name"]
            args = params["arguments"]
            if tname == "write_cell":
                store[args["workbook_path"]] = {
                    "path": args["workbook_path"],
                    "cell": args["cell"],
                    "value": args["value"],
                    "status": "saved",
                }
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "content": [
                                {"type": "text", "text": json.dumps({"path": args["workbook_path"], "ok": True})}
                            ]
                        },
                    },
                )
            if tname == "read_cell":
                rec = store.get(args["workbook_path"], {"found": False})
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {"content": [{"type": "text", "text": json.dumps(rec)}]},
                    },
                )
        return httpx.Response(404)

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="excel", transport=httpx.MockTransport(handler))
    write_meta = _make_tool(
        "write_cell",
        "Write cell",
        {"workbook_path": {"type": "string"}, "cell": {"type": "string"}, "value": {"type": "string"}},
        ["workbook_path", "cell", "value"],
    )
    read_meta = _make_tool(
        "read_cell", "Read cell", {"workbook_path": {"type": "string"}, "cell": {"type": "string"}}, ["workbook_path"]
    )
    client._tools_cache = [write_meta, read_meta]

    executor = SafeMcpExecutor(SafetyPolicy(backup_dir=backup_dir))
    dispatcher = McpDispatcher(DummySession(), [client], safety_executor=executor)

    result = asyncio.run(
        dispatcher.call(
            "mcp_excel_write_cell",
            {"workbook_path": str(target_file), "cell": "B14", "value": "18.4"},
        )
    )
    assert "[READBACK" in result
    assert "persisted=True" in result
    rec = executor.audit_log[-1]
    assert rec.ok is True
    assert rec.pre_write is not None
    assert rec.pre_write.source_sha256 is not None
    assert rec.pre_write.backup_path is not None
    assert Path(rec.pre_write.backup_path).exists()
    assert rec.read_back is not None
    assert rec.read_back.persisted is True


def test_r1_readback_detects_field_mismatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        params = body["params"]
        if params["name"] == "update_document":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"document_id": "doc-9", "status": "ok"})}]
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"document_id": "doc-9", "content": "STALE_OLD_TEXT", "status": "saved"}
                            ),
                        }
                    ]
                },
            },
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="word", transport=httpx.MockTransport(handler))
    client._tools_cache = [
        _make_tool(
            "update_document",
            "Update doc",
            {"document_id": {"type": "string"}, "content": {"type": "string"}},
            ["document_id", "content"],
        ),
        _make_tool("read_document", "Read doc", {"document_id": {"type": "string"}}, ["document_id"]),
    ]
    executor = SafeMcpExecutor(SafetyPolicy(require_r1_readback=True))
    dispatcher = McpDispatcher(DummySession(), [client], safety_executor=executor)

    out = asyncio.run(
        dispatcher.call("mcp_word_update_document", {"document_id": "doc-9", "content": "NEW_VERIFIED_TEXT"})
    )
    assert "read-back verification failed" in out
    assert executor.audit_log[-1].ok is False
    assert executor.audit_log[-1].read_back is not None
    assert executor.audit_log[-1].read_back.persisted is False


def test_r1_unknown_state_queries_before_retry_and_suppresses_duplicate() -> None:
    write_calls = 0
    read_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_calls, read_calls
        body = json.loads(request.content.decode())
        tname = body["params"]["name"]
        if tname == "create_issue":
            write_calls += 1
            raise httpx.ReadTimeout("timed out waiting for response")
        if tname == "get_issue":
            read_calls += 1
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"issue_id": "ISS-42", "title": "Duct clash", "status": "open"}),
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="issues", transport=httpx.MockTransport(handler))
    client._tools_cache = [
        _make_tool(
            "create_issue",
            "Create issue",
            {"issue_id": {"type": "string"}, "title": {"type": "string"}},
            ["issue_id", "title"],
        ),
        _make_tool("get_issue", "Get issue", {"issue_id": {"type": "string"}}, ["issue_id"]),
    ]
    executor = SafeMcpExecutor()
    dispatcher = McpDispatcher(DummySession(), [client], safety_executor=executor)

    out = asyncio.run(dispatcher.call("mcp_issues_create_issue", {"issue_id": "ISS-42", "title": "Duct clash"}))
    assert write_calls == 1
    assert read_calls == 1
    assert "RECOVERED_VIA_READBACK" in out
    assert executor.audit_log[-1].ok is True


def test_r1_unknown_state_not_persisted_still_no_blind_retry() -> None:
    write_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_calls
        body = json.loads(request.content.decode())
        if body["params"]["name"] == "create_issue":
            write_calls += 1
            raise httpx.ReadTimeout("socket timeout")
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"found": False, "status": "not_found"})}]},
            },
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="issues", transport=httpx.MockTransport(handler))
    client._tools_cache = [
        _make_tool(
            "create_issue",
            "Create issue",
            {"issue_id": {"type": "string"}, "title": {"type": "string"}},
            ["issue_id", "title"],
        ),
        _make_tool("get_issue", "Get issue", {"issue_id": {"type": "string"}}, ["issue_id"]),
    ]
    executor = SafeMcpExecutor()
    dispatcher = McpDispatcher(DummySession(), [client], safety_executor=executor)

    out = asyncio.run(dispatcher.call("mcp_issues_create_issue", {"issue_id": "ISS-99", "title": "Beam clash"}))
    assert write_calls == 1
    assert "blind retry suppressed" in out
    assert executor.audit_log[-1].unknown_state is True


def test_r2_checklist_blocks_unauthorized_and_never_retries_unknown_state() -> None:
    send_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal send_calls
        body = json.loads(request.content.decode())
        if body["params"]["name"] == "send_email":
            send_calls += 1
            raise httpx.ReadTimeout("SMTP gateway timeout")
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"status": "pending"})}]},
            },
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="email", transport=httpx.MockTransport(handler))
    client._tools_cache = [
        _make_tool(
            "send_email",
            "Send email",
            {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
            ["to", "subject", "body"],
        ),
        _make_tool("list_emails", "List sent emails", {"to": {"type": "string"}}),
    ]

    exec_unauth = SafeMcpExecutor(SafetyPolicy())
    disp_unauth = McpDispatcher(DummySession(), [client], safety_executor=exec_unauth)
    res1 = asyncio.run(
        disp_unauth.call("mcp_email_send_email", {"to": "pm@client.com", "subject": "Report", "body": "Hi"})
    )
    assert "R2 safety gate blocked" in res1
    assert send_calls == 0

    policy = SafetyPolicy(
        r2_authorizations={
            "send_email": {
                "explicitly_requested": True,
                "allowed_targets": ["pm@client.com"],
                "required_fields": {"subject": "Final Load Report"},
            }
        }
    )
    exec_auth = SafeMcpExecutor(policy)
    disp_auth = McpDispatcher(DummySession(), [client], safety_executor=exec_auth)
    res2 = asyncio.run(
        disp_auth.call("mcp_email_send_email", {"to": "wrong@evil.com", "subject": "Final Load Report", "body": "Hi"})
    )
    assert "R2 safety gate blocked" in res2
    assert send_calls == 0

    res3 = asyncio.run(
        disp_auth.call(
            "mcp_email_send_email", {"to": "pm@client.com", "subject": "Final Load Report", "body": "Attached"}
        )
    )
    assert send_calls == 1
    assert "auto-retry forbidden" in res3
    assert exec_auth.audit_log[-1].unknown_state is True


# =============================================================================
# 5. Rev 4.0 §10.4 Contract Tests: SSE, Chunked SSE, 3xx, Timeout, Truncation
# =============================================================================


def test_contract_sse_response_and_session_id() -> None:
    seen_sids: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_sids.append(request.headers.get("mcp-session-id"))
        body = json.loads(request.content.decode())
        method = body["method"]
        if method == "initialize":
            sse = (
                "event: message\n"
                'data: {"jsonrpc":"2.0","id":1,'
                '"result":{"protocolVersion":"2025-03-26","serverInfo":{"name":"demo"}}}\n\n'
            )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": "sid-abc-123"},
                content=sse.encode("utf-8"),
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/call":
            sse = (
                ": keepalive comment\n"
                "event: message\n"
                'data: {"jsonrpc":"2.0","id":2,'
                '"result":{"content":[{"type":"text","text":"part1"},{"type":"text","text":"part2"}]}}\n\n'
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
        return httpx.Response(404)

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(handler))
    init = asyncio.run(client.initialize())
    assert init["protocolVersion"] == "2025-03-26"
    assert client.session_id == "sid-abc-123"

    out = asyncio.run(client.call_tool("ping", {}))
    assert out == "part1\npart2"
    assert seen_sids[-1] == "sid-abc-123"


def test_contract_chunked_sse_events() -> None:
    class ChunkedStream(httpx.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for ch in self._chunks:
                yield ch

        async def aclose(self) -> None:
            return None

    def handler(request: httpx.Request) -> httpx.Response:
        chunks = [
            b": ping\nevent: progress\n",
            b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"pct":50}}\n\n',
            b'event: message\ndata: {"jsonrpc":"2.0","id":1,',
            b'"result":{"content":[{"type":"text","text":"chunked_ok"}]}}\n\n',
        ]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=ChunkedStream(chunks),
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(handler))
    out = asyncio.run(client.call_tool("long_read", {}))
    assert out == "chunked_ok"


def test_contract_http_3xx_redirect_followed_and_loop_rejected() -> None:
    def ok_redirect(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "http://mcp.local/old":
            return httpx.Response(307, headers={"Location": "http://mcp.local/new"})
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "redirected_ok"}]}},
        )

    c1 = McpClient(DummySession(), "http://mcp.local/old", name="demo", transport=httpx.MockTransport(ok_redirect))
    assert asyncio.run(c1.call_tool("ping", {})) == "redirected_ok"

    def loop_redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"Location": str(request.url)})

    c2 = McpClient(
        DummySession(),
        "http://mcp.local/loop",
        name="demo",
        max_redirects=2,
        transport=httpx.MockTransport(loop_redirect),
    )
    with pytest.raises(McpError, match="redirect"):
        asyncio.run(c2.call_tool("ping", {}))


def test_contract_timeout_raises_unknown_state_mcp_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Read timed out")

    client = McpClient(
        DummySession(), "http://mcp.local/rpc", name="demo", timeout=0.1, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(McpError) as exc_info:
        asyncio.run(client.call_tool("slow_op", {}))
    assert "timeout" in str(exc_info.value).lower()
    assert exc_info.value.unknown_state is True


def test_contract_truncated_json_and_truncated_result_handling() -> None:
    def trunc_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text"')

    c1 = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(trunc_json))
    with pytest.raises(McpError, match="truncated") as exc_info:
        asyncio.run(c1.call_tool("read_big", {}))
    assert exc_info.value.unknown_state is True

    def trunc_flag(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": "A" * 100}], "truncated": True},
            },
        )

    c2 = McpClient(
        DummySession(),
        "http://mcp.local/rpc",
        name="demo",
        max_result_chars=50,
        transport=httpx.MockTransport(trunc_flag),
    )
    out = asyncio.run(c2.call_tool("read_big", {}))
    assert "[MCP_RESULT_TRUNCATED" in out


def test_contract_content_length_truncation_raises_unknown_state() -> None:
    def short_body(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Length": "500"},
            content=b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}',
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(short_body))
    with pytest.raises(McpError, match="Truncated MCP HTTP response") as exc_info:
        asyncio.run(client.call_tool("read_doc", {}))
    assert exc_info.value.unknown_state is True


def test_contract_is_error_and_jsonrpc_error_raise_mcp_error() -> None:
    def is_err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"isError": True, "content": [{"type": "text", "text": "File not found"}]},
            },
        )

    c1 = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(is_err_handler))
    with pytest.raises(McpError, match="File not found"):
        asyncio.run(c1.call_tool("read_file", {"path": "/missing"}))

    def rpc_err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Unknown tool: bogus"}},
        )

    c2 = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(rpc_err_handler))
    with pytest.raises(McpError, match="Unknown tool: bogus"):
        asyncio.run(c2.call_tool("bogus", {}))


def test_contract_pagination_and_cycle_guard() -> None:
    def paged(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        cursor = body.get("params", {}).get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"tools": [_make_tool("t1", "Tool 1")], "nextCursor": "p2"},
                },
            )
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": [_make_tool("t2", "Tool 2")]}},
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(paged))
    tools = asyncio.run(client.list_tools())
    assert [t["name"] for t in tools] == ["t1", "t2"]


def test_contract_pagination_cycle_raises_mcp_error() -> None:
    def cyclic(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"tools": [_make_tool("t1", "Tool 1")], "nextCursor": "same-cursor"},
            },
        )

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="demo", transport=httpx.MockTransport(cyclic))
    with pytest.raises(McpError, match="pagination loop"):
        asyncio.run(client.list_tools())


def test_contract_pre_send_schema_interception_blocks_before_http() -> None:
    http_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"content": []}})

    client = McpClient(DummySession(), "http://mcp.local/rpc", name="word", transport=httpx.MockTransport(handler))
    client._tools_cache = [
        _make_tool(
            "update_document",
            "Update doc",
            {"document_id": {"type": "string"}, "page": {"type": "integer"}},
            ["document_id", "page"],
        )
    ]
    dispatcher = McpDispatcher(DummySession(), [client])

    err1 = asyncio.run(dispatcher.call("mcp_word_update_document", {"document_id": "doc-1"}))
    assert "missing required parameter 'page'" in err1
    err2 = asyncio.run(dispatcher.call("mcp_word_update_document", {"document_id": "doc-1", "page": "not-an-int"}))
    assert "expected type 'integer'" in err2
    assert http_calls == 0


def test_contract_mutating_without_target_intercepted() -> None:
    client = McpClient(DummySession(), "http://mcp.local/rpc", name="word")
    client._tools_cache = [_make_tool("delete_all", "Delete items", {"force": {"type": "boolean"}})]
    dispatcher = McpDispatcher(DummySession(), [client])
    err = asyncio.run(dispatcher.call("mcp_word_delete_all", {"force": True}))
    assert "explicit target identifier" in err


def test_dispatcher_logs_every_call_and_records_history() -> None:
    session = DummySession()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": "hello"}]}},
        )

    client = McpClient(session, "http://mcp.local/rpc", name="files", transport=httpx.MockTransport(handler))
    client._tools_cache = [_make_tool("read_file", "Read file", {"path": {"type": "string"}}, ["path"])]
    dispatcher = McpDispatcher(session, [client])

    out = asyncio.run(dispatcher.call("mcp_files_read_file", {"path": "/tmp/demo.txt"}))
    assert out == "hello"
    assert len(dispatcher.call_history) == 1
    assert dispatcher.call_history[0]["ok"] is True
    assert any("[mcp:dispatch] call mcp_files_read_file" in line for line in session.logs)


def test_discover_mcp_two_stage_top8_and_error_propagation() -> None:
    tools_20 = [_make_tool(f"tool_{i}", f"General utility {i}") for i in range(18)]
    tools_20.extend(
        [
            _make_tool("read_document", "Read Word docx report", {"document_id": {"type": "string"}}, ["document_id"]),
            _make_tool(
                "update_document",
                "Update Word docx report",
                {"document_id": {"type": "string"}, "content": {"type": "string"}},
                ["document_id", "content"],
            ),
        ]
    )

    def ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        m = body["method"]
        if m == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-03-26"}}
            )
        if m == "notifications/initialized":
            return httpx.Response(202)
        if m == "tools/list":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools_20}})
        return httpx.Response(404)

    session = DummySession(
        instruction="Update the Word docx report with electrical load results",
        mcp_servers=[{"url": "http://mcp.local/word", "name": "word"}],
    )
    dispatcher, worker_defs, ro_defs, catalog_text = asyncio.run(
        discover_mcp(
            session,
            work_item={
                "id": "w1",
                "title": "Update Word report",
                "description": "Edit Word docx report section",
                "depends_on": [],
            },
            plan_discipline="electrical",
            top_n=8,
            transport_factory=lambda _srv: httpx.MockTransport(ok_handler),
        )
    )
    assert len(worker_defs) == 8
    assert len(ro_defs) <= 8
    assert all(not is_mutating(d["function"]["name"]) for d in ro_defs)
    assert worker_defs[0]["function"]["name"] in {"mcp_word_update_document", "mcp_word_read_document"}
    assert dispatcher.handles("mcp_word_read_document")
    assert "- mcp_word_" in catalog_text

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server down")

    with pytest.raises(McpError):
        asyncio.run(
            discover_mcp(
                session,
                transport_factory=lambda _srv: httpx.MockTransport(fail_handler),
            )
        )


def test_parse_sse_or_json_edge_cases() -> None:
    assert _parse_sse_or_json('{"jsonrpc":"2.0","result":{"ok":true}}')["result"]["ok"] is True
    with pytest.raises(McpError):
        _parse_sse_or_json("")
    with pytest.raises(McpError):
        _parse_sse_or_json("event: ping\n: just a comment\n\n")
