"""MCP tool metadata catalog with SHA-256 hashing, incremental refresh, and footprint profiling.

Implements Rev 4.0 §10.1 / §21.4 WP-03 catalog storage so large tool directories
(up to ~500 KB across multiple servers) are indexed once, refreshed incrementally,
and measured for memory and context-window overhead.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ple.mcp.client import (
    McpClient,
    _tokenize_identifier,
    is_mutating,
    sanitize_tool_name,
)
from ple.mcp.safety import RiskLevel, classify_risk


def _canonical_schema_hash(tool: dict[str, Any]) -> str:
    """Compute a stable SHA-256 hash over a tool's name, description, and inputSchema."""
    canonical = {
        "name": str(tool.get("name", "")),
        "description": str(tool.get("description", "")),
        "inputSchema": tool.get("inputSchema") or {},
        "annotations": tool.get("annotations") or {},
    }
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _deep_sizeof(obj: Any, seen: set[int] | None = None) -> int:
    """Estimate recursive Python memory footprint in bytes for a data structure."""
    if seen is None:
        seen = set()
    obj_id = id(obj)
    if obj_id in seen:
        return 0
    seen.add(obj_id)
    size = sys.getsizeof(obj)
    if isinstance(obj, dict):
        for k, v in obj.items():
            size += _deep_sizeof(k, seen) + _deep_sizeof(v, seen)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            size += _deep_sizeof(item, seen)
    elif hasattr(obj, "__dict__"):
        size += _deep_sizeof(vars(obj), seen)
    return size


@dataclass(frozen=True)
class ToolEntry:
    """Normalized metadata record for a single MCP tool in the catalog."""

    server_name: str
    tool_name: str
    qualified_name: str
    description: str
    input_schema: dict[str, Any]
    schema_hash: str
    mutating: bool
    risk_level: RiskLevel
    required_params: tuple[str, ...]
    optional_params: tuple[str, ...]
    tags: tuple[str, ...]
    raw: dict[str, Any] = field(repr=False)

    def to_openai_tool_def(self) -> dict[str, Any]:
        """Render this tool as an OpenAI function-calling schema dict."""
        return {
            "type": "function",
            "function": {
                "name": self.qualified_name,
                "description": self.description or f"MCP tool {self.tool_name} on {self.server_name}",
                "parameters": self.input_schema,
            },
        }


@dataclass(frozen=True)
class CatalogDiff:
    """Result of an incremental refresh for one MCP server."""

    server_name: str
    added: tuple[str, ...]
    updated: tuple[str, ...]
    removed: tuple[str, ...]
    unchanged: tuple[str, ...]
    catalog_hash: str

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.updated or self.removed)


@dataclass(frozen=True)
class CatalogFootprint:
    """Measured memory and LLM context-window footprint of the catalog."""

    tool_count: int
    server_count: int
    raw_json_bytes: int
    compact_summary_bytes: int
    estimated_full_tokens: int
    estimated_compact_tokens: int
    python_memory_bytes: int


class ToolCatalog:
    """In-memory catalog of MCP tool schemas supporting incremental hash-based refresh."""

    def __init__(self) -> None:
        self._entries: dict[str, ToolEntry] = {}
        self._server_index: dict[str, set[str]] = {}
        self._version: int = 0

    @property
    def version(self) -> int:
        return self._version

    @property
    def catalog_hash(self) -> str:
        """Deterministic SHA-256 hash across all catalog entries."""
        h = hashlib.sha256()
        for qname in sorted(self._entries):
            entry = self._entries[qname]
            h.update(qname.encode("utf-8"))
            h.update(b":")
            h.update(entry.schema_hash.encode("utf-8"))
            h.update(b"\n")
        return h.hexdigest()

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, qualified_name: str) -> ToolEntry | None:
        return self._entries.get(qualified_name)

    def list_entries(
        self,
        *,
        server_name: str | None = None,
        read_only: bool = False,
    ) -> list[ToolEntry]:
        """Return catalog entries optionally filtered by server or read-only mode."""
        if server_name is not None:
            names = sorted(self._server_index.get(server_name, set()))
            entries = [self._entries[n] for n in names if n in self._entries]
        else:
            entries = [self._entries[n] for n in sorted(self._entries)]
        if read_only:
            return [e for e in entries if not e.mutating]
        return entries

    def _build_entry(self, server_name: str, tool: dict[str, Any]) -> ToolEntry | None:
        raw_name = str(tool.get("name", "")).strip()
        if not raw_name:
            return None
        qualified = sanitize_tool_name(server_name, raw_name)
        description = str(tool.get("description", "")).strip()
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}

        props = schema.get("properties")
        prop_keys = list(props.keys()) if isinstance(props, dict) else []
        req_raw = schema.get("required")
        required = tuple(str(r) for r in req_raw) if isinstance(req_raw, list) else ()
        required_set = set(required)
        optional = tuple(k for k in prop_keys if k not in required_set)

        annotations = tool.get("annotations")
        ann_dict = annotations if isinstance(annotations, dict) else None
        risk = classify_risk(raw_name, description, ann_dict)
        mutating = (risk != RiskLevel.R0) or is_mutating(raw_name)
        if ann_dict is not None and ann_dict.get("readOnlyHint") is True:
            mutating = False
            risk = RiskLevel.R0

        tag_tokens = set(_tokenize_identifier(f"{server_name} {raw_name} {description}"))
        for pk in prop_keys:
            tag_tokens.update(_tokenize_identifier(pk))
            if isinstance(props, dict) and isinstance(props.get(pk), dict):
                pdesc = props[pk].get("description")
                if isinstance(pdesc, str):
                    tag_tokens.update(_tokenize_identifier(pdesc))

        return ToolEntry(
            server_name=server_name,
            tool_name=raw_name,
            qualified_name=qualified,
            description=description,
            input_schema=schema,
            schema_hash=_canonical_schema_hash(tool),
            mutating=mutating,
            risk_level=risk,
            required_params=required,
            optional_params=optional,
            tags=tuple(sorted(tag_tokens)),
            raw=dict(tool),
        )

    def register_server_tools(
        self,
        server_name: str,
        tools: Sequence[dict[str, Any]],
    ) -> CatalogDiff:
        """Incrementally register or refresh all tools from a single MCP server."""
        previous_names = set(self._server_index.get(server_name, set()))
        seen_names: set[str] = set()
        added: list[str] = []
        updated: list[str] = []
        unchanged: list[str] = []

        for tool in tools:
            entry = self._build_entry(server_name, tool)
            if entry is None:
                continue
            qname = entry.qualified_name
            seen_names.add(qname)
            existing = self._entries.get(qname)
            if existing is None:
                self._entries[qname] = entry
                added.append(qname)
            elif existing.schema_hash != entry.schema_hash:
                self._entries[qname] = entry
                updated.append(qname)
            else:
                unchanged.append(qname)

        removed = sorted(previous_names - seen_names)
        for qname in removed:
            self._entries.pop(qname, None)

        self._server_index[server_name] = seen_names
        if added or updated or removed:
            self._version += 1

        return CatalogDiff(
            server_name=server_name,
            added=tuple(sorted(added)),
            updated=tuple(sorted(updated)),
            removed=tuple(removed),
            unchanged=tuple(sorted(unchanged)),
            catalog_hash=self.catalog_hash,
        )

    async def refresh_from_client(self, client: McpClient) -> CatalogDiff:
        """Fetch tools from an initialized McpClient and incrementally update the catalog."""
        tools = await client.list_tools()
        return self.register_server_tools(client.name, tools)

    def render_catalog_summary(
        self,
        entries: Sequence[ToolEntry] | None = None,
        *,
        max_lines: int = 40,
        max_desc_chars: int = 120,
    ) -> str:
        """Render compact '- {name}: {desc[:120]}' lines compatible with _discover_mcp."""
        target = list(entries) if entries is not None else self.list_entries()
        lines: list[str] = []
        for entry in target[:max_lines]:
            desc = entry.description.replace("\n", " ").strip()[:max_desc_chars]
            lines.append(f"- {entry.qualified_name}: {desc}")
        return "\n".join(lines)

    def measure_footprint(self, selected_entries: Sequence[ToolEntry] | None = None) -> CatalogFootprint:
        """Measure full JSON size, compact summary size, token estimate, and Python heap size."""
        entries = list(selected_entries) if selected_entries is not None else self.list_entries()
        raw_payload = [e.to_openai_tool_def() for e in entries]
        raw_bytes = len(
            json.dumps(raw_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        compact_text = self.render_catalog_summary(entries, max_lines=len(entries) or 1)
        compact_bytes = len(compact_text.encode("utf-8"))
        py_bytes = _deep_sizeof(entries)
        servers = {e.server_name for e in entries}

        return CatalogFootprint(
            tool_count=len(entries),
            server_count=len(servers),
            raw_json_bytes=raw_bytes,
            compact_summary_bytes=compact_bytes,
            estimated_full_tokens=max(1, raw_bytes // 4) if raw_bytes else 0,
            estimated_compact_tokens=max(1, compact_bytes // 4) if compact_bytes else 0,
            python_memory_bytes=py_bytes,
        )
