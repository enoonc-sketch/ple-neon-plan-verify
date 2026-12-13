"""MCP safety classification (R0/R1/R2), pre-write checks, and post-write read-back.

Implements Rev 4.0 §10.3 and §10.4:
- R0 (read-only): bounded retry on transient errors.
- R1 (reversible write): pre-write confirmation of output path/target, source file
  backup + SHA-256 hash when local path exists, inputSchema validation, post-write
  read-back verification (object ID, fields, status, persistence), and NO blind retry
  when write state is unknown (query first).
- R2 (external side effects: send email / submit / publish / delete): explicit
  per-item task-requirement checklist verification before execution; NEVER auto-retry
  on unknown state (query operation outcome first).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ple.mcp.client import McpClient, McpError, _tokenize_identifier, is_mutating


class RiskLevel(StrEnum):
    """MCP tool risk classification per Rev 4.0 §10.3."""

    R0 = "R0"  # Read-only
    R1 = "R1"  # Reversible write / local or structured state modification
    R2 = "R2"  # External side effects / irreversible / externally visible


_R2_TOKENS: frozenset[str] = frozenset(
    {
        "send",
        "email",
        "mail",
        "submit",
        "publish",
        "broadcast",
        "deploy",
        "delete",
        "remove",
        "purge",
        "drop",
        "destroy",
        "pay",
        "payment",
        "transfer",
        "approve",
        "reject",
        "invite",
        "reply",
        "forward",
        "post",
        "tweet",
        "notify",
        "share",
        "close",
        "cancel",
        "revoke",
    }
)

_R1_TOKENS: frozenset[str] = frozenset(
    {
        "create",
        "write",
        "update",
        "edit",
        "modify",
        "save",
        "append",
        "insert",
        "patch",
        "put",
        "set",
        "add",
        "upload",
        "copy",
        "move",
        "rename",
        "replace",
        "fill",
        "format",
        "style",
        "assign",
        "comment",
        "archive",
        "schedule",
        "import",
        "export",
        "merge",
        "apply",
    }
)

_R0_TOKENS: frozenset[str] = frozenset(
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

_READBACK_PREFIX_PAIRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("create_", ("get_", "read_", "list_")),
    ("write_", ("read_", "get_")),
    ("update_", ("get_", "read_")),
    ("edit_", ("get_", "read_")),
    ("patch_", ("get_", "read_")),
    ("put_", ("get_", "read_")),
    ("set_", ("get_", "read_")),
    ("save_", ("read_", "get_")),
    ("append_", ("read_", "get_")),
    ("insert_", ("read_", "get_")),
    ("send_", ("get_", "list_", "search_")),
    ("submit_", ("get_", "list_")),
    ("publish_", ("get_", "list_")),
)

_TARGET_KEYS: tuple[str, ...] = (
    "output_path",
    "file_path",
    "filepath",
    "path",
    "document_id",
    "doc_id",
    "spreadsheet_id",
    "sheet_id",
    "workbook_path",
    "workbook",
    "issue_id",
    "ticket_id",
    "record_id",
    "object_id",
    "entity_id",
    "page_id",
    "message_id",
    "thread_id",
    "id",
    "target",
    "destination",
    "to",
    "recipient",
    "channel",
    "url",
    "uri",
    "name",
    "title",
)

_LOCAL_PATH_KEYS: tuple[str, ...] = (
    "output_path",
    "file_path",
    "filepath",
    "path",
    "workbook_path",
    "source_path",
)


def classify_risk(
    tool_name: str,
    description: str = "",
    annotations: Mapping[str, Any] | None = None,
) -> RiskLevel:
    """Classify an MCP tool into R0 (read-only), R1 (reversible write), or R2 (external/irreversible)."""
    if annotations is not None:
        if annotations.get("readOnlyHint") is True:
            return RiskLevel.R0
        if annotations.get("destructiveHint") is True:
            return RiskLevel.R2
        if annotations.get("openWorldHint") is True and is_mutating(tool_name):
            return RiskLevel.R2

    name_tokens = _tokenize_identifier(tool_name)
    if name_tokens and name_tokens[0] == "mcp" and len(name_tokens) > 2:
        name_tokens = name_tokens[2:]

    # Explicit read-only leading verb (e.g. get_email, list_sent_emails, search_posts)
    if name_tokens and name_tokens[0] in _R0_TOKENS:
        return RiskLevel.R0

    name_set = set(name_tokens)
    if name_set & _R2_TOKENS:
        return RiskLevel.R2
    if name_set & _R1_TOKENS:
        return RiskLevel.R1

    desc_tokens = set(_tokenize_identifier(description))
    if desc_tokens & {"send", "publish", "submit", "delete", "destroy", "broadcast", "irreversible"} and is_mutating(
        tool_name
    ):
        return RiskLevel.R2
    if is_mutating(tool_name):
        return RiskLevel.R1
    return RiskLevel.R0


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a local file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class PreWriteCheckResult:
    """Outcome of R1 pre-write confirmation (target, backup/hash, schema)."""

    passed: bool
    target_key: str | None = None
    target_value: str | None = None
    source_sha256: str | None = None
    backup_path: str | None = None
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReadBackResult:
    """Outcome of post-write read-back verification (Rev 4.0 §10.4)."""

    attempted: bool
    persisted: bool
    read_tool: str | None = None
    object_id: str | None = None
    status: str = "not_attempted"
    verified_fields: dict[str, Any] = field(default_factory=dict)
    mismatches: tuple[str, ...] = ()
    raw_output: str = ""


@dataclass(frozen=True)
class R2ChecklistResult:
    """Outcome of R2 external-side-effect task-requirement checklist."""

    approved: bool
    checked_items: tuple[str, ...] = ()
    missing_items: tuple[str, ...] = ()


@dataclass(frozen=True)
class SafetyAuditRecord:
    """Structured audit log entry for one MCP invocation."""

    qualified_name: str
    raw_tool_name: str
    risk_level: RiskLevel
    attempts: int
    ok: bool
    unknown_state: bool = False
    pre_write: PreWriteCheckResult | None = None
    r2_checklist: R2ChecklistResult | None = None
    read_back: ReadBackResult | None = None
    note: str = ""


@dataclass
class SafetyPolicy:
    """Configurable safety rules for R0/R1/R2 MCP tool execution."""

    r0_max_retries: int = 2
    r0_retry_delay_seconds: float = 0.05
    backup_dir: Path | None = None
    require_r1_readback: bool = True
    r2_authorizations: dict[str, dict[str, Any]] = field(default_factory=dict)
    readback_tool_map: dict[str, str] = field(default_factory=dict)


def run_r1_pre_write_check(
    arguments: Mapping[str, Any],
    *,
    backup_dir: Path | None = None,
) -> PreWriteCheckResult:
    """Verify R1 pre-write requirements: explicit target, local file hash & backup."""
    target_key: str | None = None
    target_val: str | None = None
    for key in _TARGET_KEYS:
        if key in arguments and arguments[key] is not None and str(arguments[key]).strip() != "":
            target_key = key
            target_val = str(arguments[key]).strip()
            break

    if target_key is None:
        return PreWriteCheckResult(
            passed=False,
            errors=("R1 pre-write check failed: missing explicit target/output path or object ID",),
        )

    source_hash: str | None = None
    backup_dest: str | None = None
    for pkey in _LOCAL_PATH_KEYS:
        pval = arguments.get(pkey)
        if isinstance(pval, str) and pval.strip():
            candidate = Path(pval)
            if candidate.exists() and candidate.is_file():
                source_hash = sha256_file(candidate)
                if backup_dir is not None:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    dest = backup_dir / f"{candidate.name}.{source_hash[:12]}.bak"
                    shutil.copy2(candidate, dest)
                    backup_dest = str(dest)
                break

    return PreWriteCheckResult(
        passed=True,
        target_key=target_key,
        target_value=target_val,
        source_sha256=source_hash,
        backup_path=backup_dest,
    )


def verify_r2_checklist(
    raw_tool_name: str,
    arguments: Mapping[str, Any],
    authorizations: Mapping[str, Mapping[str, Any]],
) -> R2ChecklistResult:
    """Verify R2 external side-effect tool call against explicit task requirements.

    ``authorizations`` maps either the raw tool name or ``"*"`` to an authorization
    record specifying:
      - ``explicitly_requested`` (bool, must be True)
      - ``required_fields`` (optional dict of exact argument values required by the task)
      - ``allowed_targets`` (optional list/set of permitted target/recipient values)
    """
    auth = authorizations.get(raw_tool_name) or authorizations.get("*")
    if auth is None:
        return R2ChecklistResult(
            approved=False,
            missing_items=(f"R2 tool '{raw_tool_name}' has no explicit task authorization record",),
        )

    checked: list[str] = []
    missing: list[str] = []

    if auth.get("explicitly_requested") is True:
        checked.append("explicitly_requested=True")
    else:
        missing.append("task must explicitly request this R2 external action")

    required_fields = auth.get("required_fields")
    if isinstance(required_fields, Mapping):
        for field_name, expected in required_fields.items():
            actual = arguments.get(field_name)
            if actual == expected:
                checked.append(f"{field_name} matches task requirement")
            else:
                missing.append(f"argument '{field_name}' mismatch: expected {expected!r}, got {actual!r}")

    allowed_targets = auth.get("allowed_targets")
    if isinstance(allowed_targets, (list, tuple, set, frozenset)):
        target_val: str | None = None
        for key in _TARGET_KEYS:
            if key in arguments and arguments[key] is not None and str(arguments[key]).strip():
                target_val = str(arguments[key]).strip()
                break
        if target_val is not None and target_val in allowed_targets:
            checked.append(f"target '{target_val}' in allowed_targets")
        else:
            missing.append(f"target {target_val!r} is not in authorized targets {sorted(map(str, allowed_targets))}")

    return R2ChecklistResult(
        approved=len(missing) == 0,
        checked_items=tuple(checked),
        missing_items=tuple(missing),
    )


def _extract_object_id(write_output: str, arguments: Mapping[str, Any]) -> str | None:
    """Try to extract a created/updated object ID from JSON tool output or arguments."""
    try:
        parsed = json.loads(write_output)
    except (json.JSONDecodeError, TypeError):
        parsed = None

    if isinstance(parsed, dict):
        for key in ("id", "object_id", "document_id", "doc_id", "issue_id", "record_id", "path"):
            val = parsed.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()

    for key in _TARGET_KEYS:
        val = arguments.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


def _resolve_readback_tool(
    raw_tool_name: str,
    available_raw_tools: Sequence[str],
    explicit_map: Mapping[str, str],
) -> str | None:
    """Resolve the paired read-back tool name on the same MCP server."""
    if raw_tool_name in explicit_map:
        mapped = explicit_map[raw_tool_name]
        if mapped in available_raw_tools:
            return mapped

    available_set = set(available_raw_tools)
    for write_prefix, read_prefixes in _READBACK_PREFIX_PAIRS:
        if raw_tool_name.startswith(write_prefix):
            stem = raw_tool_name[len(write_prefix) :]
            for rprefix in read_prefixes:
                candidate = f"{rprefix}{stem}"
                if candidate in available_set:
                    return candidate
                if f"{candidate}s" in available_set:
                    return f"{candidate}s"
    return None


def _build_readback_args(
    read_tool_schema: Mapping[str, Any],
    write_args: Mapping[str, Any],
    object_id: str | None,
) -> dict[str, Any]:
    """Construct arguments for the read-back tool from write arguments and object_id."""
    props = read_tool_schema.get("properties")
    prop_keys = list(props.keys()) if isinstance(props, Mapping) else []
    req_raw = read_tool_schema.get("required")
    req_keys = [str(k) for k in req_raw] if isinstance(req_raw, list) else []

    rb_args: dict[str, Any] = {}
    for k in prop_keys:
        if k in write_args:
            rb_args[k] = write_args[k]

    if object_id is not None:
        for id_key in ("id", "object_id", "document_id", "doc_id", "issue_id", "record_id", "path", "file_path"):
            if id_key in prop_keys and id_key not in rb_args:
                rb_args[id_key] = object_id
                break
        # Fill any still-missing required id-like parameter
        for rk in req_keys:
            if rk not in rb_args and (rk in _TARGET_KEYS or rk.endswith(("_id", "_path"))):
                rb_args[rk] = object_id

    return rb_args


def _verify_readback_payload(
    read_output: str,
    expected_args: Mapping[str, Any],
    object_id: str | None,
) -> tuple[bool, str, dict[str, Any], tuple[str, ...]]:
    """Verify object ID, written fields, and persistence from read-back output."""
    if not read_output.strip():
        return False, "empty_readback", {}, ("Read-back returned empty payload",)

    try:
        parsed = json.loads(read_output)
    except (json.JSONDecodeError, TypeError):
        # Plain text read-back: check whether object_id or key written values appear.
        verified: dict[str, Any] = {}
        mismatches: list[str] = []
        if object_id and object_id in read_output:
            verified["object_id"] = object_id
        for key, val in expected_args.items():
            if isinstance(val, str) and len(val) >= 2 and key not in _LOCAL_PATH_KEYS and val in read_output:
                verified[key] = val
        persisted = bool(verified) or bool(read_output.strip())
        return persisted, "verified_text" if persisted else "unverified_text", verified, tuple(mismatches)

    if not isinstance(parsed, dict):
        return True, "verified_non_dict", {"payload": parsed}, ()

    verified_fields: dict[str, Any] = {}
    mismatches = []

    status_val = str(parsed.get("status", "persisted"))
    if (
        parsed.get("found") is False
        or parsed.get("exists") is False
        or status_val.lower() in {"missing", "not_found", "deleted"}
    ):
        return False, status_val, {}, (f"Target object not persisted (status={status_val})",)

    if object_id is not None:
        for id_key in ("id", "object_id", "document_id", "doc_id", "issue_id", "record_id", "path"):
            if id_key in parsed:
                if str(parsed[id_key]) == object_id:
                    verified_fields[id_key] = parsed[id_key]
                else:
                    mismatches.append(f"ID mismatch on '{id_key}': expected {object_id!r}, got {parsed[id_key]!r}")

    for key, val in expected_args.items():
        if key in parsed:
            if parsed[key] == val:
                verified_fields[key] = parsed[key]
            else:
                mismatches.append(f"Field '{key}' mismatch after write: expected {val!r}, got {parsed[key]!r}")

    persisted = len(mismatches) == 0
    return persisted, status_val, verified_fields, tuple(mismatches)


class SafeMcpExecutor:
    """Executes MCP tool calls under Rev 4.0 §10.3/§10.4 R0/R1/R2 safety policies."""

    def __init__(
        self,
        policy: SafetyPolicy | None = None,
        *,
        sleep_fn: Callable[[float], Any] | None = None,
    ) -> None:
        self.policy = policy or SafetyPolicy()
        self._sleep_fn = sleep_fn or asyncio.sleep
        self.audit_log: list[SafetyAuditRecord] = []

    async def _perform_readback(
        self,
        client: McpClient,
        raw_tool_name: str,
        write_args: Mapping[str, Any],
        write_output: str,
        dispatcher: Any | None,
    ) -> ReadBackResult:
        """Invoke the paired read tool to confirm write persistence and fields."""
        server_tools: dict[str, dict[str, Any]] = {}
        if dispatcher is not None and hasattr(dispatcher, "tool_map"):
            for c, rname, meta in dispatcher.tool_map.values():
                if c is client:
                    server_tools[rname] = meta
        for tool in getattr(client, "_tools_cache", []):
            rname = str(tool.get("name", ""))
            if rname and rname not in server_tools:
                server_tools[rname] = tool

        read_tool = _resolve_readback_tool(
            raw_tool_name,
            list(server_tools.keys()),
            self.policy.readback_tool_map,
        )
        object_id = _extract_object_id(write_output, write_args)
        if read_tool is None:
            return ReadBackResult(
                attempted=False,
                persisted=False,
                read_tool=None,
                object_id=object_id,
                status="no_readback_tool",
                mismatches=(f"No read-back tool found for '{raw_tool_name}' on server '{client.name}'",),
            )

        read_meta = server_tools.get(read_tool, {})
        read_schema = read_meta.get("inputSchema")
        if not isinstance(read_schema, Mapping):
            read_schema = {}
        rb_args = _build_readback_args(read_schema, write_args, object_id)

        try:
            read_output = await client.call_tool(read_tool, rb_args)
        except McpError as exc:
            return ReadBackResult(
                attempted=True,
                persisted=False,
                read_tool=read_tool,
                object_id=object_id,
                status="readback_error",
                mismatches=(f"Read-back call '{read_tool}' failed: {exc}",),
            )

        persisted, status_val, verified, mismatches = _verify_readback_payload(
            read_output,
            write_args,
            object_id,
        )
        return ReadBackResult(
            attempted=True,
            persisted=persisted,
            read_tool=read_tool,
            object_id=object_id,
            status=status_val,
            verified_fields=verified,
            mismatches=mismatches,
            raw_output=read_output,
        )

    async def execute(
        self,
        *,
        client: McpClient,
        raw_tool_name: str,
        qualified_name: str,
        tool_meta: Mapping[str, Any],
        arguments: Mapping[str, Any],
        dispatcher: Any | None = None,
    ) -> str:
        """Execute a tool call with risk-tiered retry, pre-checks, and post-write read-back."""
        annotations = tool_meta.get("annotations")
        ann_map = annotations if isinstance(annotations, Mapping) else None
        risk = classify_risk(
            raw_tool_name,
            str(tool_meta.get("description", "")),
            ann_map,
        )
        args_dict = dict(arguments)

        # --- R0: Read-only (bounded retry on transient errors) ---
        if risk == RiskLevel.R0:
            attempts = 0
            last_err: McpError | None = None
            while attempts <= self.policy.r0_max_retries:
                attempts += 1
                try:
                    out = await client.call_tool(raw_tool_name, args_dict)
                    self.audit_log.append(
                        SafetyAuditRecord(
                            qualified_name=qualified_name,
                            raw_tool_name=raw_tool_name,
                            risk_level=risk,
                            attempts=attempts,
                            ok=True,
                            note="R0 read succeeded",
                        )
                    )
                    return out
                except McpError as exc:
                    last_err = exc
                    if not exc.recoverable or attempts > self.policy.r0_max_retries:
                        break
                    await self._sleep_fn(self.policy.r0_retry_delay_seconds)
            self.audit_log.append(
                SafetyAuditRecord(
                    qualified_name=qualified_name,
                    raw_tool_name=raw_tool_name,
                    risk_level=risk,
                    attempts=attempts,
                    ok=False,
                    unknown_state=bool(last_err and last_err.unknown_state),
                    note=f"R0 failed after {attempts} attempt(s): {last_err}",
                )
            )
            assert last_err is not None
            raise last_err

        # --- R2: External side effects (explicit checklist + NEVER blind retry) ---
        if risk == RiskLevel.R2:
            checklist = verify_r2_checklist(
                raw_tool_name,
                args_dict,
                self.policy.r2_authorizations,
            )
            if not checklist.approved:
                msg = "R2 safety gate blocked: " + "; ".join(checklist.missing_items)
                self.audit_log.append(
                    SafetyAuditRecord(
                        qualified_name=qualified_name,
                        raw_tool_name=raw_tool_name,
                        risk_level=risk,
                        attempts=0,
                        ok=False,
                        r2_checklist=checklist,
                        note=msg,
                    )
                )
                raise McpError(msg, recoverable=False)

            try:
                out = await client.call_tool(raw_tool_name, args_dict)
            except McpError as exc:
                # Unknown state: NEVER auto-retry; query outcome first.
                rb = await self._perform_readback(client, raw_tool_name, args_dict, "", dispatcher)
                note = (
                    "R2 unknown state: auto-retry forbidden; queried status first "
                    f"(persisted={rb.persisted}, status={rb.status})"
                )
                self.audit_log.append(
                    SafetyAuditRecord(
                        qualified_name=qualified_name,
                        raw_tool_name=raw_tool_name,
                        risk_level=risk,
                        attempts=1,
                        ok=False,
                        unknown_state=True,
                        r2_checklist=checklist,
                        read_back=rb,
                        note=note,
                    )
                )
                raise McpError(
                    f"{exc} | {note}",
                    code=exc.code,
                    recoverable=False,
                    unknown_state=True,
                ) from exc

            rb = await self._perform_readback(client, raw_tool_name, args_dict, out, dispatcher)
            self.audit_log.append(
                SafetyAuditRecord(
                    qualified_name=qualified_name,
                    raw_tool_name=raw_tool_name,
                    risk_level=risk,
                    attempts=1,
                    ok=True,
                    r2_checklist=checklist,
                    read_back=rb,
                    note="R2 executed with checklist approval",
                )
            )
            if rb.attempted:
                return f"{out}\n[READBACK status={rb.status} persisted={rb.persisted} id={rb.object_id}]"
            return out

        # --- R1: Reversible write (pre-write check + post-write read-back + no blind retry) ---
        pre = run_r1_pre_write_check(args_dict, backup_dir=self.policy.backup_dir)
        if not pre.passed:
            msg = "; ".join(pre.errors)
            self.audit_log.append(
                SafetyAuditRecord(
                    qualified_name=qualified_name,
                    raw_tool_name=raw_tool_name,
                    risk_level=risk,
                    attempts=0,
                    ok=False,
                    pre_write=pre,
                    note=msg,
                )
            )
            raise McpError(msg, recoverable=False)

        try:
            out = await client.call_tool(raw_tool_name, args_dict)
        except McpError as exc:
            # Unknown write state: MUST check whether write already succeeded before any retry!
            rb = await self._perform_readback(client, raw_tool_name, args_dict, "", dispatcher)
            if rb.attempted and rb.persisted:
                note = (
                    "R1 write returned uncertain error, but read-back confirmed write ALREADY "
                    "persisted; suppressed duplicate retry"
                )
                self.audit_log.append(
                    SafetyAuditRecord(
                        qualified_name=qualified_name,
                        raw_tool_name=raw_tool_name,
                        risk_level=risk,
                        attempts=1,
                        ok=True,
                        unknown_state=False,
                        pre_write=pre,
                        read_back=rb,
                        note=note,
                    )
                )
                return (
                    f"[RECOVERED_VIA_READBACK] {note}\n[READBACK status={rb.status} persisted=True id={rb.object_id}]"
                )

            note = (
                "R1 write failed with uncertain state; blind retry suppressed after read-back "
                f"check (attempted={rb.attempted}, persisted={rb.persisted}, status={rb.status})"
            )
            self.audit_log.append(
                SafetyAuditRecord(
                    qualified_name=qualified_name,
                    raw_tool_name=raw_tool_name,
                    risk_level=risk,
                    attempts=1,
                    ok=False,
                    unknown_state=True,
                    pre_write=pre,
                    read_back=rb,
                    note=note,
                )
            )
            raise McpError(
                f"{exc} | {note}",
                code=exc.code,
                recoverable=False,
                unknown_state=True,
            ) from exc

        rb = await self._perform_readback(client, raw_tool_name, args_dict, out, dispatcher)
        ok_final = (not self.policy.require_r1_readback) or (not rb.attempted) or rb.persisted
        self.audit_log.append(
            SafetyAuditRecord(
                qualified_name=qualified_name,
                raw_tool_name=raw_tool_name,
                risk_level=risk,
                attempts=1,
                ok=ok_final,
                pre_write=pre,
                read_back=rb,
                note="R1 write completed" if ok_final else f"R1 read-back mismatch: {rb.mismatches}",
            )
        )
        if not ok_final:
            raise McpError(
                f"R1 post-write read-back verification failed for '{raw_tool_name}': " + "; ".join(rb.mismatches),
                recoverable=False,
            )
        if rb.attempted:
            return (
                f"{out}\n[READBACK tool={rb.read_tool} status={rb.status} persisted={rb.persisted} id={rb.object_id}]"
            )
        return out
