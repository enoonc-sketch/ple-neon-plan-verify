"""Per-type local deliverable verification, requirement traceability, and finalize gate.

Pure local file verification using the Python standard library plus lazy imports
of already-installed ``openpyxl`` and ``python-docx`` (if a dependency is
unavailable, that format degrades cleanly to ``NOT_VERIFIABLE`` instead of
crashing). No session exec, no model calls, and no network access.
"""

from __future__ import annotations

import csv
import json
import math
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = [
    "TraceStatus",
    "RequirementTraceRow",
    "DeliverableCheck",
    "verify_deliverable",
    "verify_email_state",
    "trace_finalize_gate",
    "build_final_message_v2",
]

_FORMAT_ALIASES: dict[str, str] = {
    "markdown": "md",
    "text": "txt",
    "excel": "xlsx",
    "word": "docx",
    "yml": "yaml",
}

_EXAGGERATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\ball\s+checks\s+passed\b", re.IGNORECASE),
    re.compile(r"\ball\s+deliverables\s+passed\b", re.IGNORECASE),
    re.compile(r"全部通过"),
    re.compile(r"所有检查(?:均|都)?已?通过"),
)

_PERSISTENCE_EVIDENCE_KEYS: tuple[str, ...] = (
    "persisted",
    "sent",
    "message_id",
    "persisted_id",
    "sent_at",
    "ticket_id",
)


class TraceStatus(StrEnum):
    """Verification status for a requirement trace row or deliverable check."""

    PASS = "PASS"
    FAIL = "FAIL"
    PARTIAL = "PARTIAL"
    NOT_VERIFIABLE = "NOT_VERIFIABLE"


@dataclass(frozen=True)
class RequirementTraceRow:
    """Traceability record linking one requirement to deliverable evidence."""

    requirement_id: str
    source_span: str
    deliverable_id: str
    location_in_deliverable: str
    evidence_ids: tuple[str, ...]
    verifier_check_id: str
    status: TraceStatus
    mandatory: bool = True
    limitation: str = ""

    def __post_init__(self) -> None:
        if self.status is TraceStatus.PARTIAL and not self.limitation.strip():
            raise ValueError(
                f"RequirementTraceRow {self.requirement_id!r} with status PARTIAL "
                "must provide a non-empty limitation."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement_id": self.requirement_id,
            "source_span": self.source_span,
            "deliverable_id": self.deliverable_id,
            "location_in_deliverable": self.location_in_deliverable,
            "evidence_ids": list(self.evidence_ids),
            "verifier_check_id": self.verifier_check_id,
            "status": self.status.value,
            "mandatory": self.mandatory,
            "limitation": self.limitation,
        }


@dataclass(frozen=True)
class DeliverableCheck:
    """Structured outcome of verifying a single deliverable or state record."""

    path: str
    format: str
    status: TraceStatus
    checks: tuple[str, ...] = ()
    findings: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "status": self.status.value,
            "checks": list(self.checks),
            "findings": list(self.findings),
            "evidence": self.evidence,
        }


def _normalize_format(fmt: str | None, path: Path) -> str:
    raw = fmt if fmt is not None else path.suffix
    key = (raw or "").strip().lower().lstrip(".")
    return _FORMAT_ALIASES.get(key, key)


def _check_sections_in_text(
    text: str, required_sections: Sequence[str]
) -> tuple[list[str], list[str]]:
    lowered = text.lower()
    found: list[str] = []
    missing: list[str] = []
    for sec in required_sections:
        if not sec or not sec.strip():
            continue
        if sec.strip().lower() in lowered:
            found.append(sec)
        else:
            missing.append(sec)
    return found, missing


def _values_match(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if not (math.isfinite(float(actual)) and math.isfinite(float(expected))):
            return False
        return math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=1e-9)
    return bool(actual == expected)


def _verify_docx(
    p: Path,
    required_sections: Sequence[str],
) -> DeliverableCheck:
    checks: list[str] = ["zip_structure"]
    findings: list[str] = []
    if not zipfile.is_zipfile(p):
        return DeliverableCheck(
            path=str(p),
            format="docx",
            status=TraceStatus.FAIL,
            checks=tuple(checks),
            findings=("DOCX file is not a valid ZIP archive.",),
            evidence={"zip_valid": False},
        )
    try:
        import docx
    except ImportError:
        return DeliverableCheck(
            path=str(p),
            format="docx",
            status=TraceStatus.NOT_VERIFIABLE,
            checks=tuple(checks),
            findings=("python-docx is not installed; cannot inspect DOCX body.",),
            evidence={"zip_valid": True},
        )

    checks.append("docx_open")
    try:
        doc = docx.Document(str(p))
    except Exception as exc:  # noqa: BLE001
        return DeliverableCheck(
            path=str(p),
            format="docx",
            status=TraceStatus.FAIL,
            checks=tuple(checks),
            findings=(f"python-docx failed to open file: {exc}",),
            evidence={"zip_valid": True},
        )

    para_texts = [para.text for para in doc.paragraphs]
    table_texts: list[str] = []
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                table_texts.append(cell.text)
    full_text = "\n".join(para_texts + table_texts)
    checks.append("docx_structure_counts")
    evidence: dict[str, Any] = {
        "zip_valid": True,
        "paragraph_count": len(doc.paragraphs),
        "table_count": len(doc.tables),
    }

    if required_sections:
        checks.append("required_sections")
        found, missing = _check_sections_in_text(full_text, required_sections)
        evidence["sections_found"] = found
        evidence["sections_missing"] = missing
        if missing:
            findings.append("Missing required sections: " + ", ".join(missing))

    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="docx",
        status=status,
        checks=tuple(checks),
        findings=tuple(findings),
        evidence=evidence,
    )


def _extract_pdf_text_stdlib(raw: bytes) -> str:
    """Best-effort stdlib text extraction from uncompressed PDF text objects."""
    chunks: list[str] = []
    for match in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw):
        token = match.group(1)
        try:
            chunks.append(token.decode("latin-1"))
        except Exception:  # noqa: BLE001
            continue
    for arr_match in re.finditer(rb"\[(.*?)\]\s*TJ", raw, re.DOTALL):
        for str_match in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr_match.group(1)):
            try:
                chunks.append(str_match.group(1).decode("latin-1"))
            except Exception:  # noqa: BLE001
                continue
    return " ".join(c.strip() for c in chunks if c.strip())


def _verify_pdf(
    p: Path,
    required_sections: Sequence[str],
) -> DeliverableCheck:
    raw = p.read_bytes()
    checks: list[str] = ["pdf_header"]
    findings: list[str] = []
    if not raw.startswith(b"%PDF-"):
        return DeliverableCheck(
            path=str(p),
            format="pdf",
            status=TraceStatus.FAIL,
            checks=tuple(checks),
            findings=("Missing %PDF- header.",),
            evidence={"has_pdf_header": False},
        )

    checks.append("pdf_page_count")
    page_matches = re.findall(rb"/Type\s*/Page\b(?!s)", raw)
    page_count = len(page_matches)
    if page_count == 0:
        count_match = re.search(rb"/Count\s+(\d+)", raw)
        if count_match:
            page_count = int(count_match.group(1))

    checks.append("pdf_text_extract")
    extracted = _extract_pdf_text_stdlib(raw)
    evidence: dict[str, Any] = {
        "has_pdf_header": True,
        "page_count": page_count,
        "extracted_chars": len(extracted),
    }

    if not extracted.strip():
        findings.append(
            "PDF text could not be extracted with stdlib parser; content not fully verified."
        )
        return DeliverableCheck(
            path=str(p),
            format="pdf",
            status=TraceStatus.PARTIAL,
            checks=tuple(checks),
            findings=tuple(findings),
            evidence=evidence,
        )

    if required_sections:
        checks.append("required_sections")
        found, missing = _check_sections_in_text(extracted, required_sections)
        evidence["sections_found"] = found
        evidence["sections_missing"] = missing
        if missing:
            findings.append("Missing required sections: " + ", ".join(missing))

    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="pdf",
        status=status,
        checks=tuple(checks),
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_xlsx(
    p: Path,
    required_sections: Sequence[str],
    expected: Mapping[str, Any] | None,
) -> DeliverableCheck:
    checks: list[str] = []
    findings: list[str] = []
    try:
        import openpyxl
    except ImportError:
        return DeliverableCheck(
            path=str(p),
            format="xlsx",
            status=TraceStatus.NOT_VERIFIABLE,
            checks=(),
            findings=("openpyxl is not installed; cannot inspect XLSX workbook.",),
            evidence={},
        )

    checks.append("xlsx_dual_open")
    try:
        wb_f = openpyxl.load_workbook(p, data_only=False)
        wb_v = openpyxl.load_workbook(p, data_only=True)
    except Exception as exc:  # noqa: BLE001
        return DeliverableCheck(
            path=str(p),
            format="xlsx",
            status=TraceStatus.FAIL,
            checks=tuple(checks),
            findings=(f"openpyxl failed to open workbook: {exc}",),
            evidence={},
        )

    try:
        checks.append("xlsx_sheet_structure")
        checks.append("xlsx_formula_cache")
        sheet_info: dict[str, Any] = {}
        formula_count = 0
        uncached_formulas: list[str] = []
        text_tokens: list[str] = []

        for name in wb_f.sheetnames:
            ws_f = wb_f[name]
            ws_v = wb_v[name]
            text_tokens.append(name)
            headers: list[str] = []
            for row in ws_f.iter_rows(min_row=1, max_row=1, values_only=True):
                headers = ["" if c is None else str(c) for c in row]
            sheet_info[name] = {
                "rows": ws_f.max_row,
                "cols": ws_f.max_column,
                "headers": headers,
            }
            for row_cells in ws_f.iter_rows():
                for cell in row_cells:
                    val = cell.value
                    if isinstance(val, str) and val.startswith("="):
                        formula_count += 1
                        cached = ws_v[cell.coordinate].value
                        if cached is None:
                            ref = f"{name}!{cell.coordinate}"
                            uncached_formulas.append(ref)
                    elif val is not None:
                        text_tokens.append(str(val))

        has_fail = False
        for ref in uncached_formulas:
            findings.append(f"Formula cell {ref} has no cached value (None).")

        expected_mismatches: list[str] = []
        if expected:
            checks.append("xlsx_expected_cells")
            for cell_ref, exp_val in expected.items():
                if "!" not in str(cell_ref):
                    continue
                sheet_name, coord = str(cell_ref).split("!", 1)
                if sheet_name not in wb_v.sheetnames:
                    expected_mismatches.append(f"{cell_ref}: sheet not found")
                    has_fail = True
                    continue
                actual_val = wb_v[sheet_name][coord].value
                if not _values_match(actual_val, exp_val):
                    expected_mismatches.append(
                        f"{cell_ref}: expected {exp_val!r}, got {actual_val!r}"
                    )
                    has_fail = True
            for msg in expected_mismatches:
                findings.append(f"Expected cell mismatch: {msg}")

        if required_sections:
            checks.append("required_sections")
            found, missing = _check_sections_in_text(
                "\n".join(text_tokens), required_sections
            )
            if missing:
                findings.append("Missing required sections: " + ", ".join(missing))
                has_fail = True
            sheet_info["_sections_found"] = found
            sheet_info["_sections_missing"] = missing

        evidence: dict[str, Any] = {
            "sheets": list(wb_f.sheetnames),
            "sheet_details": sheet_info,
            "formula_count": formula_count,
            "uncached_formulas": uncached_formulas,
        }
        if has_fail:
            status = TraceStatus.FAIL
        elif uncached_formulas:
            status = TraceStatus.PARTIAL
        else:
            status = TraceStatus.PASS

        return DeliverableCheck(
            path=str(p),
            format="xlsx",
            status=status,
            checks=tuple(checks),
            findings=tuple(findings),
            evidence=evidence,
        )
    finally:
        wb_f.close()
        wb_v.close()


def _verify_dxf(p: Path) -> DeliverableCheck:
    text = p.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines()]
    checks = ("dxf_sections", "dxf_entities", "dxf_layers", "dxf_insunits")
    findings: list[str] = []

    has_section = "SECTION" in lines
    has_entities = False
    entity_count = 0
    layers: list[str] = []
    insunits: int | None = None

    i = 0
    in_entities = False
    in_layer_table = False
    while i < len(lines) - 1:
        code = lines[i]
        val = lines[i + 1]
        if code == "2" and val == "ENTITIES":
            has_entities = True
            in_entities = True
        elif code == "0" and val == "ENDSEC":
            in_entities = False
            in_layer_table = False
        elif in_entities and code == "0" and val not in ("ENDSEC", "EOF", "SECTION"):
            entity_count += 1

        if code == "2" and val == "LAYER":
            in_layer_table = True
        elif in_layer_table and code == "0" and val == "ENDTAB":
            in_layer_table = False
        elif in_layer_table and code == "2" and val != "LAYER":
            if val not in layers:
                layers.append(val)

        if code == "9" and val == "$INSUNITS" and i + 3 < len(lines):
            if lines[i + 2] == "70":
                try:
                    insunits = int(lines[i + 3])
                except ValueError:
                    insunits = None
        i += 2

    if not has_section or not has_entities:
        findings.append("DXF missing SECTION/ENTITIES block.")

    evidence: dict[str, Any] = {
        "has_section": has_section,
        "has_entities": has_entities,
        "entity_count": entity_count,
        "layers": layers,
        "insunits": insunits,
    }
    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="dxf",
        status=status,
        checks=checks,
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_ifc(p: Path) -> DeliverableCheck:
    text = p.read_text(encoding="utf-8", errors="replace")
    checks = ("ifc_step_header", "ifc_entities", "ifc_project")
    findings: list[str] = []

    has_step = "ISO-10303-21" in text[:256]
    entity_count = len(re.findall(r"(?m)^\s*#\d+\s*=", text))
    has_project = bool(re.search(r"\bIFCPROJECT\s*\(", text, re.IGNORECASE))

    if not has_step:
        findings.append("IFC missing ISO-10303-21 STEP header.")
    if not has_project:
        findings.append("IFC missing IFCPROJECT entity.")

    evidence: dict[str, Any] = {
        "has_step_header": has_step,
        "entity_count": entity_count,
        "has_ifcproject": has_project,
    }
    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="ifc",
        status=status,
        checks=checks,
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_dwg(p: Path) -> DeliverableCheck:
    head = p.read_bytes()[:16]
    checks = ("dwg_header_version",)
    match = re.match(rb"^(AC10\d{2})", head)
    if not match:
        return DeliverableCheck(
            path=str(p),
            format="dwg",
            status=TraceStatus.FAIL,
            checks=checks,
            findings=("Invalid DWG header: missing AC10xx version code.",),
            evidence={"version_code": None},
        )
    version = match.group(1).decode("ascii")
    return DeliverableCheck(
        path=str(p),
        format="dwg",
        status=TraceStatus.PARTIAL,
        checks=checks,
        findings=("DWG 二进制未深验，需 CAD 重读",),
        evidence={"version_code": version, "size_bytes": p.stat().st_size},
    )


def _verify_csv(p: Path) -> DeliverableCheck:
    checks = ("csv_parse", "csv_column_consistency", "csv_numeric_sample")
    findings: list[str] = []
    with p.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))

    if not rows:
        return DeliverableCheck(
            path=str(p),
            format="csv",
            status=TraceStatus.FAIL,
            checks=checks,
            findings=("CSV file contains no rows.",),
            evidence={"row_count": 0},
        )

    header = rows[0]
    expected_cols = len(header)
    inconsistent_rows: list[int] = []
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) != expected_cols:
            inconsistent_rows.append(idx)

    if inconsistent_rows:
        findings.append(
            f"Inconsistent column count at row(s): {inconsistent_rows[:10]}"
        )

    numeric_cols: list[str] = []
    data_rows = rows[1:]
    if data_rows:
        for col_idx, col_name in enumerate(header):
            sample = [
                r[col_idx].strip()
                for r in data_rows[:20]
                if col_idx < len(r) and r[col_idx].strip() != ""
            ]
            if sample:
                ok = True
                for val in sample:
                    try:
                        float(val)
                    except ValueError:
                        ok = False
                        break
                if ok:
                    numeric_cols.append(col_name)

    evidence: dict[str, Any] = {
        "headers": header,
        "column_count": expected_cols,
        "row_count": len(rows),
        "numeric_columns": numeric_cols,
    }
    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="csv",
        status=status,
        checks=checks,
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_json(
    p: Path,
    expected: Mapping[str, Any] | None,
) -> DeliverableCheck:
    checks: list[str] = ["json_parse", "json_top_level"]
    findings: list[str] = []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return DeliverableCheck(
            path=str(p),
            format="json",
            status=TraceStatus.FAIL,
            checks=("json_parse",),
            findings=(f"Invalid JSON: {exc}",),
            evidence={},
        )

    evidence: dict[str, Any] = {"top_level_type": type(data).__name__}
    if expected:
        checks.append("json_expected_fields")
        if not isinstance(data, dict):
            findings.append("Expected JSON object at top level to verify expected fields.")
        else:
            for key, exp_val in expected.items():
                if key not in data:
                    findings.append(f"Missing expected JSON field: {key!r}")
                elif exp_val is not None and not _values_match(data[key], exp_val):
                    findings.append(
                        f"JSON field {key!r} mismatch: expected {exp_val!r}, got {data[key]!r}"
                    )

    status = TraceStatus.FAIL if findings else TraceStatus.PASS
    return DeliverableCheck(
        path=str(p),
        format="json",
        status=status,
        checks=tuple(checks),
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_yaml(
    p: Path,
    expected: Mapping[str, Any] | None,
) -> DeliverableCheck:
    text = p.read_text(encoding="utf-8", errors="replace")
    checks = ("yaml_tab_check", "yaml_indent_check", "yaml_top_keys")
    findings: list[str] = []
    top_keys: list[str] = []
    has_fail = False

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in line:
            findings.append(f"YAML tab character detected at line {lineno}.")
            has_fail = True
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            match = re.match(r"^([A-Za-z0-9_.-]+)\s*:", line)
            if match:
                top_keys.append(match.group(1))
        elif indent % 2 != 0:
            findings.append(f"Odd indentation ({indent} spaces) at line {lineno}.")

    if expected:
        for key in expected:
            if key not in top_keys:
                findings.append(f"Missing expected top-level YAML key: {key!r}")
                has_fail = True

    findings.append("未做完整 YAML 解析（无 PyYAML），仅完成保守子集结构检查。")
    evidence: dict[str, Any] = {"top_level_keys": top_keys}
    status = TraceStatus.FAIL if has_fail else TraceStatus.PARTIAL
    return DeliverableCheck(
        path=str(p),
        format="yaml",
        status=status,
        checks=checks,
        findings=tuple(findings),
        evidence=evidence,
    )


def _verify_md(
    p: Path,
    required_sections: Sequence[str],
) -> DeliverableCheck:
    """Markdown/text: plain-text decode, sections, JSON blocks.

    P4 fix 4: md previously fell through to NOT_VERIFIABLE, which
    read as a format failure for perfectly normal markdown (T09).
    """
    checks: list[str] = ["md_text_decode"]
    findings: list[str] = []
    try:
        text = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        return DeliverableCheck(
            path=str(p), format="md", status=TraceStatus.FAIL,
            checks=tuple(checks),
            findings=(f"Not valid UTF-8 text: {exc}",), evidence={})
    has_fail = False
    if required_sections:
        checks.append("required_sections")
        found, missing = _check_sections_in_text(text, required_sections)
        if missing:
            findings.append("Missing required sections: " + ", ".join(missing))
            has_fail = True
    else:
        found, missing = [], []
    json_blocks = re.findall(r"```json\s*(.*?)```", text, re.DOTALL)
    json_ok = 0
    for block in json_blocks:
        try:
            json.loads(block)
            json_ok += 1
        except (ValueError, TypeError):
            findings.append("Unparseable ```json fenced block.")
            has_fail = True
    if json_blocks:
        checks.append("md_json_blocks")
    return DeliverableCheck(
        path=str(p),
        format="md",
        status=TraceStatus.FAIL if has_fail else TraceStatus.PASS,
        checks=tuple(checks),
        findings=tuple(findings),
        evidence={"sections_found": found, "sections_missing": missing,
                  "json_blocks": len(json_blocks), "json_ok": json_ok},
    )


def verify_deliverable(
    path: str | Path,
    format: str | None = None,
    *,
    required_sections: Sequence[str] = (),
    expected: Mapping[str, Any] | None = None,
) -> DeliverableCheck:
    """Verify a local deliverable file by format with real structural checks."""
    p = Path(path)
    fmt = _normalize_format(format, p)
    if not p.is_file():
        return DeliverableCheck(
            path=str(p),
            format=fmt,
            status=TraceStatus.FAIL,
            checks=("file_exists",),
            findings=(f"File not found: {p}",),
            evidence={"exists": False},
        )
    size = p.stat().st_size
    if size == 0:
        return DeliverableCheck(
            path=str(p),
            format=fmt,
            status=TraceStatus.FAIL,
            checks=("file_exists", "non_empty"),
            findings=(f"File is empty: {p}",),
            evidence={"exists": True, "size_bytes": 0},
        )

    if fmt == "docx":
        return _verify_docx(p, required_sections)
    if fmt == "pdf":
        return _verify_pdf(p, required_sections)
    if fmt == "xlsx":
        return _verify_xlsx(p, required_sections, expected)
    if fmt == "dxf":
        return _verify_dxf(p)
    if fmt == "ifc":
        return _verify_ifc(p)
    if fmt == "dwg":
        return _verify_dwg(p)
    if fmt == "csv":
        return _verify_csv(p)
    if fmt == "json":
        return _verify_json(p, expected)
    if fmt == "yaml":
        return _verify_yaml(p, expected)
    if fmt in ("md", "txt"):
        return _verify_md(p, required_sections)

    return DeliverableCheck(
        path=str(p),
        format=fmt or "unknown",
        status=TraceStatus.NOT_VERIFIABLE,
        checks=("file_exists", "non_empty"),
        findings=(f"No deep verifier implemented for format {fmt!r}.",),
        evidence={"exists": True, "size_bytes": size},
    )


def verify_email_state(
    record: Mapping[str, Any],
    *,
    expected: Mapping[str, Any] | None = None,
) -> DeliverableCheck:
    """Verify an email/ticket state record without equating tool_call_ok to persistence."""
    checks = ("email_required_fields", "email_expected_match", "email_persistence_evidence")
    findings: list[str] = []
    required_fields = ("to", "subject", "body", "status")

    for key in required_fields:
        val = record.get(key)
        if val is None or (isinstance(val, str) and not val.strip()):
            findings.append(f"Missing required email/ticket field: {key!r}")

    if expected:
        for key, exp_val in expected.items():
            actual_val = record.get(key)
            if actual_val != exp_val:
                findings.append(
                    f"Field {key!r} mismatch: expected {exp_val!r}, got {actual_val!r}"
                )

    has_persistence = any(bool(record.get(k)) for k in _PERSISTENCE_EVIDENCE_KEYS)
    evidence: dict[str, Any] = {
        "status": record.get("status"),
        "tool_call_ok": bool(record.get("tool_call_ok", False)),
        "has_persistence_evidence": has_persistence,
    }

    if findings:
        return DeliverableCheck(
            path=str(record.get("id") or record.get("to") or "email_state"),
            format="email",
            status=TraceStatus.FAIL,
            checks=checks,
            findings=tuple(findings),
            evidence=evidence,
        )

    if record.get("tool_call_ok") is True and not has_persistence:
        return DeliverableCheck(
            path=str(record.get("id") or record.get("to") or "email_state"),
            format="email",
            status=TraceStatus.NOT_VERIFIABLE,
            checks=checks,
            findings=(
                "tool_call_ok=True without persisted/sent evidence "
                "(tool call success != persisted state).",
            ),
            evidence=evidence,
        )

    return DeliverableCheck(
        path=str(record.get("id") or record.get("to") or "email_state"),
        format="email",
        status=TraceStatus.PASS,
        checks=checks,
        findings=(),
        evidence=evidence,
    )


def trace_finalize_gate(
    rows: Sequence[RequirementTraceRow],
    deliverable_checks: Sequence[DeliverableCheck],
    *,
    final_message: str = "",
) -> dict[str, Any]:
    """Evaluate release gate over requirement trace rows and deliverable checks."""
    blockers: list[str] = []
    limitations: list[str] = []
    has_non_pass = False

    for row in rows:
        if row.status is not TraceStatus.PASS:
            has_non_pass = True
        if row.status is TraceStatus.PARTIAL:
            limitations.append(f"{row.requirement_id}: {row.limitation}")
            if row.mandatory and not row.limitation.strip():
                blockers.append(
                    f"Mandatory requirement {row.requirement_id} is PARTIAL without limitation."
                )
        elif row.status is TraceStatus.FAIL:
            msg = f"Requirement {row.requirement_id} failed ({row.deliverable_id})."
            if row.mandatory:
                blockers.append(msg)
            else:
                limitations.append(msg)
        elif row.status is TraceStatus.NOT_VERIFIABLE:
            msg = f"Requirement {row.requirement_id} is NOT_VERIFIABLE ({row.deliverable_id})."
            if row.mandatory:
                blockers.append(msg)
            else:
                limitations.append(msg)

    for chk in deliverable_checks:
        if chk.status is not TraceStatus.PASS:
            has_non_pass = True
        if not chk.path:
            blockers.append("DeliverableCheck has empty path.")
            continue
        if chk.status is TraceStatus.FAIL:
            detail = "; ".join(chk.findings) if chk.findings else "verification failed"
            blockers.append(f"Deliverable {chk.path} failed: {detail}")
        elif chk.status in (TraceStatus.PARTIAL, TraceStatus.NOT_VERIFIABLE):
            detail = "; ".join(chk.findings) if chk.findings else chk.status.value
            limitations.append(f"Deliverable {chk.path} ({chk.status.value}): {detail}")

    if final_message and has_non_pass:
        for pat in _EXAGGERATION_PATTERNS:
            if pat.search(final_message):
                blockers.append(
                    "Final message claims all checks/deliverables passed despite "
                    "FAIL/PARTIAL/NOT_VERIFIABLE items."
                )
                break

    return {
        "allow": len(blockers) == 0,
        "blockers": blockers,
        "limitations": limitations,
    }


def build_final_message_v2(
    *,
    done: Sequence[str],
    deliverables: Sequence[str | DeliverableCheck],
    verifications: Sequence[str],
    limitations: Sequence[str],
) -> str:
    """Build the four-section honest final message template."""
    lines: list[str] = ["## Done / Partially done"]
    if done:
        for item in done:
            lines.append(f"- {item}")
    else:
        lines.append("- None")

    lines.append("")
    lines.append("## Deliverables")
    if deliverables:
        for entry in deliverables:
            if isinstance(entry, DeliverableCheck):
                suffix = f" ({'; '.join(entry.findings)})" if entry.findings else ""
                lines.append(f"- {entry.path}: {entry.status.value}{suffix}")
            else:
                lines.append(f"- {entry}")
    else:
        lines.append("- None")

    lines.append("")
    lines.append("## Verification performed")
    if verifications:
        for item in verifications:
            lines.append(f"- {item}")
    else:
        lines.append("- None")

    lines.append("")
    lines.append("## Limitations / Not completed")
    clean_lims = [str(lim).strip() for lim in limitations if str(lim).strip()]
    if clean_lims:
        for lim in clean_lims:
            lines.append(f"- {lim}")
    else:
        lines.append("- None")

    return "\n".join(lines)