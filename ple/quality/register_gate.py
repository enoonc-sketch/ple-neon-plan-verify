"""P4 fix 4: register recall, numeric self-check, structure, cost gates.

T09 (lv-cable-sizing) scored 0.075 with complete, parseable
deliverables: hard compliance 0/22 circuits, constraint-register
recall 0.36 hard / 0.26 all (rows present were correct, two thirds
missing), declared package cost $181,500 vs verifier-recognised
$111,008, and required table/sheet/section structure not recognised
(wire_schedule headers, calc_book sheets, design_basis JSON block).

These are pure functions over extracted deliverable content (text,
sheet names, headers, rows) so they unit-test without a session.
``ple.solve._deliverable_gaps`` feeds them real filesystem content;
every gap returned forces a VERIFY repair round.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "extract_check_families",
    "register_coverage_gaps",
    "self_check_gaps",
    "structure_gaps",
    "cost_consistency_gaps",
]

_SNAKE_ID = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}\b")
_WORD = re.compile(r"[a-z][a-z0-9]{3,}")
_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_STOPWORDS = frozenset({
    "with", "from", "that", "this", "each", "must", "shall", "will",
    "into", "over", "under", "than", "then", "when", "where", "which",
    "comply", "standard", "produce", "process", "deliver", "output",
    "format", "requirement", "requirements", "constraint", "constraints",
})


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def extract_check_families(task_text: str) -> list[str]:
    """Snake-case check-family identifiers named in the task text.

    Tasks name their check families explicitly (e.g.
    ``ampacity_and_thermal``, ``voltage_drop_budget``); those ids are
    exactly what a constraint register must cover row by row.
    """
    seen: list[str] = []
    for match in _SNAKE_ID.findall(task_text or ""):
        if match not in seen:
            seen.append(match)
    return seen


def _keywords(constraint: str) -> list[str]:
    words = [w for w in _WORD.findall(constraint.lower())
             if w not in _STOPWORDS]
    return list(dict.fromkeys(words))


def _covered(constraint: str, haystack_norm: str) -> bool:
    ids = _SNAKE_ID.findall(constraint.lower())
    if ids and all(_norm(i) in haystack_norm for i in ids):
        return True
    words = _keywords(constraint)
    if not words:
        return _norm(constraint) in haystack_norm
    hits = sum(1 for w in words if w in haystack_norm)
    return hits >= max(1, round(len(words) * 0.6))


def register_coverage_gaps(
    register_text: str,
    register_rows: int,
    constraints: Sequence[str],
    *,
    register_name: str = "constraint register",
) -> list[str]:
    """Gap when the register omits constraints/check families."""
    wanted = [c for c in constraints if c and c.strip()]
    if not wanted:
        return []
    haystack = _norm(register_text)
    missing = [c for c in wanted if not _covered(c, haystack)]
    gaps: list[str] = []
    if register_rows and register_rows < len(wanted):
        gaps.append(
            f"{register_name} has {register_rows} row(s) for "
            f"{len(wanted)} constraint(s)/check families; add one row "
            "per constraint with numeric evidence (measured value vs "
            "limit, pass/fail) -- omitted rows score as failed checks")
    if missing:
        gaps.append(
            f"{register_name} does not cover: "
            + "; ".join(missing[:12])
            + "; add a register row for each, with measured numeric "
            "evidence, not just a claim")
    return gaps


def self_check_gaps(
    texts: Sequence[str],
    constraints: Sequence[str],
) -> list[str]:
    """Gap when a hard constraint lacks measured-vs-limit evidence.

    Evidence = a line/row naming the constraint (id or keywords)
    carrying at least two numbers (measured and limit) or an
    explicit pass/fail next to a number. A bare "all checks pass"
    claim is not evidence (T09/T27 overclaim shape).
    """
    wanted = [c for c in constraints if c and c.strip()]
    if not wanted:
        return []
    lines: list[str] = []
    for text in texts:
        lines.extend(text.splitlines())
    missing: list[str] = []
    for constraint in wanted:
        ids = _SNAKE_ID.findall(constraint.lower())
        words = _keywords(constraint)
        found = False
        for line in lines:
            low = line.lower()
            named = bool(ids) and all(i in low for i in ids)
            if not named and words:
                named = sum(1 for w in words if w in low) >= max(
                    1, round(len(words) * 0.6))
            if not named:
                continue
            numbers = _NUMBER.findall(line)
            verdict = bool(re.search(r"\b(pass|fail|ok|ng)\b", low))
            if len(numbers) >= 2 or (numbers and verdict):
                found = True
                break
        if not found:
            missing.append(constraint)
    if not missing:
        return []
    return [
        "hard-constraint self-check missing numeric evidence "
        "(measured value vs limit, pass/fail) for: "
        + "; ".join(missing[:12])
        + "; record one self-check row per constraint with the "
        "measured number and the limit it was checked against"]


def structure_gaps(
    path: str,
    fmt: str,
    required_sections: Sequence[str],
    extracted: Mapping[str, Any],
    *,
    verification: str = "",
) -> list[str]:
    """Gap when declared headers/sheets/sections/JSON are absent."""
    sections = [s for s in required_sections if s and s.strip()]
    if extracted.get("error"):
        # Unreadable container: format checks elsewhere judge it;
        # structure cannot be assessed, do not invent a gap.
        return []
    text = str(extracted.get("text") or "")
    gaps: list[str] = []
    fmt = (fmt or "").lower().lstrip(".")
    if fmt == "csv" and sections:
        header = [str(h) for h in extracted.get("header") or []]
        header_norm = {_norm(h) for h in header}
        missing = [s for s in sections if _norm(s) not in header_norm]
        if missing:
            gaps.append(
                f"deliverable {path} header row is missing declared "
                f"column(s): {', '.join(missing)} (found: "
                f"{', '.join(header[:30]) or 'none'}); use the exact "
                "declared header names in the first row")
        return gaps
    if fmt == "xlsx" and sections:
        sheets = [str(s) for s in extracted.get("sheets") or []]
        sheet_norm = {_norm(s) for s in sheets}
        text_norm = _norm(text)
        missing = []
        for section in sections:
            if _SNAKE_ID.fullmatch(section.strip().lower()):
                # Sheet-like names must be real sheets, not cell text:
                # verifiers look sheets up by name (T09 calc_book).
                if _norm(section) not in sheet_norm:
                    missing.append(section)
            elif _norm(section) not in text_norm:
                missing.append(section)
        if missing:
            gaps.append(
                f"deliverable {path} is missing declared sheet(s)/"
                f"section(s): {', '.join(missing)} (sheets found: "
                f"{', '.join(sheets) or 'none'}); create sheets with "
                "exactly the declared names")
        return gaps
    if sections and fmt in ("md", "markdown", "dxf", "ifc"):
        text_norm = _norm(text)
        missing = [s for s in sections if _norm(s) not in text_norm]
        if missing:
            gaps.append(
                f"deliverable {path} is missing declared section(s): "
                + ", ".join(missing)
                + "; add each as a heading/section with that wording")
    if fmt in ("md", "markdown", "txt") and (
            "json" in verification.lower()
            or any("json" in s.lower() for s in sections)):
        blocks = re.findall(r"```json\s*(.*?)```", text, re.DOTALL)
        ok = False
        for block in blocks:
            try:
                json.loads(block)
                ok = True
            except (ValueError, TypeError):
                continue
        if not ok:
            gaps.append(
                f"deliverable {path} has no parseable ```json fenced "
                "block; add the required machine-readable JSON block "
                "exactly as declared")
    return gaps


def _row_amount(row: Sequence[Any]) -> float | None:
    for cell in reversed(list(row)):
        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
            return float(cell)
        if isinstance(cell, str):
            cleaned = cell.replace("$", "").replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                continue
    return None


def cost_consistency_gaps(
    extracted_by_path: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Gap when a declared total disagrees with its line items.

    Within one file (csv rows or xlsx sheet rows): a row labelled
    total/package/grand with an amount is the declared total; the
    other labelled amount rows are line items. Their sum must match
    the declared total (T09: $181,500 claimed vs $111,008 in the
    ledger the verifier read).
    """
    gaps: list[str] = []
    for path, extracted in extracted_by_path.items():
        row_groups: list[list[Sequence[Any]]] = []
        rows = extracted.get("rows") or []
        if rows:
            row_groups.append(rows)
        for sheet_rows in (extracted.get("sheet_rows") or {}).values():
            if sheet_rows:
                row_groups.append(sheet_rows)
        for group in row_groups:
            declared: float | None = None
            items: list[float] = []
            for row in group:
                if not row:
                    continue
                label = " ".join(
                    str(c) for c in row if isinstance(c, str)).lower()
                amount = _row_amount(row)
                if amount is None or not label.strip():
                    continue
                if re.search(r"\b(grand\s+)?total\b|package\s+(cost|price|total)",
                             label):
                    declared = amount
                elif re.search(r"subtotal|header|amount|cost\s*$", label) \
                        and amount == 0:
                    continue
                else:
                    items.append(amount)
            if declared is None or len(items) < 3:
                continue
            total = sum(items)
            if abs(total - declared) > max(1.0, abs(declared) * 0.02):
                gaps.append(
                    f"cost inconsistency in {path}: declared total "
                    f"{declared:,.2f} but line items sum to "
                    f"{total:,.2f}; make the total equal the sum of "
                    "its ledger line items (one cost basis everywhere)")
    return gaps
