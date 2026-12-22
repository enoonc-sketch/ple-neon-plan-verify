#!/usr/bin/env python3
"""Notebook self-check register recall and proxy metrics (no official scorer).

Official T26 grading context (for reference only; not computed here):
- 30 requirement families, 17 HARD; a family earns credit only if satisfied
  AND registered in ``constraint_register.xlsx``.
- Register precision floor: 0.60; only the first 400 rows are scanned.
- Reference official run: hard recall 0.5882 (= 10/17), precision 1.0.

Because the Kaggle notebook has no official verifier or ground-truth
requirement-family list, ``official_score`` is always ``None`` and every
metric emitted by :func:`notebook_self_check` is explicitly marked as an
approximate/proxy self-check metric:

1. ``disposition_coverage``: exact set comparison between ``<comment id>``
   values parsed from ``eor_markup_log_*.xml`` (expected) and ``comment_id``
   values in ``disposition_register.csv`` inside ``submission.zip`` (submitted).
2. ``constraint_register_shape``: pure-stdlib ``.xlsx`` inspection of
   ``constraint_register.xlsx`` inside ``submission.zip`` — row count vs
   ``scan_cap`` (default 400) and a citation precision proxy checking that each
   scanned row cites a document present under ``project/`` or ``standards/``
   without superseded/cancelled markers.
   NOTE: The official verifier also checks whether the cited clause actually
   exists inside the referenced document; this proxy CANNOT verify clause
   existence and only verifies document-level citation matching.
3. ``check_family_coverage``: reuses ``extract_check_families`` and
   ``_covered`` from ``ple.quality.register_gate`` to measure how many
   ``snake_case`` check families named in the task instruction appear in the
   register text. If ``ple.quality.register_gate`` cannot be imported, returns
   ``coverage: None`` with an explanatory error instead of crashing.

Pure Python standard library only (``zipfile``, ``xml.etree.ElementTree``,
``csv``, ``io``, ``re``, ``pathlib``). No third-party dependencies required.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_EXPECTED_DISPOSITION_COUNT",
    "DEFAULT_SCAN_CAP",
    "DEFAULT_PRECISION_FLOOR",
    "register_metrics",
    "markup_comment_ids",
    "disposition_coverage",
    "read_xlsx_from_bytes",
    "discover_shipped_documents",
    "constraint_register_shape",
    "check_family_coverage",
    "notebook_self_check",
]

DEFAULT_EXPECTED_DISPOSITION_COUNT = 34
DEFAULT_SCAN_CAP = 400
DEFAULT_PRECISION_FLOOR = 0.60

_BAD_CITE = re.compile(
    r"\b(?:superseded|cancelled|canceled|obsolete|withdrawn)\b", re.I
)
_CITE_COL_HINT = re.compile(
    r"(?:doc|document|standard|std|source|ref|reference|citation|code|spec|file)",
    re.I,
)
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _phrase_in(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    return f" {needle} " in f" {haystack} "


# ---------------------------------------------------------------------------
# Exact set metrics (reproduces official recall/precision arithmetic)
# ---------------------------------------------------------------------------


def register_metrics(
    expected: Iterable[str],
    submitted: Iterable[str],
    hard: Iterable[str] = (),
) -> dict[str, Any]:
    """Compute recall (all + hard subset) and precision over identifier sets."""
    exp = {str(x).strip() for x in expected if str(x).strip()}
    sub = {str(x).strip() for x in submitted if str(x).strip()}
    hard_set = {str(x).strip() for x in hard if str(x).strip()} & exp
    hit = exp & sub
    hard_hit = hit & hard_set
    return {
        "expected": len(exp),
        "submitted": len(sub),
        "hits": len(hit),
        "recall_all": round(len(hit) / len(exp), 4) if exp else None,
        "hard_expected": len(hard_set),
        "hard_hits": len(hard_hit),
        "recall_hard": round(len(hard_hit) / len(hard_set), 4) if hard_set else None,
        "precision": round(len(hit) / len(sub), 4) if sub else None,
        "missing": sorted(exp - sub),
        "extra": sorted(sub - exp),
    }


# ---------------------------------------------------------------------------
# Metric 1: Disposition coverage (markup XML comment ids vs CSV comment_id)
# ---------------------------------------------------------------------------


def markup_comment_ids(xml_paths: Sequence[str | Path]) -> list[str]:
    """Extract ``<comment id="...">`` identifiers from markup XML files."""
    ids: list[str] = []
    for path in xml_paths:
        tree = ET.parse(path)
        root = tree.getroot()
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""
            if tag.lower() == "comment":
                cid = (el.get("id") or "").strip()
                if cid:
                    ids.append(cid)
    return ids


def _csv_comment_ids(
    text: str,
    id_hints: Sequence[str] = ("comment_id", "id"),
) -> tuple[list[str], int, str | None]:
    """Extract comment IDs from CSV text. Returns (ids, row_count, column_name)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fieldnames = reader.fieldnames or []
    col = next(
        (c for c in fieldnames if c and c.strip().lower() in id_hints),
        None,
    )
    rows = list(reader)
    if not col:
        return [], len(rows), None
    ids = [str(r.get(col) or "").strip() for r in rows if str(r.get(col) or "").strip()]
    return ids, len(rows), col


def _find_zip_member(zf: zipfile.ZipFile, filename: str) -> str | None:
    target = filename.lower()
    for name in zf.namelist():
        if name.endswith("/"):
            continue
        base = name.rsplit("/", 1)[-1].lower()
        if base == target:
            return name
    return None


def disposition_coverage(
    submission_zip: str | Path,
    markup_xmls: Sequence[str | Path],
    *,
    expected_count_hint: int | None = DEFAULT_EXPECTED_DISPOSITION_COUNT,
    csv_filename: str = "disposition_register.csv",
) -> dict[str, Any]:
    """Compare expected XML markup comment IDs against disposition_register.csv."""
    base: dict[str, Any] = {
        "metric_kind": "proxy_input_derived_exact",
        "is_official_score": False,
        "expected_count_hint": expected_count_hint,
        "xml_files": [str(Path(p).name) for p in markup_xmls],
        "note": (
            "proxy (exact over shipped markup XMLs): compares eor_markup_log "
            "comment ids against disposition_register.csv comment_id column"
        ),
    }
    if not markup_xmls:
        return {
            **base,
            "error": "no eor_markup_log_*.xml files found in task_dir",
        }
    try:
        expected = markup_comment_ids(markup_xmls)
    except (ET.ParseError, OSError, ValueError) as exc:
        return {
            **base,
            "error": f"XML parse error ({type(exc).__name__}): {exc}",
        }

    zip_path = Path(submission_zip)
    if not zip_path.is_file():
        return {
            **base,
            "expected": len(set(expected)),
            "error": f"submission zip not found: {zip_path}",
        }

    try:
        with zipfile.ZipFile(zip_path) as zf:
            member = _find_zip_member(zf, csv_filename)
            if not member:
                return {
                    **base,
                    "expected": len(set(expected)),
                    "error": f"{csv_filename} not found in {zip_path.name}",
                }
            raw_text = zf.read(member).decode("utf-8", "replace")
    except (zipfile.BadZipFile, OSError, KeyError) as exc:
        return {
            **base,
            "expected": len(set(expected)),
            "error": f"failed reading {csv_filename} ({type(exc).__name__}): {exc}",
        }

    submitted, csv_rows, id_col = _csv_comment_ids(raw_text)
    if id_col is None:
        return {
            **base,
            "expected": len(set(expected)),
            "csv_rows": csv_rows,
            "error": f"{csv_filename} missing comment_id/id column",
        }

    metrics = register_metrics(expected, submitted)
    result = {
        **base,
        **metrics,
        "csv_member": member,
        "csv_id_column": id_col,
        "csv_rows": csv_rows,
    }
    if expected_count_hint is not None and metrics["expected"] != expected_count_hint:
        result["expected_count_mismatch"] = (
            f"parsed {metrics['expected']} unique XML comment ids "
            f"(hint={expected_count_hint})"
        )
    return result


# ---------------------------------------------------------------------------
# Pure-stdlib XLSX reader (zipfile + xml.etree.ElementTree)
# ---------------------------------------------------------------------------


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _local_tag(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _parse_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for si in root:
        if _local_tag(si.tag) != "si":
            continue
        parts: list[str] = []
        for elem in si.iter():
            if _local_tag(elem.tag) == "t" and elem.text is not None:
                parts.append(elem.text)
        strings.append("".join(parts))
    return strings


def _workbook_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Return ordered list of (sheet_name, zip_member_path)."""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        fallback = sorted(
            n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        return [(Path(n).stem, n) for n in fallback]

    rels: dict[str, str] = {}
    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path in names:
        rels_root = ET.fromstring(zf.read(rels_path))
        for rel in rels_root:
            if _local_tag(rel.tag) != "Relationship":
                continue
            rid = rel.get("Id")
            target = rel.get("Target")
            if rid and target:
                norm_target = target.lstrip("/")
                if not norm_target.startswith("xl/"):
                    norm_target = f"xl/{norm_target}"
                rels[rid] = norm_target

    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    sheets: list[tuple[str, str]] = []
    for elem in wb_root.iter():
        if _local_tag(elem.tag) != "sheet":
            continue
        sheet_name = elem.get("name") or f"Sheet{len(sheets) + 1}"
        rid = None
        for k, v in elem.attrib.items():
            if k.endswith("}id") or k == "r:id":
                rid = v
                break
        target = rels.get(rid or "")
        if not target:
            sheet_id = elem.get("sheetId") or str(len(sheets) + 1)
            candidate = f"xl/worksheets/sheet{sheet_id}.xml"
            if candidate in names:
                target = candidate
        if target and target in names:
            sheets.append((sheet_name, target))
    return sheets


def _parse_sheet_rows(
    xml_bytes: bytes,
    shared_strings: Sequence[str],
) -> list[tuple[int, list[str]]]:
    """Return list of (1-based excel_row_num, cell_values) for non-empty rows."""
    root = ET.fromstring(xml_bytes)
    parsed_rows: list[tuple[int, list[str]]] = []
    row_counter = 0

    for elem in root.iter():
        if _local_tag(elem.tag) != "row":
            continue
        row_counter += 1
        r_attr = elem.get("r")
        excel_row = int(r_attr) if r_attr and r_attr.isdigit() else row_counter

        cells_by_col: dict[int, str] = {}
        seq_col = 0
        for c in elem:
            if _local_tag(c.tag) != "c":
                continue
            ref = c.get("r") or ""
            m = _CELL_REF_RE.match(ref)
            col_idx = _col_letters_to_index(m.group(1)) if m else seq_col
            seq_col = col_idx + 1

            ctype = c.get("t") or ""
            val = ""
            if ctype == "s":
                v_el = next((ch for ch in c if _local_tag(ch.tag) == "v"), None)
                if v_el is not None and v_el.text is not None:
                    try:
                        s_idx = int(v_el.text.strip())
                        val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                    except ValueError:
                        val = ""
            elif ctype == "inlineStr":
                parts = [
                    ch.text
                    for ch in c.iter()
                    if _local_tag(ch.tag) == "t" and ch.text is not None
                ]
                val = "".join(parts)
            elif ctype == "b":
                v_el = next((ch for ch in c if _local_tag(ch.tag) == "v"), None)
                if v_el is not None and v_el.text is not None:
                    val = "TRUE" if v_el.text.strip() == "1" else "FALSE"
            else:
                v_el = next((ch for ch in c if _local_tag(ch.tag) == "v"), None)
                if v_el is not None and v_el.text is not None:
                    val = v_el.text

            cells_by_col[col_idx] = val

        if not cells_by_col:
            continue
        max_col = max(cells_by_col)
        row_vals = [cells_by_col.get(i, "") for i in range(max_col + 1)]
        if any(v.strip() for v in row_vals):
            parsed_rows.append((excel_row, row_vals))

    return parsed_rows


def read_xlsx_from_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Read an ``.xlsx`` workbook from bytes using only the Python stdlib.

    Returns a dict with:
    - ``sheets``: list of sheet names
    - ``rows``: list of row dicts across all sheets (each carrying optional
      ``__sheet__`` and ``__excel_row__`` metadata)
    - ``full_text``: concatenated sheet names, headers, and cell text
    """
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared_strings = _parse_shared_strings(zf)
        sheet_specs = _workbook_sheets(zf)
        sheets: list[str] = []
        rows: list[dict[str, Any]] = []
        text_chunks: list[str] = []

        for sheet_name, member in sheet_specs:
            sheets.append(sheet_name)
            text_chunks.append(sheet_name)
            raw_rows = _parse_sheet_rows(zf.read(member), shared_strings)
            if not raw_rows:
                continue
            _, header_vals = raw_rows[0]
            headers = [
                h.strip() if h.strip() else f"col_{i + 1}"
                for i, h in enumerate(header_vals)
            ]
            text_chunks.append(" ".join(headers))

            for excel_row, vals in raw_rows[1:]:
                row_dict: dict[str, Any] = {
                    "__sheet__": sheet_name,
                    "__excel_row__": excel_row,
                }
                for i, val in enumerate(vals):
                    key = headers[i] if i < len(headers) else f"col_{i + 1}"
                    row_dict[key] = val
                rows.append(row_dict)
                text_chunks.append(" ".join(v for v in vals if v.strip()))

    return {
        "sheets": sheets,
        "rows": rows,
        "full_text": "\n".join(text_chunks),
    }


# ---------------------------------------------------------------------------
# Metric 2: Constraint register shape + citation precision proxy
# ---------------------------------------------------------------------------


def discover_shipped_documents(
    task_dir: str | Path,
    doc_subdirs: Sequence[str] = ("project", "standards"),
) -> list[str]:
    """Discover shipped reference filenames under ``project/`` and ``standards/``."""
    root = Path(task_dir)
    if not root.is_dir():
        return []
    wanted = {d.lower() for d in doc_subdirs}
    docs: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            rel_parts = [p.lower() for p in path.relative_to(root).parts[:-1]]
        except ValueError:
            continue
        if any(part in wanted for part in rel_parts):
            docs.add(path.name)
    return sorted(docs)


def _shipped_doc_tokens(shipped_doc_names: Iterable[str]) -> list[tuple[str, str]]:
    """Return normalized (stem_norm, full_name_norm) pairs for shipped docs."""
    pairs: list[tuple[str, str]] = []
    for name in shipped_doc_names:
        p = Path(str(name))
        stem_norm = _norm(p.stem)
        full_norm = _norm(p.name)
        if stem_norm or full_norm:
            pairs.append((stem_norm, full_norm))
    return pairs


def _row_matches_shipped_doc(
    row_norm: str,
    cite_norms: Sequence[str],
    shipped_pairs: Sequence[tuple[str, str]],
) -> bool:
    for stem_norm, full_norm in shipped_pairs:
        if len(stem_norm) >= 3 and _phrase_in(stem_norm, row_norm):
            return True
        if len(full_norm) >= 3 and _phrase_in(full_norm, row_norm):
            return True
        for c_norm in cite_norms:
            if len(c_norm) >= 3 and (
                _phrase_in(c_norm, stem_norm) or _phrase_in(c_norm, full_norm)
            ):
                return True
    return False


def constraint_register_shape(
    rows: Sequence[Mapping[str, Any]],
    shipped_doc_names: Sequence[str],
    *,
    scan_cap: int = DEFAULT_SCAN_CAP,
    precision_floor: float = DEFAULT_PRECISION_FLOOR,
) -> dict[str, Any]:
    """Evaluate constraint_register.xlsx row count and citation precision proxy.

    NOTE: Official precision also verifies that the cited clause actually
    exists inside the referenced document. This proxy CANNOT verify clause
    existence; it only checks document-level matching against shipped files
    under ``project/`` and ``standards/`` and flags superseded/cancelled text.
    """
    total = len(rows)
    scanned = list(rows[:scan_cap])
    n_scanned = len(scanned)
    over_cap = total > scan_cap

    base: dict[str, Any] = {
        "metric_kind": "proxy_document_citation_shape",
        "is_official_score": False,
        "rows_total": total,
        "rows_scanned": n_scanned,
        "scan_cap": scan_cap,
        "over_scan_cap": over_cap,
        "precision_floor": precision_floor,
        "shipped_doc_count": len(shipped_doc_names),
        "note": (
            "proxy only: checks row count vs scan_cap and whether each row cites "
            "a shipped document in project/ or standards/ without "
            "superseded/cancelled markers; official verifier ALSO checks actual "
            "clause existence, which this proxy cannot verify"
        ),
    }
    if over_cap:
        base["scan_cap_warning"] = (
            f"register has {total} rows exceeding the {scan_cap}-row scan cap; "
            f"{total - scan_cap} trailing row(s) would not be scanned"
        )

    shipped_pairs = _shipped_doc_tokens(shipped_doc_names)
    if not shipped_pairs:
        return {
            **base,
            "flagged_rows": [],
            "flagged_row_indices": [],
            "precision_proxy": None,
            "meets_precision_floor": None,
            "error": "no shipped documents found under project/ or standards/",
        }

    flagged: list[dict[str, Any]] = []
    for i, row in enumerate(scanned):
        sheet = row.get("__sheet__")
        excel_row = row.get("__excel_row__")
        values = [
            str(v)
            for k, v in row.items()
            if not str(k).startswith("__") and v is not None and str(v).strip()
        ]
        full_text = " ".join(values)
        row_norm = _norm(full_text)
        cite_norms = [
            _norm(str(v))
            for k, v in row.items()
            if not str(k).startswith("__")
            and _CITE_COL_HINT.search(str(k))
            and v is not None
            and str(v).strip()
        ]

        reasons: list[str] = []
        if _BAD_CITE.search(full_text):
            reasons.append("superseded_or_cancelled_citation")
        if not _row_matches_shipped_doc(row_norm, cite_norms, shipped_pairs):
            reasons.append("unmatched_shipped_document")

        if reasons:
            entry: dict[str, Any] = {
                "row_index": i,
                "reasons": reasons,
                "preview": full_text[:160],
            }
            if sheet is not None:
                entry["sheet"] = sheet
            if excel_row is not None:
                entry["excel_row"] = excel_row
            flagged.append(entry)

    precision_proxy = (
        round((n_scanned - len(flagged)) / n_scanned, 4) if n_scanned else None
    )
    meets_floor = (
        precision_proxy >= precision_floor if precision_proxy is not None else None
    )
    return {
        **base,
        "flagged_rows": flagged,
        "flagged_row_indices": [f["row_index"] for f in flagged],
        "precision_proxy": precision_proxy,
        "meets_precision_floor": meets_floor,
    }


# ---------------------------------------------------------------------------
# Metric 3: Check-family coverage (reuses ple.quality.register_gate)
# ---------------------------------------------------------------------------


def check_family_coverage(
    task_text: str | None,
    register_text: str | None,
) -> dict[str, Any]:
    """Coverage of snake_case check families named in task_text by register_text.

    Reuses ``extract_check_families`` and ``_covered`` from
    ``ple.quality.register_gate``. If that module cannot be imported, returns
    ``coverage: None`` with an explanation instead of raising.
    """
    base: dict[str, Any] = {
        "metric_kind": "proxy_task_text_check_families",
        "is_official_score": False,
        "note": (
            "proxy only: measures snake_case check_family identifiers named in "
            "task instruction text that appear covered in constraint_register "
            "text (reusing ple.quality.register_gate); not the official hidden "
            "requirement-family list"
        ),
    }
    try:
        from ple.quality.register_gate import _covered, extract_check_families
    except Exception as exc:
        return {
            **base,
            "available": False,
            "families_named_in_task": None,
            "covered": None,
            "coverage": None,
            "missing": [],
            "error": (
                f"ple.quality.register_gate unavailable "
                f"({type(exc).__name__}: {exc})"
            ),
        }

    if not task_text or not task_text.strip():
        return {
            **base,
            "available": True,
            "families_named_in_task": None,
            "covered": None,
            "coverage": None,
            "missing": [],
            "error": "task instruction text not provided or empty",
        }

    if register_text is None:
        return {
            **base,
            "available": True,
            "families_named_in_task": len(extract_check_families(task_text)),
            "covered": None,
            "coverage": None,
            "missing": extract_check_families(task_text),
            "error": "constraint_register text unavailable",
        }

    fams = extract_check_families(task_text)
    if not fams:
        return {
            **base,
            "available": True,
            "families_named_in_task": 0,
            "covered": 0,
            "coverage": None,
            "missing": [],
        }

    hay = _norm(register_text)
    hit = [f for f in fams if _covered(f, hay)]
    missing = [f for f in fams if f not in hit]
    return {
        **base,
        "available": True,
        "families_named_in_task": len(fams),
        "covered": len(hit),
        "coverage": round(len(hit) / len(fams), 4),
        "covered_families": hit,
        "missing": missing,
    }


# ---------------------------------------------------------------------------
# One-call notebook entry point (never raises)
# ---------------------------------------------------------------------------


def _resolve_task_text(
    task_dir: Path,
    task_text: str | None,
    instruction_path: str | Path | None,
) -> tuple[str | None, str | None]:
    if task_text is not None:
        return task_text, None
    candidates: list[Path] = []
    if instruction_path is not None:
        candidates.append(Path(instruction_path))
    candidates.extend([
        task_dir / "instruction.md",
        task_dir.parent / "instruction.md",
        task_dir.parent.parent / "instruction.md",
    ])
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.read_text(encoding="utf-8", errors="replace"), str(cand)
        except OSError:
            continue
    return None, None


def notebook_self_check(
    submission_zip: str | Path,
    task_dir: str | Path,
    *,
    task_text: str | None = None,
    instruction_path: str | Path | None = None,
    expected_disposition_count: int = DEFAULT_EXPECTED_DISPOSITION_COUNT,
    scan_cap: int = DEFAULT_SCAN_CAP,
    precision_floor: float = DEFAULT_PRECISION_FLOOR,
    doc_subdirs: Sequence[str] = ("project", "standards"),
    xlsx_filename: str = "constraint_register.xlsx",
    csv_filename: str = "disposition_register.csv",
) -> dict[str, Any]:
    """One-call self-check entry for Kaggle notebook status JSON. Never raises."""
    out: dict[str, Any] = {
        "official_score": None,
        "is_proxy_only": True,
        "note": (
            "self-check approximate/proxy metrics only; no official scorer or "
            "ground-truth family list in notebook"
        ),
        "parameters": {
            "expected_disposition_count": expected_disposition_count,
            "scan_cap": scan_cap,
            "precision_floor": precision_floor,
        },
    }
    errors: list[str] = []

    try:
        tdir = Path(task_dir)
        zip_path = Path(submission_zip)

        if not tdir.is_dir():
            msg = f"task_dir does not exist: {tdir}"
            errors.append(msg)
            out["disposition_coverage"] = {
                "metric_kind": "proxy_input_derived_exact",
                "is_official_score": False,
                "error": msg,
            }
            out["constraint_register_shape"] = {
                "metric_kind": "proxy_document_citation_shape",
                "is_official_score": False,
                "error": msg,
            }
            out["check_family_coverage"] = check_family_coverage(task_text, None)
            if out["check_family_coverage"].get("error"):
                errors.append(out["check_family_coverage"]["error"])
            out["errors"] = errors
            out["error"] = "; ".join(errors)
            return out

        # 1) Disposition coverage
        try:
            xmls = sorted(tdir.rglob("eor_markup_log_*.xml"))
            disp = disposition_coverage(
                zip_path,
                xmls,
                expected_count_hint=expected_disposition_count,
                csv_filename=csv_filename,
            )
        except Exception as exc:
            disp = {
                "metric_kind": "proxy_input_derived_exact",
                "is_official_score": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        out["disposition_coverage"] = disp
        if disp.get("error"):
            errors.append(f"disposition_coverage: {disp['error']}")

        # 2) Constraint register shape (read xlsx directly from submission.zip)
        register_text: str | None = None
        try:
            if not zip_path.is_file():
                shape: dict[str, Any] = {
                    "metric_kind": "proxy_document_citation_shape",
                    "is_official_score": False,
                    "error": f"submission zip not found: {zip_path}",
                }
            else:
                with zipfile.ZipFile(zip_path) as zf:
                    member = _find_zip_member(zf, xlsx_filename)
                    if not member:
                        shape = {
                            "metric_kind": "proxy_document_citation_shape",
                            "is_official_score": False,
                            "error": f"{xlsx_filename} not found in {zip_path.name}",
                        }
                    else:
                        parsed = read_xlsx_from_bytes(zf.read(member))
                        register_text = parsed["full_text"]
                        shipped_docs = discover_shipped_documents(
                            tdir, doc_subdirs=doc_subdirs
                        )
                        shape = constraint_register_shape(
                            parsed["rows"],
                            shipped_docs,
                            scan_cap=scan_cap,
                            precision_floor=precision_floor,
                        )
                        shape["xlsx_member"] = member
                        shape["sheets"] = parsed["sheets"]
        except Exception as exc:
            shape = {
                "metric_kind": "proxy_document_citation_shape",
                "is_official_score": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        out["constraint_register_shape"] = shape
        if shape.get("error"):
            errors.append(f"constraint_register_shape: {shape['error']}")

        # 3) Check family coverage
        try:
            resolved_text, src_path = _resolve_task_text(
                tdir, task_text, instruction_path
            )
            fam_cov = check_family_coverage(resolved_text, register_text)
            if src_path:
                fam_cov["instruction_source"] = src_path
        except Exception as exc:
            fam_cov = {
                "metric_kind": "proxy_task_text_check_families",
                "is_official_score": False,
                "coverage": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        out["check_family_coverage"] = fam_cov
        if fam_cov.get("error"):
            errors.append(f"check_family_coverage: {fam_cov['error']}")

    except Exception as exc:  # ultimate guard: never crash the notebook
        errors.append(f"{type(exc).__name__}: {exc}")

    if errors:
        out["errors"] = errors
        out["error"] = "; ".join(errors)
    return out
