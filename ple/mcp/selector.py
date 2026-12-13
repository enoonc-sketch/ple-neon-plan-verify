"""Two-stage MCP tool selector, pre-call inputSchema validator, and Precision@N evaluator.

Implements Rev 4.0 §10.2 and §10.4:
- Stage 1 (coarse filter): filters catalog entries by WorkItem title/description +
  plan-level TaskPlan.discipline (honoring D2 gap G-1 where WorkItem dicts have
  only id/title/description/depends_on and no per-item discipline), operation mode
  (read-only / write / risk tiers), and inputSchema satisfiability.
- Stage 2 (fine ranking): BM25-weighted ranking over tool name, description,
  parameter schema, and server name, returning top N=8 exact schemas.
- Pre-call argument validator: intercepts missing required fields, wrong JSON Schema
  types, enum/bound violations before sending over HTTP, returning diagnostic errors.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ple.mcp.catalog import ToolCatalog, ToolEntry
from ple.mcp.client import _tokenize_identifier
from ple.mcp.safety import RiskLevel

DEFAULT_STAGE1_LIMIT = 40
DEFAULT_TOP_N = 8

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "by",
        "with",
        "from",
        "and",
        "or",
        "is",
        "are",
        "be",
        "as",
        "it",
        "this",
        "that",
        "all",
        "into",
        "using",
        "use",
    }
)

# Domain synonym expansion to bridge Chinese/English engineering WorkItems to MCP tool names.
_SYNONYM_MAP: dict[str, tuple[str, ...]] = {
    "word": ("docx", "document", "doc", "paragraph", "report"),
    "docx": ("word", "document", "doc", "report"),
    "excel": ("xlsx", "spreadsheet", "sheet", "workbook", "cell"),
    "xlsx": ("excel", "spreadsheet", "sheet", "workbook", "cell"),
    "spreadsheet": ("excel", "sheet", "cell", "workbook", "csv"),
    "email": ("mail", "gmail", "message", "inbox", "send"),
    "mail": ("email", "message", "inbox", "send"),
    "issue": ("ticket", "jira", "bug", "task", "tracker"),
    "ticket": ("issue", "jira", "bug", "task"),
    "calendar": ("event", "schedule", "meeting", "appointment"),
    "schedule": ("calendar", "event", "meeting", "witness"),
    "cad": ("dwg", "dxf", "drawing", "bim", "ifc"),
    "ifc": ("bim", "model", "building", "element", "cad"),
    "pdf": ("document", "report", "page", "extract"),
    "slide": ("slides", "presentation", "pptx", "deck"),
    "pptx": ("slides", "presentation", "deck"),
    "file": ("filesystem", "path", "read", "write", "directory"),
    "report": ("document", "docx", "word", "pdf", "write"),
    "electrical": ("power", "load", "cable", "panel", "circuit", "voltage"),
    "civil": ("soil", "settlement", "foundation", "geotech", "survey"),
    "mep": ("hvac", "duct", "pipe", "routing", "chiller", "crah"),
    "structural": ("beam", "column", "load", "steel", "concrete", "frame"),
    "fire": ("fds", "smoke", "sprinkler", "safety", "evacuation"),
}

_CJK_KEYWORD_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("邮件", ("email", "mail", "message", "send")),
    ("发送", ("send", "post", "submit")),
    ("报告", ("report", "document", "docx", "word")),
    ("文档", ("document", "doc", "docx", "word")),
    ("表格", ("spreadsheet", "excel", "sheet", "cell", "table")),
    ("工作簿", ("workbook", "excel", "spreadsheet", "sheet")),
    ("日程", ("calendar", "schedule", "event")),
    ("会议", ("meeting", "calendar", "event")),
    ("工单", ("issue", "ticket", "task")),
    ("缺陷", ("issue", "bug", "ticket")),
    ("图纸", ("drawing", "cad", "dwg", "ifc")),
    ("模型", ("ifc", "bim", "model")),
    ("文件", ("file", "path", "read", "write")),
    ("目录", ("directory", "folder", "list")),
    ("搜索", ("search", "find", "query")),
    ("查询", ("query", "get", "search", "read")),
    ("读取", ("read", "get", "fetch")),
    ("写入", ("write", "update", "create", "save")),
    ("修改", ("update", "edit", "modify", "patch")),
    ("创建", ("create", "new", "add")),
    ("删除", ("delete", "remove")),
    ("发布", ("publish", "submit", "post")),
    ("电气", ("electrical", "power", "load", "panel")),
    ("土建", ("civil", "settlement", "foundation", "soil")),
    ("暖通", ("mep", "hvac", "duct", "pipe")),
    ("结构", ("structural", "beam", "load", "concrete")),
    ("消防", ("fire", "smoke", "sprinkler", "fds")),
)


def _extract_query_tokens(text: str) -> list[str]:
    """Extract normalized English + mapped CJK tokens with domain synonym expansion."""
    raw_tokens = [t for t in _tokenize_identifier(text) if t not in _STOPWORDS]
    expanded: list[str] = list(raw_tokens)

    for cjk, eng_terms in _CJK_KEYWORD_MAP:
        if cjk in text:
            expanded.extend(eng_terms)

    # Also keep individual CJK characters/bigrams if present for exact Chinese tool descriptions.
    expanded.extend(re.findall(r"[\u4e00-\u9fff]+", text))

    extra: list[str] = []
    for tok in list(expanded):
        if tok in _SYNONYM_MAP:
            extra.extend(_SYNONYM_MAP[tok])
    expanded.extend(extra)
    return expanded


@dataclass(frozen=True)
class ValidationResult:
    """Result of pre-call inputSchema argument validation."""

    valid: bool
    errors: tuple[str, ...] = ()


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "null":
        return value is None
    return True


def _validate_value(path: str, value: Any, prop_schema: Mapping[str, Any], errors: list[str]) -> None:
    expected_type = prop_schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_json_type(value, expected_type):
            errors.append(
                f"parameter '{path}' expected type '{expected_type}', got {type(value).__name__} ({value!r})"
            )
            return
    elif isinstance(expected_type, list):
        valid_types = [t for t in expected_type if isinstance(t, str)]
        if valid_types and not any(_matches_json_type(value, t) for t in valid_types):
            errors.append(
                f"parameter '{path}' expected one of types {valid_types}, got {type(value).__name__}"
            )
            return

    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and value not in enum_vals:
        errors.append(f"parameter '{path}' value {value!r} not in allowed enum {enum_vals!r}")

    if isinstance(value, str):
        min_len = prop_schema.get("minLength")
        max_len = prop_schema.get("maxLength")
        if isinstance(min_len, int) and len(value) < min_len:
            errors.append(f"parameter '{path}' length {len(value)} < minLength {min_len}")
        if isinstance(max_len, int) and len(value) > max_len:
            errors.append(f"parameter '{path}' length {len(value)} > maxLength {max_len}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = prop_schema.get("minimum")
        maximum = prop_schema.get("maximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            errors.append(f"parameter '{path}' value {value} < minimum {minimum}")
        if isinstance(maximum, (int, float)) and value > maximum:
            errors.append(f"parameter '{path}' value {value} > maximum {maximum}")

    if isinstance(value, list):
        items_schema = prop_schema.get("items")
        if isinstance(items_schema, Mapping):
            for idx, elem in enumerate(value):
                _validate_value(f"{path}[{idx}]", elem, items_schema, errors)

    if isinstance(value, dict):
        nested_res = validate_tool_arguments(prop_schema, value, _prefix=f"{path}.")
        if not nested_res.valid:
            errors.extend(nested_res.errors)


def validate_tool_arguments(
    schema: Mapping[str, Any],
    arguments: Mapping[str, Any] | None,
    *,
    _prefix: str = "",
) -> ValidationResult:
    """Validate MCP tool call arguments against its JSON Schema before sending.

    Detects:
    - Non-object arguments
    - Missing required fields
    - Type mismatches (including bool vs int)
    - Enum, string length, numeric bound, array item, and nested object violations
    - Disallowed additionalProperties when ``additionalProperties: false``
    """
    if arguments is None:
        args: Mapping[str, Any] = {}
    elif not isinstance(arguments, Mapping):
        return ValidationResult(
            valid=False,
            errors=(f"arguments must be an object/dict, got {type(arguments).__name__}",),
        )
    else:
        args = arguments

    errors: list[str] = []
    props = schema.get("properties")
    prop_map: Mapping[str, Any] = props if isinstance(props, Mapping) else {}

    required = schema.get("required")
    if isinstance(required, list):
        for req_key in required:
            if not isinstance(req_key, str):
                continue
            if req_key not in args or args[req_key] is None:
                errors.append(f"missing required parameter '{_prefix}{req_key}'")

    if schema.get("additionalProperties") is False and prop_map:
        for key in args:
            if key not in prop_map:
                errors.append(f"unexpected parameter '{_prefix}{key}' (additionalProperties=false)")

    for key, val in args.items():
        prop_schema = prop_map.get(key)
        if isinstance(prop_schema, Mapping):
            _validate_value(f"{_prefix}{key}", val, prop_schema, errors)

    return ValidationResult(valid=len(errors) == 0, errors=tuple(errors))


def is_schema_satisfiable(
    entry: ToolEntry,
    available_inputs: set[str] | None = None,
) -> bool:
    """Check whether a tool's inputSchema is structurally valid and satisfiable.

    - Rejects schemas whose ``required`` lists a property with an unsupported/broken
      type or empty ``enum: []``.
    - If ``available_inputs`` is provided (e.g. known context/argument keys), requires
      that every required parameter either matches an available input or has a default.
    """
    schema = entry.input_schema
    if schema.get("type") not in (None, "object"):
        return False

    props = schema.get("properties")
    prop_map: Mapping[str, Any] = props if isinstance(props, Mapping) else {}

    for req in entry.required_params:
        pschema = prop_map.get(req)
        if isinstance(pschema, Mapping):
            enum_vals = pschema.get("enum")
            if isinstance(enum_vals, list) and len(enum_vals) == 0:
                return False
            if (
                available_inputs is not None
                and req not in available_inputs
                and "default" not in pschema
            ):
                return False
        elif available_inputs is not None and req not in available_inputs:
            return False

    return True


@dataclass(frozen=True)
class SelectionResult:
    """Result of two-stage MCP tool selection."""

    selected: tuple[ToolEntry, ...]
    stage1_candidates: int
    total_catalog_tools: int
    scores: dict[str, float]

    def to_openai_tool_defs(self) -> list[dict[str, Any]]:
        return [entry.to_openai_tool_def() for entry in self.selected]


@dataclass(frozen=True)
class BenchmarkCase:
    """Single human-labeled WorkItem–Tool evaluation case for Precision@N."""

    case_id: str
    work_item: dict[str, Any]
    plan_discipline: str
    expected_tools: tuple[str, ...]
    operation_filter: str = "all"


class ToolSelector:
    """Two-stage MCP tool selector (Stage 1 coarse filter -> Stage 2 BM25 top-N)."""

    def __init__(
        self,
        *,
        stage1_limit: int = DEFAULT_STAGE1_LIMIT,
        default_top_n: int = DEFAULT_TOP_N,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
    ) -> None:
        self.stage1_limit = stage1_limit
        self.default_top_n = default_top_n
        self.bm25_k1 = bm25_k1
        self.bm25_b = bm25_b

    def _build_query_text(
        self,
        *,
        work_item: Mapping[str, Any] | None = None,
        instruction: str = "",
        plan_discipline: str = "",
    ) -> str:
        """Build query text using WorkItem title/description + plan-level discipline (G-1 safe)."""
        parts: list[str] = []
        if work_item is not None:
            title = str(work_item.get("title", "")).strip()
            desc = str(work_item.get("description", "")).strip()
            if title:
                # Repeat title once to give WorkItem title slightly higher term weight.
                parts.append(title)
                parts.append(title)
            if desc:
                parts.append(desc)
        if plan_discipline.strip():
            parts.append(plan_discipline.strip())
        if instruction.strip():
            parts.append(instruction.strip())
        return " ".join(parts)

    def stage1_filter(
        self,
        catalog: ToolCatalog,
        *,
        work_item: Mapping[str, Any] | None = None,
        instruction: str = "",
        plan_discipline: str = "",
        operation_filter: str = "all",
        allowed_risk_levels: set[RiskLevel] | None = None,
        available_inputs: set[str] | None = None,
    ) -> list[ToolEntry]:
        """Stage 1: coarse filter by operation mode, schema satisfiability, and lexical overlap."""
        entries = catalog.list_entries()
        filtered: list[ToolEntry] = []

        for entry in entries:
            if operation_filter == "read_only" and entry.mutating:
                continue
            if operation_filter == "write" and not entry.mutating:
                continue
            if allowed_risk_levels is not None and entry.risk_level not in allowed_risk_levels:
                continue
            if not is_schema_satisfiable(entry, available_inputs=available_inputs):
                continue
            filtered.append(entry)

        if len(filtered) <= self.stage1_limit:
            return filtered

        query_tokens = set(
            _extract_query_tokens(
                self._build_query_text(
                    work_item=work_item,
                    instruction=instruction,
                    plan_discipline=plan_discipline,
                )
            )
        )
        if not query_tokens:
            return filtered[: self.stage1_limit]

        scored: list[tuple[int, str, ToolEntry]] = []
        for entry in filtered:
            overlap = len(query_tokens & set(entry.tags))
            scored.append((overlap, entry.qualified_name, entry))

        scored.sort(key=lambda item: (-item[0], item[1]))
        matched = [item[2] for item in scored if item[0] > 0]
        if matched:
            return matched[: self.stage1_limit]
        return [item[2] for item in scored[: self.stage1_limit]]

    def _entry_weighted_tokens(self, entry: ToolEntry) -> list[str]:
        """Build field-weighted token bag for BM25 Stage-2 ranking."""
        name_toks = _tokenize_identifier(entry.tool_name)
        server_toks = _tokenize_identifier(entry.server_name)
        desc_toks = [t for t in _tokenize_identifier(entry.description) if t not in _STOPWORDS]
        param_toks: list[str] = []
        for p in entry.required_params + entry.optional_params:
            param_toks.extend(_tokenize_identifier(p))
        # Field boosts: tool_name x3, server_name x2, description x1, params x1
        return (name_toks * 3) + (server_toks * 2) + desc_toks + param_toks

    def select(
        self,
        catalog: ToolCatalog,
        *,
        work_item: Mapping[str, Any] | None = None,
        instruction: str = "",
        plan_discipline: str = "",
        top_n: int | None = None,
        operation_filter: str = "all",
        allowed_risk_levels: set[RiskLevel] | None = None,
        available_inputs: set[str] | None = None,
    ) -> SelectionResult:
        """Run full two-stage retrieval and return top-N (default 8) tools with BM25 scores."""
        limit = self.default_top_n if top_n is None else top_n
        total_count = len(catalog)
        if limit <= 0 or total_count == 0:
            return SelectionResult(
                selected=(),
                stage1_candidates=0,
                total_catalog_tools=total_count,
                scores={},
            )

        candidates = self.stage1_filter(
            catalog,
            work_item=work_item,
            instruction=instruction,
            plan_discipline=plan_discipline,
            operation_filter=operation_filter,
            allowed_risk_levels=allowed_risk_levels,
            available_inputs=available_inputs,
        )
        if not candidates:
            return SelectionResult(
                selected=(),
                stage1_candidates=0,
                total_catalog_tools=total_count,
                scores={},
            )

        query_text = self._build_query_text(
            work_item=work_item,
            instruction=instruction,
            plan_discipline=plan_discipline,
        )
        raw_query_tokens = [t for t in _tokenize_identifier(query_text) if t not in _STOPWORDS]
        expanded_query_tokens = _extract_query_tokens(query_text)
        query_tf = Counter(expanded_query_tokens)
        direct_tokens = set(raw_query_tokens)

        docs: list[list[str]] = [self._entry_weighted_tokens(c) for c in candidates]
        n_docs = len(docs)
        avg_dl = sum(len(d) for d in docs) / max(n_docs, 1)

        df: Counter[str] = Counter()
        for doc in docs:
            for term in set(doc):
                df[term] += 1

        ranked: list[tuple[float, str, ToolEntry]] = []
        for entry, doc in zip(candidates, docs, strict=True):
            dl = len(doc) or 1
            tf = Counter(doc)
            score = 0.0
            for term, q_weight in query_tf.items():
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                denom = freq + self.bm25_k1 * (1.0 - self.bm25_b + self.bm25_b * (dl / max(avg_dl, 1.0)))
                term_score = idf * ((freq * (self.bm25_k1 + 1.0)) / denom)
                # Direct query token matches outweigh synonym-expanded tokens.
                boost = 1.35 if term in direct_tokens else 0.65
                score += term_score * boost * min(q_weight, 3)

            # Bonus when the tool's exact stem appears in the raw query.
            name_toks = set(_tokenize_identifier(entry.tool_name))
            exact_hits = len(direct_tokens & name_toks)
            if exact_hits:
                score += 0.5 * exact_hits

            ranked.append((round(score, 6), entry.qualified_name, entry))

        ranked.sort(key=lambda item: (-item[0], item[1]))
        top_items = ranked[:limit]
        scores_map = {qname: sc for sc, qname, _ in top_items}
        selected_entries = tuple(entry for _, _, entry in top_items)

        return SelectionResult(
            selected=selected_entries,
            stage1_candidates=len(candidates),
            total_catalog_tools=total_count,
            scores=scores_map,
        )


def evaluate_precision_at_n(
    selector: ToolSelector,
    catalog: ToolCatalog,
    cases: Sequence[BenchmarkCase],
    *,
    top_n: int = DEFAULT_TOP_N,
) -> dict[str, float]:
    """Evaluate Precision@1, Precision@3, Precision@N, Recall@N, and HitRate@N."""
    if not cases:
        return {
            "cases": 0.0,
            "precision_at_1": 0.0,
            "precision_at_3": 0.0,
            "precision_at_n": 0.0,
            "recall_at_n": 0.0,
            "hit_rate_at_n": 0.0,
        }

    p1_sum = 0.0
    p3_sum = 0.0
    pn_sum = 0.0
    recall_sum = 0.0
    hits = 0

    for case in cases:
        res = selector.select(
            catalog,
            work_item=case.work_item,
            plan_discipline=case.plan_discipline,
            top_n=top_n,
            operation_filter=case.operation_filter,
        )
        expected = set(case.expected_tools)
        predicted = [e.tool_name for e in res.selected]

        if predicted and predicted[0] in expected:
            p1_sum += 1.0
        top3 = predicted[:3]
        if top3:
            p3_sum += sum(1 for t in top3 if t in expected) / len(top3)
        if predicted:
            pn_sum += sum(1 for t in predicted if t in expected) / len(predicted)

        matched = sum(1 for t in predicted if t in expected)
        if expected:
            recall_sum += matched / len(expected)
        if matched > 0:
            hits += 1

    count = float(len(cases))
    return {
        "cases": count,
        "precision_at_1": round(p1_sum / count, 4),
        "precision_at_3": round(p3_sum / count, 4),
        "precision_at_n": round(pn_sum / count, 4),
        "recall_at_n": round(recall_sum / count, 4),
        "hit_rate_at_n": round(hits / count, 4),
    }
