"""PLE MCP package (Rev 4.0 §10, §21.4 WP-03).

Provides:
- client.py: McpClient, McpError, McpDispatcher, SSE/JSON parser, tool builders
- catalog.py: ToolCatalog with SHA-256 incremental refresh & footprint profiling
- selector.py: Two-stage ToolSelector (Stage 1 coarse -> Stage 2 BM25 top N=8)
- safety.py: R0/R1/R2 risk classification, pre-write checks, post-write read-back
- discover_mcp(): Drop-in replacement for ple/solve.py _discover_mcp(session)
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any

from ple.mcp.catalog import CatalogDiff, CatalogFootprint, ToolCatalog, ToolEntry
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
from ple.mcp.safety import (
    PreWriteCheckResult,
    R2ChecklistResult,
    ReadBackResult,
    RiskLevel,
    SafeMcpExecutor,
    SafetyAuditRecord,
    SafetyPolicy,
    classify_risk,
    run_r1_pre_write_check,
    verify_r2_checklist,
)
from ple.mcp.selector import (
    DEFAULT_TOP_N,
    BenchmarkCase,
    SelectionResult,
    ToolSelector,
    ValidationResult,
    evaluate_precision_at_n,
    is_schema_satisfiable,
    validate_tool_arguments,
)


async def discover_mcp(
    session: Any,
    *,
    work_item: Mapping[str, Any] | None = None,
    plan_discipline: str = "",
    top_n: int = DEFAULT_TOP_N,
    safety_policy: SafetyPolicy | None = None,
    transport_factory: Any | None = None,
) -> tuple[McpDispatcher, list[dict[str, Any]], list[dict[str, Any]], str]:
    """Discover MCP servers via ToolCatalog + two-stage ToolSelector + SafeMcpExecutor.

    Matches the exact return contract of ``ple/solve.py`` ``_discover_mcp(session)``:
    ``(dispatcher, worker_defs, read_only_defs, catalog_text)``.

    Any discovery error propagates to the caller so ``solve.py`` can log and continue
    without MCP tools.
    """
    servers: Sequence[Mapping[str, Any]] = getattr(session, "mcp_servers", None) or ()
    instruction = str(getattr(session, "instruction", "") or "")

    catalog = ToolCatalog()
    clients: list[McpClient] = []
    client_by_name: dict[str, McpClient] = {}

    for srv in servers:
        url = str(srv.get("url", "")).strip()
        name = str(srv.get("name", "apps")).strip() or "apps"
        if not url:
            continue
        transport = transport_factory(srv) if callable(transport_factory) else None
        client = McpClient(session, url, name, transport=transport)
        await client.initialize()
        await catalog.refresh_from_client(client)
        clients.append(client)
        client_by_name[name] = client

    selector = ToolSelector(default_top_n=top_n)
    worker_sel = selector.select(
        catalog,
        work_item=work_item,
        instruction=instruction,
        plan_discipline=plan_discipline,
        top_n=top_n,
        operation_filter="all",
    )
    ro_sel = selector.select(
        catalog,
        work_item=work_item,
        instruction=instruction,
        plan_discipline=plan_discipline,
        top_n=top_n,
        operation_filter="read_only",
    )

    worker_defs = worker_sel.to_openai_tool_defs()
    read_only_defs = ro_sel.to_openai_tool_defs()

    # Build full dispatch map across all cataloged tools so read-back paired tools
    # on the same server are always callable even if not in the top-N worker defs.
    full_tool_map: dict[str, tuple[McpClient, str, dict[str, Any]]] = {}
    for entry in catalog.list_entries():
        client_obj = client_by_name.get(entry.server_name)
        if client_obj is not None:
            full_tool_map[entry.qualified_name] = (client_obj, entry.tool_name, entry.raw)

    executor = SafeMcpExecutor(policy=safety_policy or SafetyPolicy())
    dispatcher = McpDispatcher(
        session,
        clients,
        tool_maps=full_tool_map,
        safety_executor=executor,
    )
    catalog_text = catalog.render_catalog_summary(worker_sel.selected, max_lines=40, max_desc_chars=120)

    log_fn = getattr(session, "log", None)
    if callable(log_fn):
        fp = catalog.measure_footprint()
        sel_fp = catalog.measure_footprint(worker_sel.selected)
        # session.log may be sync (test stubs) or async (taskbridge.Session).
        res = log_fn(
            f"[mcp:discover] servers={len(clients)} catalog_tools={fp.tool_count} "
            f"raw_bytes={fp.raw_json_bytes} selected_top_n={len(worker_sel.selected)} "
            f"selected_bytes={sel_fp.raw_json_bytes} hash={catalog.catalog_hash[:12]}"
        )
        if inspect.isawaitable(res):
            await res

    return dispatcher, worker_defs, read_only_defs, catalog_text


__all__ = [
    "DEFAULT_TOP_N",
    "BenchmarkCase",
    "CatalogDiff",
    "CatalogFootprint",
    "McpClient",
    "McpDispatcher",
    "McpError",
    "PreWriteCheckResult",
    "R2ChecklistResult",
    "ReadBackResult",
    "RiskLevel",
    "SafeMcpExecutor",
    "SafetyAuditRecord",
    "SafetyPolicy",
    "SelectionResult",
    "ToolCatalog",
    "ToolEntry",
    "ToolSelector",
    "ValidationResult",
    "_parse_sse_or_json",
    "build_mcp_tools",
    "classify_risk",
    "discover_mcp",
    "evaluate_precision_at_n",
    "filter_tools",
    "is_mutating",
    "is_schema_satisfiable",
    "run_r1_pre_write_check",
    "sanitize_tool_name",
    "validate_tool_arguments",
    "verify_r2_checklist",
]
