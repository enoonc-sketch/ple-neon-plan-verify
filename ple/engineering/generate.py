"""Programmatic deliverable generation from the engineering ledger.

(Rev 3.0 section 13.1, section 15.4 Phase 3, module M-07.)

Deliverables are generated from the ledger, never hand-typed by the
model. The spec names *which* outputs to produce and *which* ledger
paths fill them; every number in a generated file comes from the
ledger at generation time.

THE NO-HAND-TYPED-NUMBERS RULE
    A table cell in the spec is either a string label or
    ``{"ledger": "<ledger path>"}``. Any bare ``int`` / ``float`` in a
    table cell raises ``ValueError("numbers must come from the ledger,
    not the spec")``. Section text may contain ``"{ledger:<path>}"``
    placeholders, which are resolved from the ledger; an unresolvable
    placeholder raises ``KeyError``. There is no way to smuggle a
    number into a deliverable through the spec: the only numbers that
    reach a file are ledger values.

FALLBACK BEHAVIOUR
    Optional libraries are imported inside the renderer functions,
    never at module top, so this module imports fine without them:

    - ``xlsx`` needs openpyxl. When it is missing, one CSV per table
      is written instead and a fallback is recorded.
    - ``docx`` needs python-docx. When it is missing, Markdown is
      written instead and a fallback is recorded.
    - ``pdf`` needs reportlab. When it is missing, generation raises
      a ``RuntimeError`` naming the missing library; the caller falls
      back (for example to Markdown) instead of silently producing a
      degraded PDF.
    - ``dxf`` is written by a standard-library text writer (HEADER /
      TABLES with a layer, ENTITIES with LINE and TEXT entities).
    - ``json`` / ``md`` / ``txt`` / ``csv`` are standard library only.

    ``generate()`` returns ``{"files": [...], "fallbacks": [...]}``;
    ``files`` lists every file actually written (including fallback
    files) with its path relative to ``outdir``, its format and its
    byte count, and ``fallbacks`` lists one human-readable string per
    degraded output.

Output paths must be relative and must not contain ``".."``
segments; absolute paths are rejected.
"""

import csv
import io
import json
import re
from pathlib import Path

FORMATS = ("xlsx", "docx", "dxf", "pdf", "json", "md", "txt", "csv")

NUMBERS_FROM_LEDGER = "numbers must come from the ledger, not the spec"

_PLACEHOLDER_RE = re.compile(r"\{ledger:([^}]+)\}")
_INDEX_RE = re.compile(r"\[(\d+)\]")
_SEGMENT_RE = re.compile(r"^([^\[\]]*)((?:\[\d+\])*)$")
_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:")


def resolve_ledger_path(ledger, path):
    """Resolves a dotted ledger path to its value.

    Path syntax: dot-separated keys with ``[index]`` for lists, for
    example ``"parameters.Kzt.value"``,
    ``"parameters.shear.per_scenario.W01"``, ``"register[0].value"``
    or ``"scenarios[1].scenario_id"``.

    Raises:
        KeyError: With a clear message naming the full path and the
            segment that failed, when any key or index is missing.
    """
    if not isinstance(path, str) or not path:
        raise KeyError(
            f"ledger path must be a non-empty string, got {path!r}")
    current = ledger
    for segment in path.split("."):
        match = _SEGMENT_RE.match(segment)
        if not match:
            raise KeyError(
                f"ledger path {path!r}: cannot parse segment "
                f"{segment!r}")
        key, brackets = match.group(1), match.group(2)
        if key:
            if not isinstance(current, dict) or key not in current:
                raise KeyError(
                    f"ledger path {path!r}: no key {key!r} at segment "
                    f"{segment!r}")
            current = current[key]
        for index_text in _INDEX_RE.findall(brackets):
            index = int(index_text)
            if not isinstance(current, (list, tuple)) \
                    or index >= len(current):
                raise KeyError(
                    f"ledger path {path!r}: no index [{index}] at "
                    f"segment {segment!r}")
            current = current[index]
    return current


def _format_value(value):
    """Formats a resolved ledger value for a text context.

    Numbers keep full round-trip precision; a parameter-record dict
    (``{"value": ..., "unit": ...}``) renders as ``"value unit"``;
    anything else renders as JSON.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "value" in value:
        text = _format_value(value["value"])
        unit = value.get("unit")
        return f"{text} {unit}".strip() if unit else text
    return json.dumps(value, ensure_ascii=False)


def _resolve_cell(cell, ledger, where):
    """Resolves one table cell: a string label, or a ledger reference.

    Raises:
        ValueError: With the no-hand-typed-numbers message for any
            bare ``int`` / ``float``, and for any other cell shape.
    """
    if isinstance(cell, str):
        return cell
    if isinstance(cell, (int, float)):
        raise ValueError(NUMBERS_FROM_LEDGER)
    if isinstance(cell, dict):
        if set(cell) != {"ledger"} \
                or not isinstance(cell.get("ledger"), str):
            raise ValueError(
                f"{where}: a table cell must be a string label or "
                f'{{"ledger": "<path>"}}, got {cell!r}')
        return resolve_ledger_path(ledger, cell["ledger"])
    raise ValueError(
        f"{where}: a table cell must be a string label or "
        f'{{"ledger": "<path>"}}, got {cell!r}')


def _resolve_text(text, ledger, where):
    """Resolves ``"{ledger:<path>}"`` placeholders in section text."""
    if not isinstance(text, str):
        raise ValueError(f"{where}: section text must be a string")
    return _PLACEHOLDER_RE.sub(
        lambda match: _format_value(
            resolve_ledger_path(ledger, match.group(1).strip())),
        text)


def _validate_output_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError(
            f"output path must be a non-empty string, got {path!r}")
    if path.startswith(("/", "\\")) or _ABSOLUTE_RE.match(path):
        raise ValueError(
            f"output path {path!r} must be relative, not absolute")
    if ".." in Path(path).parts:
        raise ValueError(
            f"output path {path!r} must not contain '..' segments")


def _resolve_output(output, ledger):
    """Validates one spec output and resolves all its ledger refs."""
    if not isinstance(output, dict):
        raise ValueError("each output in the spec must be an object")
    path = output.get("path")
    _validate_output_path(path)
    fmt = output.get("format")
    if fmt is None:
        fmt = Path(path).suffix.lstrip(".")
    fmt = str(fmt).lower()
    if fmt not in FORMATS:
        raise ValueError(
            f"unsupported format {fmt!r} for output {path!r}; "
            f"expected one of {sorted(FORMATS)}")
    title = output.get("title", "")
    if not isinstance(title, str):
        raise ValueError(
            f"output {path!r}: title must be a string")
    tables = []
    for table in output.get("tables") or []:
        if not isinstance(table, dict):
            raise ValueError(
                f"output {path!r}: each table must be an object")
        name = table.get("name", "")
        if not isinstance(name, str):
            raise ValueError(
                f"output {path!r}: table name must be a string")
        columns = table.get("columns") or []
        if not isinstance(columns, list) \
                or not all(isinstance(c, str) for c in columns):
            raise ValueError(
                f"table {name!r}: columns must be a list of strings")
        rows = []
        for row in table.get("rows") or []:
            if not isinstance(row, list):
                raise ValueError(
                    f"table {name!r}: each row must be a list")
            if len(row) != len(columns):
                raise ValueError(
                    f"table {name!r}: row has {len(row)} cells but "
                    f"the table has {len(columns)} columns")
            rows.append([
                _resolve_cell(cell, ledger, f"table {name!r}")
                for cell in row
            ])
        tables.append({
            "name": name,
            "columns": list(columns),
            "rows": rows,
        })
    sections = []
    for section in output.get("sections") or []:
        if not isinstance(section, dict):
            raise ValueError(
                f"output {path!r}: each section must be an object")
        title_text = section.get("title", "")
        if not isinstance(title_text, str):
            raise ValueError(
                f"output {path!r}: section title must be a string")
        sections.append({
            "title": title_text,
            "text": _resolve_text(
                section.get("text", ""), ledger,
                f"output {path!r} section {title_text!r}"),
        })
    return {
        "path": path,
        "format": fmt,
        "title": title,
        "tables": tables,
        "sections": sections,
    }


def generate(spec, ledger, outdir):
    """Generates every output in ``spec`` from ``ledger`` into ``outdir``.

    Args:
        spec: ``{"outputs": [{"path", "format", "title", "tables",
            "sections"}]}``; see the module docstring for the cell
            rule and the fallback behaviour.
        ledger: Ledger dict (as produced by
            :mod:`ple.engineering.ledger`).
        outdir: Directory the files are written under; parent
            directories are created as needed.

    Returns:
        ``{"files": [{"path", "format", "bytes"}], "fallbacks": [str]}``,
        where each file ``path`` is relative to ``outdir``.
    """
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object with an 'outputs' list")
    outputs = spec.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        raise ValueError("spec must contain a non-empty 'outputs' list")
    outdir = Path(outdir)
    files = []
    fallbacks = []
    for output in outputs:
        resolved = _resolve_output(output, ledger)
        target = outdir / resolved["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        renderer = _RENDERERS[resolved["format"]]
        records, notes = renderer(resolved, target, outdir)
        files.extend(records)
        fallbacks.extend(notes)
    return {"files": files, "fallbacks": fallbacks}


def _record(path, outdir, fmt, nbytes):
    try:
        rel = str(path.relative_to(outdir))
    except ValueError:
        rel = str(path)
    return {"path": rel, "format": fmt, "bytes": nbytes}


def _write_text(target, outdir, fmt, text):
    data = text.encode("utf-8")
    target.write_bytes(data)
    return [_record(target, outdir, fmt, len(data))], []


def _safe_name(name):
    cleaned = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_"
        for ch in str(name))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "table"


def _sheet_name(name, used):
    cleaned = "".join(
        ch for ch in str(name) if ch not in "[]:*?/\\")
    cleaned = cleaned[:31] or "Sheet"
    candidate = cleaned
    suffix = 2
    while candidate in used:
        candidate = f"{cleaned[:28]}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _cell_for_xlsx(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return _format_value(value)


def _render_xlsx(resolved, target, outdir):
    try:
        import openpyxl
    except ImportError:
        return _xlsx_fallback_csv(resolved, target, outdir)
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = resolved["title"]
    used = set()
    for table in resolved["tables"]:
        sheet = workbook.create_sheet(_sheet_name(table["name"], used))
        sheet.append(list(table["columns"]))
        for row in table["rows"]:
            sheet.append([_cell_for_xlsx(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    data = buffer.getvalue()
    target.write_bytes(data)
    return [_record(target, outdir, "xlsx", len(data))], []


def _csv_text(tables, title=None):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    if title:
        writer.writerow([f"# {title}"])
    for table in tables:
        if len(tables) > 1:
            writer.writerow([f"# table: {table['name']}"])
        writer.writerow(table["columns"])
        for row in table["rows"]:
            writer.writerow([
                cell if isinstance(cell, (str, int, float, bool))
                or cell is None else _format_value(cell)
                for cell in row
            ])
    return buffer.getvalue()


def _xlsx_fallback_csv(resolved, target, outdir):
    records = []
    written = []
    for table in resolved["tables"]:
        csv_path = target.with_name(
            f"{target.stem}_{_safe_name(table['name'])}.csv")
        text = _csv_text([table])
        csv_path.write_text(text, encoding="utf-8")
        records.append(_record(
            csv_path, outdir, "csv", len(text.encode("utf-8"))))
        written.append(csv_path.name)
    note = (
        "openpyxl is not installed: wrote "
        f"{resolved['path']} as one CSV per table "
        f"({', '.join(written)}) instead of xlsx")
    return records, [note]


def _markdown_text(resolved):
    parts = []
    if resolved["title"]:
        parts.append(f"# {resolved['title']}\n")
    for section in resolved["sections"]:
        if section["title"]:
            parts.append(f"## {section['title']}\n")
        if section["text"]:
            parts.append(f"{section['text']}\n")
    for table in resolved["tables"]:
        if table["name"]:
            parts.append(f"### {table['name']}\n")
        columns = table["columns"]
        if columns:
            escaped = [c.replace("|", "\\|") for c in columns]
            parts.append("| " + " | ".join(escaped) + " |")
            parts.append("| " + " | ".join("---" for _ in columns) + " |")
            for row in table["rows"]:
                cells = [
                    _format_value(cell).replace("|", "\\|")
                    for cell in row
                ]
                parts.append("| " + " | ".join(cells) + " |")
        parts.append("")
    return "\n".join(parts)


def _render_docx(resolved, target, outdir):
    try:
        import docx
    except ImportError:
        md_path = target.with_suffix(".md")
        text = _markdown_text(resolved)
        md_path.write_text(text, encoding="utf-8")
        note = (
            "python-docx is not installed: wrote "
            f"{resolved['path']} as Markdown ({md_path.name}) "
            "instead of docx")
        return [_record(md_path, outdir, "md",
                        len(text.encode("utf-8")))], [note]
    document = docx.Document()
    if resolved["title"]:
        document.add_heading(resolved["title"], level=0)
    for section in resolved["sections"]:
        if section["title"]:
            document.add_heading(section["title"], level=1)
        if section["text"]:
            document.add_paragraph(section["text"])
    for table in resolved["tables"]:
        if table["name"]:
            document.add_heading(table["name"], level=2)
        if not table["columns"]:
            document.add_paragraph("(table has no columns)")
            continue
        grid = document.add_table(
            rows=1, cols=len(table["columns"]))
        grid.style = "Table Grid"
        for index, column in enumerate(table["columns"]):
            grid.rows[0].cells[index].text = column
        for row in table["rows"]:
            cells = grid.add_row().cells
            for index, value in enumerate(row):
                cells[index].text = _format_value(value)
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()
    target.write_bytes(data)
    return [_record(target, outdir, "docx", len(data))], []


def _dxf_number(value):
    return repr(float(value))


def _render_dxf(resolved, target, outdir):
    """Minimal valid DXF: HEADER, TABLES (one layer), ENTITIES.

    Table rows become TEXT labels carrying the ledger values; each
    table gets a LINE rule under its heading.
    """
    lines = []

    def add(code, value):
        lines.append(f"{code:>3d}")
        lines.append(str(value))

    def text_entity(x, y, text, height=2.5):
        add(0, "TEXT")
        add(8, "0")
        add(10, _dxf_number(x))
        add(20, _dxf_number(y))
        add(30, "0")
        add(40, _dxf_number(height))
        add(1, text)

    def line_entity(x1, y1, x2, y2):
        add(0, "LINE")
        add(8, "0")
        add(10, _dxf_number(x1))
        add(20, _dxf_number(y1))
        add(30, "0")
        add(11, _dxf_number(x2))
        add(21, _dxf_number(y2))
        add(31, "0")

    add(0, "SECTION")
    add(2, "HEADER")
    add(9, "$ACADVER")
    add(1, "AC1009")
    add(0, "ENDSEC")
    add(0, "SECTION")
    add(2, "TABLES")
    add(0, "TABLE")
    add(2, "LAYER")
    add(5, "2")
    add(330, "0")
    add(100, "AcDbSymbolTable")
    add(70, 1)
    add(0, "LAYER")
    add(5, "10")
    add(330, "2")
    add(100, "AcDbSymbolTableRecord")
    add(100, "AcDbLayerTableRecord")
    add(2, "0")
    add(70, 0)
    add(62, 7)
    add(6, "Continuous")
    add(0, "ENDTAB")
    add(0, "ENDSEC")
    add(0, "SECTION")
    add(2, "ENTITIES")

    y = 100.0
    step = 5.0
    if resolved["title"]:
        text_entity(0.0, y, resolved["title"], height=5.0)
        y -= 2 * step
    for section in resolved["sections"]:
        if section["title"]:
            text_entity(0.0, y, section["title"], height=3.5)
            y -= step
        if section["text"]:
            text_entity(0.0, y, section["text"])
            y -= step
    for table in resolved["tables"]:
        if table["name"]:
            text_entity(0.0, y, table["name"], height=3.5)
            y -= step
        line_entity(0.0, y, 200.0, y)
        y -= step
        if table["columns"]:
            text_entity(0.0, y, " | ".join(table["columns"]))
            y -= step
        for row in table["rows"]:
            label = " | ".join(_format_value(cell) for cell in row)
            text_entity(0.0, y, label)
            y -= step
        y -= step
    add(0, "ENDSEC")
    add(0, "EOF")
    text = "\n".join(lines) + "\n"
    return _write_text(target, outdir, "dxf", text)


def _render_pdf(resolved, target, outdir):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import (
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as exc:
        raise RuntimeError(
            "reportlab is not installed; PDF output needs reportlab "
            "(pip install reportlab)") from exc
    from xml.sax.saxutils import escape

    styles = getSampleStyleSheet()
    story = []
    if resolved["title"]:
        story.append(Paragraph(escape(resolved["title"]),
                               styles["Title"]))
        story.append(Spacer(1, 12))
    for section in resolved["sections"]:
        if section["title"]:
            story.append(Paragraph(escape(section["title"]),
                                   styles["Heading1"]))
        if section["text"]:
            story.append(Paragraph(escape(section["text"]),
                                   styles["Normal"]))
            story.append(Spacer(1, 6))
    for table in resolved["tables"]:
        if table["name"]:
            story.append(Paragraph(escape(table["name"]),
                                   styles["Heading2"]))
        if table["columns"]:
            data = [[escape(c) for c in table["columns"]]]
            for row in table["rows"]:
                data.append([Paragraph(escape(_format_value(cell)),
                                       styles["Normal"])
                             for cell in row])
            grid = Table(data)
            grid.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]))
            story.append(grid)
            story.append(Spacer(1, 12))
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=letter).build(story)
    data = buffer.getvalue()
    target.write_bytes(data)
    return [_record(target, outdir, "pdf", len(data))], []


def _render_json(resolved, target, outdir):
    payload = {
        "title": resolved["title"],
        "sections": resolved["sections"],
        "tables": resolved["tables"],
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    return _write_text(target, outdir, "json", text)


def _render_markdown(resolved, target, outdir):
    return _write_text(target, outdir, "md", _markdown_text(resolved))


def _render_text(resolved, target, outdir):
    parts = []
    if resolved["title"]:
        parts.append(resolved["title"])
        parts.append("=" * len(resolved["title"]))
        parts.append("")
    for section in resolved["sections"]:
        if section["title"]:
            parts.append(section["title"])
            parts.append("-" * len(section["title"]))
        if section["text"]:
            parts.append(section["text"])
        parts.append("")
    for table in resolved["tables"]:
        if table["name"]:
            parts.append(table["name"])
        if table["columns"]:
            parts.append(" | ".join(table["columns"]))
            for row in table["rows"]:
                parts.append(
                    " | ".join(_format_value(cell) for cell in row))
        parts.append("")
    return _write_text(target, outdir, "txt", "\n".join(parts))


def _render_csv(resolved, target, outdir):
    text = _csv_text(resolved["tables"], title=resolved["title"] or None)
    return _write_text(target, outdir, "csv", text)


_RENDERERS = {
    "xlsx": _render_xlsx,
    "docx": _render_docx,
    "dxf": _render_dxf,
    "pdf": _render_pdf,
    "json": _render_json,
    "md": _render_markdown,
    "txt": _render_text,
    "csv": _render_csv,
}
