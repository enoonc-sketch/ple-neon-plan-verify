"""Contract-driven deliverable final check (WP2-5, Rev 3.0 section 5.1,
module M-08 -- this module lives in ``ple.quality``; ``ple.artifact_check``
is only a thin re-export shim so existing imports keep working).

``ArtifactFinalizer`` checks every deliverable in a ``TaskPlan`` against
the files the worker actually produced in the session workdir, and builds
an honest final message from the results: a deliverable that is missing,
empty, in the wrong format, unreadable/empty-shell, or missing a required
section is reported as NOT completed, never as done.

Rules:

- Standard library only, no new dependencies, no API keys anywhere.
- Read-only: every check runs through ``session.exec`` and never writes.
- All paths are relative to the session workdir (``exec`` runs ``bash -c``
  there); paths are shell-quoted before use.
- Any exception raised during a check is never silently ignored: it is
  recorded as an explicit error and fails the deliverable.
"""

from __future__ import annotations

import ast
import csv
import io
import json
import re
import shlex
import zipfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass

__all__ = [
    "CheckResult",
    "ArtifactFinalizer",
    "build_final_message",
    "check_routing_evidence",
    "build_failure_report",
    "can_finish",
]


_FORMAT_TOKENS = {
    "pdf": ("PDF",),
    "xlsx": ("Zip", "Excel", "Microsoft", "OOXML", "OpenDocument"),
    "docx": ("Zip", "Word", "Microsoft", "OOXML", "OpenDocument"),
    "pptx": ("Zip", "PowerPoint", "Microsoft", "OOXML"),
    "csv": ("text", "ASCII", "CSV", "Unicode", "UTF-8"),
    "md": ("text", "ASCII", "Unicode", "UTF-8", "Markdown"),
    "txt": ("text", "ASCII", "Unicode", "UTF-8"),
    "json": ("text", "ASCII", "JSON", "Unicode", "UTF-8"),
    "py": ("text", "ASCII", "Python", "Unicode", "UTF-8"),
    "zip": ("Zip",),
    "png": ("PNG",),
    "dxf": ("text", "ASCII", "AutoCAD", "DXF", "Drawing Exchange"),
    "ifc": ("text", "ASCII", "Unicode", "UTF-8"),
}

_TEXT_FORMATS = {"csv", "md", "txt", "json", "dxf", "ifc", "py"}
_SINGLE_VALUE_FORMATS = {
    "txt", "text", "json", "yaml", "yml", "xml", "tsv",
    "scalar", "value", "number", "string",
}
_OOXML_FORMATS = {"xlsx", "docx", "pptx"}

_FORMAT_ALIASES = {
    "markdown": "md",
    "text": "txt",
    "excel": "xlsx",
    "word": "docx",
    "powerpoint": "pptx",
    "python": "py",
}

_ROUTING_KEYWORDS_RE = re.compile(
    r"\b(rout(?:e|ing|ed)|pipe|piping|duct|ductwork|mep|conduit|cable\s*tray|"
    r"clash(?:es)?|collision(?:s)?|clearance|connect(?:ed|ivity)|disconnect(?:ed)?|"
    r"branch(?:es)?|trunk|manifold|network)\b|"
    r"(路由|管线|管道|风管|桥架|碰撞|净距|连通|断连)",
    re.IGNORECASE,
)

_PLACEHOLDER_RE = re.compile(
    r"^(?:todo|tbd|fixme|placeholder|coming\s+soon|not\s+implemented|wip|n/?a|\.{3,}|待补充|占位)[\s.:!-]*$",
    re.IGNORECASE,
)

_SELF_PASS_CLAIM_RE = re.compile(
    r"(全部完成|自检通过|全部通过|均已通过|all\s+(?:checks?|deliverables?)\s+passed|"
    r"self[- ]?check\s+passed|100%\s+complete)",
    re.IGNORECASE,
)


def _normalize_format(fmt: str | None) -> str:
    key = (fmt or "").strip().lower().lstrip(".")
    return _FORMAT_ALIASES.get(key, key)


def _infer_format(path: str, fmt: str | None) -> str:
    norm = _normalize_format(fmt)
    if norm:
        return norm
    if "." in (path or ""):
        return _normalize_format(path.rsplit(".", 1)[-1])
    return ""


def _parse_ls_size(output: str, path: str, notes: list[str]) -> int | None:
    lines = [ln for ln in output.splitlines() if ln.strip()]
    if not lines:
        return None
    if lines[0].startswith("total"):
        notes.append(f"path is a directory, not a file: {path}")
        return 0
    parts = lines[0].split()
    if len(parts) < 5:
        return None
    try:
        return int(parts[4])
    except ValueError:
        return None


def _ooxml_extract_command(quoted_path: str) -> str:
    # Attribute values must survive extraction: an xlsx worksheet name
    # lives only in workbook.xml as <sheet name="WEIGHTS" .../>, so
    # stripping whole tags made sheet-name rubric sections invisible
    # and unfixable by renaming/adding sheets (ple-batch-1226b
    # T28/T29: sheets existed, gate still reported them missing).
    code = (
        "import sys, zipfile, re, html; "
        "z = zipfile.ZipFile(sys.argv[-1]); "
        "xmls = [z.read(n).decode('utf-8', 'replace') "
        "for n in z.namelist() if n.endswith('.xml')]; "
        "q = chr(34); "
        "attrs = ' '.join(a for x in xmls "
        "for a in re.findall('=' + q + '([^' + q + ']*)' + q, x)); "
        "text = ' '.join(re.sub('<[^>]+>', ' ', x) for x in xmls); "
        "sys.stdout.write(html.unescape(attrs + ' ' + text))"
    )
    return f'python3 -c "{code}" -- {quoted_path}'


def _parse_check_command(fmt: str, quoted_path: str) -> str | None:
    if fmt == "ifc":
        code = (
            "import sys, re; "
            "txt = open(sys.argv[-1], 'r', encoding='utf-8', errors='replace').read(); "
            "ents = re.findall(r'^\s*#\d+\s*=\s*[A-Z0-9_]+\s*\(', txt, re.M); "
            "has_header = 'ISO-10303-21' in txt or 'HEADER;' in txt or 'DATA;' in txt; "
            "print(f'OK:{len(ents)}' if (has_header and len(ents) > 0) else f'FAIL:ifc_entities={len(ents)},header={has_header}')"
        )
        return f'python3 -c "{code}" -- {quoted_path}'
    if fmt == "xlsx":
        code = (
            "import sys, zipfile, xml.etree.ElementTree as ET; "
            "z = zipfile.ZipFile(sys.argv[-1]); "
            "sheets = [n for n in z.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')]; "
            "cells = 0; "
            "\n"
            "for s in sheets:\n"
            "  root = ET.fromstring(z.read(s))\n"
            "  cells += sum(1 for el in root.iter() if el.tag.endswith('}c') or el.tag == 'c')\n"
            "print(f'OK:sheets={len(sheets)},cells={cells}' if (sheets and cells > 0) else f'FAIL:sheets={len(sheets)},cells={cells}')"
        )
        return f"python3 -c {shlex.quote(code)} -- {quoted_path}"
    if fmt == "json":
        code = (
            "import sys, json; "
            "data = json.load(open(sys.argv[-1], 'r', encoding='utf-8')); "
            "empty = (data is None) or (isinstance(data, (dict, list, str)) and len(data) == 0); "
            "print('FAIL:json_empty_shell' if empty else 'OK:json')"
        )
        return f"python3 -c {shlex.quote(code)} -- {quoted_path}"
    if fmt == "csv":
        code = (
            "import sys, csv; "
            "rows = [r for r in csv.reader(open(sys.argv[-1], 'r', encoding='utf-8', errors='replace', newline='')) if any(c.strip() for c in r)]; "
            "print(f'OK:rows={len(rows)}' if len(rows) >= 2 else f'FAIL:csv_rows={len(rows)}')"
        )
        return f"python3 -c {shlex.quote(code)} -- {quoted_path}"
    if fmt == "py":
        code = (
            "import sys, ast; "
            "src = open(sys.argv[-1], 'r', encoding='utf-8').read(); "
            "tree = ast.parse(src, filename=sys.argv[-1]); "
            "compile(tree, sys.argv[-1], 'exec'); "
            "stmts = [n for n in tree.body if not (isinstance(n, ast.Pass) or (isinstance(n, ast.Expr) and isinstance(getattr(n, 'value', None), ast.Constant) and isinstance(n.value.value, str)))]; "
            "print(f'OK:stmts={len(stmts)}' if stmts else 'FAIL:py_empty_shell')"
        )
        return f"python3 -c {shlex.quote(code)} -- {quoted_path}"
    if fmt in ("md", "txt", "dxf"):
        code = (
            "import sys, re; "
            "txt = open(sys.argv[-1], 'r', encoding='utf-8', errors='replace').read(); "
            "lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]; "
            "ph = re.compile(r'^(?:todo|tbd|fixme|placeholder|coming\s+soon|not\s+implemented|wip|n/?a|\.{3,}|待补充|占位)[\s.:!-]*$', re.I); "
            "real = [ln for ln in lines if not ph.match(ln)]; "
            "print(f'OK:lines={len(real)}' if real else 'FAIL:placeholder_or_empty')"
        )
        return f"python3 -c {shlex.quote(code)} -- {quoted_path}"
    return None


@dataclass
class CheckResult:
    """Outcome of checking one deliverable against the workdir."""

    path: str
    exists: bool
    non_empty: bool
    format_ok: bool
    sections_found: list[str] = field(default_factory=list)
    sections_missing: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    parse_ok: bool = True
    check_error: str | None = None

    @property
    def passed(self) -> bool:
        return (
            self.exists
            and self.non_empty
            and self.format_ok
            and self.parse_ok
            and not self.check_error
            and not self.sections_missing
        )


class ArtifactFinalizer:
    """Check a plan's deliverables against the files in the workdir."""

    def __init__(self, session, plan):
        self.session = session
        self.plan = plan

    async def check_all(self) -> list[CheckResult]:
        results = []
        for deliverable in self.plan.deliverables:
            path = getattr(deliverable, "path", "<unknown>")
            try:
                results.append(await self._check_one(deliverable))
            except Exception as exc:
                err_msg = f"check exception ({type(exc).__name__}): {exc}"
                results.append(
                    CheckResult(
                        path=str(path),
                        exists=False,
                        non_empty=False,
                        format_ok=False,
                        parse_ok=False,
                        check_error=err_msg,
                        notes=[err_msg],
                    )
                )
        return results

    async def _check_one(self, deliverable) -> CheckResult:
        path = deliverable.path
        fmt = _infer_format(path, getattr(deliverable, "format", ""))
        required = list(getattr(deliverable, "required_sections", []) or [])
        notes: list[str] = []
        quoted = shlex.quote(path)

        ls_res = await self.session.exec(f"ls -l -- {quoted}")
        if ls_res["exit_code"] != 0:
            notes.append(f"file not found: {path}")
            return CheckResult(
                path=path,
                exists=False,
                non_empty=False,
                format_ok=True,
                parse_ok=False,
                notes=notes,
            )
        size = _parse_ls_size(ls_res["output"], path, notes)
        if size is None:
            notes.append(f"could not determine size from ls output: {path}")
            non_empty = False
        else:
            non_empty = size > 0

        format_ok = await self._check_format(fmt, quoted, notes)
        parse_ok = True
        if non_empty and format_ok:
            parse_ok = await self._check_parseable(fmt, quoted, notes)
        elif not non_empty:
            parse_ok = False

        found, missing, section_notes = await self._check_sections(
            path, fmt, required
        )
        notes.extend(section_notes)

        return CheckResult(
            path=path,
            exists=True,
            non_empty=non_empty,
            format_ok=format_ok,
            sections_found=found,
            sections_missing=missing,
            notes=notes,
            parse_ok=parse_ok,
        )

    async def _check_parseable(
        self, fmt: str, quoted_path: str, notes: list[str]
    ) -> bool:
        cmd = _parse_check_command(fmt, quoted_path)
        if cmd is None:
            return True
        res = await self.session.exec(cmd)
        output = (res.get("output") or "").strip()
        if res["exit_code"] == 127 or "command not found" in output.lower():
            notes.append(f"parse check warning: python3 unavailable for {fmt}")
            return True
        if res["exit_code"] != 0:
            exit_code = res["exit_code"]
            notes.append(f"parse error ({fmt}): {output or f'exit {exit_code}'}")
            return False
        if output.startswith("FAIL:"):
            notes.append(f"incomplete/empty-shell ({fmt}): {output[5:]}")
            return False
        if output.startswith("OK:"):
            return True
        notes.append(f"parse check inconclusive ({fmt}): {output}")
        return False

    async def _check_format(self, fmt: str, quoted_path: str, notes: list[str]) -> bool:
        expected = _FORMAT_TOKENS.get(fmt)
        if expected is None:
            notes.append(f"format check skipped: unknown format '{fmt}'")
            return True
        res = await self.session.exec(f"file --brief -- {quoted_path}")
        output = (res.get("output") or "").strip()
        if res["exit_code"] == 127 or "command not found" in output.lower():
            notes.append("format check skipped: no file command")
            return True
        if res["exit_code"] != 0:
            notes.append(f"format check failed to run: {output}")
            return False
        lowered = output.lower()
        if any(tok.lower() in lowered for tok in expected):
            return True
        if await self._magic_ok(fmt, quoted_path):
            notes.append(
                f"format ok by magic bytes ({fmt}); file said: {output}"
            )
            return True
        notes.append(
            f"format mismatch: expected {fmt} "
            f"({'/'.join(expected)}), got: {output}"
        )
        return False

    async def _magic_ok(self, fmt: str, quoted_path: str) -> bool:
        res = await self.session.exec(
            f"head -c 512 -- {quoted_path} | od -An -tx1 | tr -d ' \n'"
        )
        hex_head = (res.get("output") or "").strip().lower()
        if not hex_head:
            return False
        if fmt in ("xlsx", "docx", "pptx", "zip"):
            return hex_head.startswith("504b0304")
        if fmt == "pdf":
            return hex_head.startswith("25504446")
        if fmt == "png":
            return hex_head.startswith("89504e47")
        if fmt in ("csv", "md", "txt", "json", "dxf", "ifc", "py"):
            try:
                raw = bytes.fromhex(hex_head)
            except ValueError:
                return False
            if b"\x00" in raw:
                return False
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                return False
            return True
        return False

    async def _check_sections(self, path: str, fmt: str, required: list[str]):
        sections = [s for s in required if s and s.strip()]
        if not sections:
            return [], [], []
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if fmt in _SINGLE_VALUE_FORMATS or ext in _SINGLE_VALUE_FORMATS:
            return [], [], ["section check skipped: single-value deliverable"]
        quoted = shlex.quote(path)
        if fmt in _TEXT_FORMATS:
            return await self._grep_sections(quoted, sections, None)
        extract = await self._resolve_extractor(fmt, quoted)
        if extract is None:
            return [], [], ["section check skipped: no text extractor"]
        return await self._grep_sections(quoted, sections, extract)

    async def _grep_sections(self, quoted_path: str, sections: list[str], extract: str | None):
        # 2026-12-22: normalized matching, aligned with the delivery
        # gate. Exact grep -F on tag-stripped OOXML text missed real
        # headings split across runs ("1." + "Executive Summary" as
        # separate runs -> extra spaces) and headings containing "&"
        # (XML-escaped as &amp;), so gate-cleared deliverables failed
        # the final check with every section "missing" (T07/T16).
        # Compare alphanumeric/CJK-only forms; also accept a heading
        # whose leading section number is auto-numbering, not text.
        if extract is None:
            cmd = f"head -c 1048576 -- {quoted_path}"
        else:
            cmd = f"{extract} 2>/dev/null | head -c 1048576"
        res = await self.session.exec(cmd)
        text = res.get("output") or ""
        if not text and res["exit_code"] != 0:
            return [], list(sections), [
                f"section search failed: extract exit {res['exit_code']}"
            ]

        def _norm(value: str) -> str:
            return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value.lower())

        body = _norm(text)
        found, missing = [], []
        for section in sections:
            needle = _norm(section)
            unnumbered = re.sub(r"^\d+", "", needle)
            if needle and (needle in body or (unnumbered and unnumbered in body)):
                found.append(section)
            else:
                missing.append(section)
        return found, missing, []

    async def _resolve_extractor(self, fmt: str, quoted_path: str) -> str | None:
        if fmt == "pdf":
            candidates = [
                f"pdftotext -- {quoted_path} -",
                f"strings -- {quoted_path}",
            ]
        elif fmt in _OOXML_FORMATS:
            candidates = [
                _ooxml_extract_command(quoted_path),
                f"strings -- {quoted_path}",
            ]
        else:
            return None
        for cmd in candidates:
            probe = await self.session.exec(
                f"{cmd} 2>/dev/null | head -c 1 | wc -c"
            )
            if probe["exit_code"] == 0 and probe["output"].strip() == "1":
                return cmd
        return None

    @staticmethod
    def _failure_reasons(result: CheckResult) -> list[str]:
        reasons = []
        if result.check_error:
            reasons.append(result.check_error)
        if not result.exists and not result.check_error:
            reasons.append("file not found")
        elif result.exists and not result.non_empty:
            reasons.append("file is empty")
        if result.exists:
            for note in result.notes:
                if (
                    note.startswith("format mismatch:")
                    or note.startswith("parse error")
                    or note.startswith("incomplete/empty-shell")
                    or note.startswith("parse check inconclusive")
                ):
                    reasons.append(note)
        if result.sections_missing:
            reasons.append(
                "missing sections: " + ", ".join(result.sections_missing)
            )
        return reasons

    def build_final_message(
        self,
        worker_summary: str,
        results: list[CheckResult],
        gate_errors: list[dict[str, Any]] | None = None,
        failure_report: str | None = None,
    ) -> str:
        lines = ["Deliverables:"]
        failed = []
        for result in results:
            if result.passed:
                lines.append(f"- {result.path}: PASS")
            else:
                reasons = self._failure_reasons(result)
                detail = "; ".join(reasons) if reasons else "check failed"
                lines.append(f"- {result.path}: FAIL ({detail})")
                failed.append((result, detail))
        if not results:
            lines.append("- (no deliverables listed in the plan)")

        extra_errors = list(gate_errors or [])
        has_errors = bool(failed or extra_errors)
        raw_summary = (worker_summary or "").strip()

        lines.append("")
        lines.append("Worker summary:")
        lines.append(raw_summary or "(no worker summary)")

        if has_errors:
            lines.append("")
            if raw_summary and _SELF_PASS_CLAIM_RE.search(raw_summary):
                lines.append(
                    "Gate override: worker summary claimed completion/self-check pass, "
                    "but integrity gate found unresolved error(s)."
                )
            lines.append("Not completed:")
            for result, detail in failed:
                lines.append(f"- {result.path}: {detail}")
            for err in extra_errors:
                code = err.get("code", "GATE_ERROR")
                msg = err.get("message", str(err))
                lines.append(f"- [{code}] {msg}")
            if failure_report and failure_report.strip():
                lines.append("")
                lines.append(failure_report.strip())
        elif results:
            lines.append("")
            lines.append("All deliverables passed their final checks.")
        return "\n".join(lines)


def _plan_requires_routing_evidence(plan: Any) -> bool:
    if plan is None:
        return False
    chunks: list[str] = []
    if isinstance(plan, str):
        chunks.append(plan)
    elif isinstance(plan, dict):
        chunks.append(json.dumps(plan, ensure_ascii=False))
    else:
        for attr in ("summary", "objective", "title", "description", "task", "notes"):
            val = getattr(plan, attr, None)
            if val:
                chunks.append(str(val))
        for d in getattr(plan, "deliverables", None) or []:
            chunks.append(str(getattr(d, "path", "")))
            chunks.append(str(getattr(d, "format", "")))
            chunks.append(str(getattr(d, "verification", "")))
            for sec in getattr(d, "required_sections", None) or []:
                chunks.append(str(sec))
        for step in getattr(plan, "steps", None) or []:
            chunks.append(str(step))
    return bool(_ROUTING_KEYWORDS_RE.search(" ".join(chunks)))


def _extract_metrics_from_obj(obj: Any, prefix: str = "") -> dict[str, Any]:
    """Recursively extract generic connectivity, clash, and clearance metrics."""
    out: dict[str, Any] = {
        "systems": {},
        "clashes": [],
        "clearances": [],
    }
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            full_key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                if any(tok in kl for tok in ("clash", "collision", "overlap", "conflict")):
                    out["clashes"].append((full_key, float(v)))
                elif "clearance" in kl:
                    out["clearances"].append((full_key, float(v)))
                elif "disconnected" in kl:
                    out["systems"][full_key] = "disconnected" if v > 0 else "connected"
            elif isinstance(v, bool):
                if "disconnect" in kl:
                    out["systems"][full_key] = "disconnected" if v else "connected"
                elif "connect" in kl:
                    out["systems"][full_key] = "connected" if v else "disconnected"
            elif isinstance(v, str):
                vl = v.strip().lower()
                if vl in ("connected", "disconnected"):
                    out["systems"][full_key] = vl
                elif "disconnected" in vl:
                    out["systems"][full_key] = "disconnected"
                elif "connected" in vl and "not connected" not in vl:
                    out["systems"][full_key] = "connected"
                elif "not connected" in vl:
                    out["systems"][full_key] = "disconnected"
            elif isinstance(v, (dict, list)):
                sub = _extract_metrics_from_obj(v, full_key)
                out["systems"].update(sub["systems"])
                out["clashes"].extend(sub["clashes"])
                out["clearances"].extend(sub["clearances"])
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            sub = _extract_metrics_from_obj(item, f"{prefix}[{idx}]")
            out["systems"].update(sub["systems"])
            out["clashes"].extend(sub["clashes"])
            out["clearances"].extend(sub["clearances"])
    return out


def _extract_metrics_from_text(text: str, source_label: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "systems": {},
        "clashes": [],
        "clearances": [],
    }
    if not text:
        return out
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            return _extract_metrics_from_obj(parsed, source_label)
        except Exception:
            pass

    for m in re.finditer(
        r"([A-Za-z0-9_一-鿿/-]{1,40})\s*[:=]\s*(connected|disconnected)\b",
        text,
        re.IGNORECASE,
    ):
        sys_name = m.group(1).strip()
        status = m.group(2).strip().lower()
        out["systems"][f"{source_label}:{sys_name}"] = status

    if not out["systems"]:
        if re.search(r"\bdisconnected\b|断连", text, re.IGNORECASE):
            out["systems"][f"{source_label}:status"] = "disconnected"
        elif re.search(r"\bconnected\b|全部连通|已连通", text, re.IGNORECASE):
            out["systems"][f"{source_label}:status"] = "connected"

    for m in re.finditer(
        r"(?:clash(?:es|_count)?|collision(?:s|_count)?|碰撞(?:数|次数)?)\s*[:=]?\s*(-?\d+(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    ):
        out["clashes"].append((f"{source_label}:clash", float(m.group(1))))

    for m in re.finditer(
        r"(?:min_?clearance|clearance|最小净距|净距)\s*[:=]?\s*(-?\d+(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    ):
        out["clearances"].append((f"{source_label}:clearance", float(m.group(1))))

    return out


def _extract_metrics(data: Any, source_label: str) -> dict[str, Any]:
    if data is None:
        return {"systems": {}, "clashes": [], "clearances": []}
    if isinstance(data, (dict, list)):
        return _extract_metrics_from_obj(data, source_label)
    return _extract_metrics_from_text(str(data), source_label)


def check_routing_evidence(
    plan: Any,
    ledger: Any,
    deliverable_contents: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Verify connectivity, clash, and clearance evidence for routing tasks.

    Prefers verifiable deliverable content over ledger self-reports and
    reports discrepancies explicitly. Returns ``(issues, notes)``.
    """
    issues: list[dict[str, Any]] = []
    notes: list[str] = []
    requires_routing = _plan_requires_routing_evidence(plan)

    ledger_m = _extract_metrics(ledger, "ledger")
    content_m: dict[str, Any] = {"systems": {}, "clashes": [], "clearances": []}
    verified_sources: list[str] = []

    for path, content in (deliverable_contents or {}).items():
        if content is None:
            continue
        sub = _extract_metrics(content, str(path))
        if sub["systems"] or sub["clashes"] or sub["clearances"]:
            verified_sources.append(str(path))
            content_m["systems"].update(sub["systems"])
            content_m["clashes"].extend(sub["clashes"])
            content_m["clearances"].extend(sub["clearances"])

    if verified_sources:
        notes.append(
            "Deliverable content verified for routing/clash metrics: "
            + ", ".join(verified_sources)
        )
    elif requires_routing:
        notes.append(
            "Content-level routing/clash verification unavailable; "
            "relying on ledger evidence only."
        )

    # Discrepancy check: deliverable content overrides ledger self-report
    if content_m["clashes"] and ledger_m["clashes"]:
        content_max_clash = max(v for _, v in content_m["clashes"])
        ledger_max_clash = max(v for _, v in ledger_m["clashes"])
        if content_max_clash != ledger_max_clash:
            issues.append({
                "severity": "error",
                "code": "DG_CLASH_CONTENT_MISMATCH",
                "message": (
                    f"Ledger reported clash={ledger_max_clash:g}, but deliverable "
                    f"content shows clash={content_max_clash:g} (content takes precedence)."
                ),
            })

    content_has_disc = any(v == "disconnected" for v in content_m["systems"].values())
    ledger_has_disc = any(v == "disconnected" for v in ledger_m["systems"].values())
    if content_has_disc and ledger_m["systems"] and not ledger_has_disc:
        issues.append({
            "severity": "error",
            "code": "DG_CONNECTIVITY_CONTENT_MISMATCH",
            "message": (
                "Ledger reported all systems connected, but deliverable content "
                "shows disconnected system(s) (content takes precedence)."
            ),
        })

    # Effective metrics: prefer content when present, else ledger
    eff_systems = content_m["systems"] or ledger_m["systems"]
    eff_clashes = content_m["clashes"] or ledger_m["clashes"]
    eff_clearances = content_m["clearances"] or ledger_m["clearances"]

    if not requires_routing and not (eff_systems or eff_clashes or eff_clearances):
        return issues, notes

    if requires_routing and not eff_systems:
        issues.append({
            "severity": "error",
            "code": "DG_CONNECTIVITY_MISSING",
            "message": (
                "Routing task requires explicit connected/disconnected status per "
                "system in ledger or deliverable content, but none was found."
            ),
        })

    if requires_routing and not eff_clashes:
        issues.append({
            "severity": "error",
            "code": "DG_CLASH_RECORD_MISSING",
            "message": (
                "Routing/clash task requires explicit numeric clash/collision "
                "self-check value; missing record cannot be treated as 0 clashes."
            ),
        })

    disconnected = [k for k, v in eff_systems.items() if v == "disconnected"]
    if disconnected:
        issues.append({
            "severity": "error",
            "code": "DG_SYSTEM_DISCONNECTED",
            "message": (
                f"{len(disconnected)} disconnected system(s) detected: "
                + ", ".join(disconnected)
            ),
        })

    bad_clashes = [(k, v) for k, v in eff_clashes if v > 0]
    if bad_clashes:
        detail = ", ".join(f"{k}={v:g}" for k, v in bad_clashes)
        issues.append({
            "severity": "error",
            "code": "DG_CLASH_POSITIVE",
            "message": f"Non-zero clash/collision count detected ({detail}); must be 0.",
        })

    bad_clearances = [(k, v) for k, v in eff_clearances if v < 0]
    if bad_clearances:
        detail = ", ".join(f"{k}={v:g}" for k, v in bad_clearances)
        issues.append({
            "severity": "error",
            "code": "DG_CLEARANCE_NEGATIVE",
            "message": f"Negative clearance detected ({detail}); must be >= 0.",
        })

    return issues, notes


def build_failure_report(
    check_results: list[CheckResult] | None = None,
    gate_errors: list[dict[str, Any]] | None = None,
    gate_warnings: list[str] | None = None,
    repair_round: int = 0,
    max_repair_rounds: int = 0,
) -> str:
    """Build a structured, non-empty failure report detailing unresolved gaps."""
    failed_files = [r for r in (check_results or []) if not r.passed]
    errors = list(gate_errors or [])
    warnings = list(gate_warnings or [])

    if not failed_files and not errors:
        return ""

    total_errors = len(failed_files) + len(errors)
    lines = [
        "=== FAILURE REPORT (INCOMPLETE DELIVERY) ===",
        f"Status: FAILED ({total_errors} unresolved error(s); "
        f"repair rounds: {repair_round}/{max_repair_rounds})",
    ]
    if failed_files:
        lines.append("Failed deliverables:")
        for res in failed_files:
            reasons = ArtifactFinalizer._failure_reasons(res)
            detail = "; ".join(reasons) if reasons else "check failed"
            lines.append(f"- {res.path}: {detail}")
    if errors:
        lines.append("Failed integrity gate checks:")
        for err in errors:
            code = err.get("code", "GATE_ERROR")
            msg = err.get("message", str(err))
            lines.append(f"- [{code}] {msg}")
    if warnings:
        lines.append("Warnings / verification notes:")
        for w in warnings:
            lines.append(f"- {w}")
    lines.append(
        "Required to pass: resolve all listed error(s) and re-run integrity checks."
    )
    return "\n".join(lines)


def can_finish(
    gate_errors: list[Any],
    repair_round: int = 0,
    max_repair_rounds: int = 0,
    failure_report: str | None = None,
) -> bool:
    """Completion predicate: finish only when error_count == 0, OR when
    the repair round limit is reached AND a non-empty failure report has
    been generated."""
    if len(gate_errors) == 0:
        return True
    limit_reached = (max_repair_rounds > 0 and repair_round >= max_repair_rounds)
    has_report = bool(failure_report and str(failure_report).strip())
    return bool(limit_reached and has_report)


def build_final_message(
    worker_summary,
    results,
    gate_errors=None,
    failure_report=None,
):
    """Builds the honest final message without a session or plan."""
    return ArtifactFinalizer(None, None).build_final_message(
        worker_summary,
        results,
        gate_errors=gate_errors,
        failure_report=failure_report,
    )
