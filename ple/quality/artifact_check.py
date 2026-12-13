"""Contract-driven deliverable final check (WP2-5, Rev 3.0 section 5.1,
module M-08 -- this module lives in ``ple.quality``; ``ple.artifact_check``
is only a thin re-export shim so existing imports keep working).

``ArtifactFinalizer`` checks every deliverable in a ``TaskPlan`` against
the files the worker actually produced in the session workdir, and builds
an honest final message from the results: a deliverable that is missing,
empty, in the wrong format, or missing a required section is reported as
NOT completed, never as done.

Rules:

- Standard library only, no new dependencies, no API keys anywhere.
- Read-only: every check runs through ``session.exec`` and never writes.
- All paths are relative to the session workdir (``exec`` runs ``bash -c``
  there); paths are shell-quoted before use.
- A check that cannot run at all (missing ``file`` command, no text
  extractor, unknown format) is recorded in ``notes`` and does not by
  itself fail the deliverable; a check that runs and disagrees does fail
  it. Every failure leaves its reason in ``notes`` -- nothing fails
  silently.

``plan_schema`` (WP2-1) is being written in parallel and has not landed
yet, so it is imported only under ``TYPE_CHECKING``: this module stays
importable until it does, and at runtime a plan is only duck-typed
(``.deliverables`` of objects with ``.path`` / ``.format`` /
``.required_sections``). The import below is the WP2-1 interface the
task specifies: ``from ..plan_schema import TaskPlan, Deliverable``.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

__all__ = ["CheckResult", "ArtifactFinalizer", "build_final_message"]


# Expected ``file --brief`` output tokens per deliverable format.
# Matched case-insensitively as substrings of the ``file`` output.
# P4 fix 4: real `file` output for OOXML is "Microsoft Excel 2007+"
# / "Microsoft Word 2007+" (no "Zip"), DXF is "AutoCAD Drawing
# Exchange Format ..." and UTF-8 markdown is "Unicode text" -- the
# old token sets false-flagged all three as format mismatch (T09).
_FORMAT_TOKENS = {
    "pdf": ("PDF",),
    "xlsx": ("Zip", "Excel", "Microsoft", "OOXML", "OpenDocument"),
    "docx": ("Zip", "Word", "Microsoft", "OOXML", "OpenDocument"),
    "pptx": ("Zip", "PowerPoint", "Microsoft", "OOXML"),
    "csv": ("text", "ASCII", "CSV", "Unicode", "UTF-8"),
    "md": ("text", "ASCII", "Unicode", "UTF-8", "Markdown"),
    "txt": ("text", "ASCII", "Unicode", "UTF-8"),
    "json": ("text", "ASCII", "JSON", "Unicode", "UTF-8"),
    "zip": ("Zip",),
    "png": ("PNG",),
    # Text-based CAD formats WP2-1 allows (FORMATS in plan_schema.py):
    # DXF and IFC (STEP Part 21) are ASCII text, so they are checked
    # like the other text formats rather than skipped as unknown.
    "dxf": ("text", "ASCII", "AutoCAD", "DXF", "Drawing Exchange"),
    "ifc": ("text", "ASCII", "Unicode", "UTF-8"),
}

# Formats whose contents are plain text: sections are grepped directly.
_TEXT_FORMATS = {"csv", "md", "txt", "json", "dxf", "ifc"}
# OOXML / Office formats: text is extracted from the zip of XML parts.
_OOXML_FORMATS = {"xlsx", "docx", "pptx"}

_FORMAT_ALIASES = {
    "markdown": "md",
    "text": "txt",
    "excel": "xlsx",
    "word": "docx",
    "powerpoint": "pptx",
}


def _normalize_format(fmt):
    """Normalise a deliverable format label to a lookup key."""
    key = (fmt or "").strip().lower().lstrip(".")
    return _FORMAT_ALIASES.get(key, key)


def _parse_ls_size(output, path, notes):
    """Parse the byte size out of ``ls -l`` output.

    Returns the size as int, 0 for a directory listing, or None when the
    size cannot be determined (the caller then fails closed with a note).
    """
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


def _ooxml_extract_command(quoted_path):
    """Shell command extracting text from an OOXML file (xlsx/docx/pptx).

    Plain ``zipfile`` over the XML parts -- no openpyxl needed, so this
    stays standard-library only. Prints the concatenated text with tags
    stripped, or nothing when the file is not a readable zip.
    """
    code = (
        "import sys, zipfile, re; "
        "z = zipfile.ZipFile(sys.argv[-1]); "
        "sys.stdout.write(' '.join(re.sub('<[^>]+>', ' ', "
        "z.read(n).decode('utf-8', 'replace')) "
        "for n in z.namelist() if n.endswith('.xml')))"
    )
    return f'python3 -c "{code}" -- {quoted_path}'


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

    @property
    def passed(self) -> bool:
        return (
            self.exists
            and self.non_empty
            and self.format_ok
            and not self.sections_missing
        )


class ArtifactFinalizer:
    """Check a plan's deliverables against the files in the workdir.

    Args:
        session: a ``taskbridge.Session`` (exec / read_file / write_file /
            log / time_left). Only ``exec`` is used here, and only to read.
        plan: a ``TaskPlan`` (WP2-1 interface) with ``.deliverables``.
    """

    def __init__(self, session, plan):
        self.session = session
        self.plan = plan

    async def check_all(self) -> list[CheckResult]:
        """Check every deliverable in the plan, in plan order."""
        results = []
        for deliverable in self.plan.deliverables:
            results.append(await self._check_one(deliverable))
        return results

    async def _check_one(self, deliverable) -> CheckResult:
        path = deliverable.path
        fmt = _normalize_format(getattr(deliverable, "format", ""))
        required = list(getattr(deliverable, "required_sections", []) or [])
        notes: list[str] = []
        quoted = shlex.quote(path)

        # 1. Existence + size via ls -l (a missing path makes ls fail).
        ls_res = await self.session.exec(f"ls -l -- {quoted}")
        if ls_res["exit_code"] != 0:
            notes.append(f"file not found: {path}")
            # format_ok stays True: the format check could not run at
            # all, and the failure is already captured by exists=False.
            return CheckResult(
                path=path, exists=False, non_empty=False, format_ok=True,
                notes=notes,
            )
        size = _parse_ls_size(ls_res["output"], path, notes)
        if size is None:
            notes.append(f"could not determine size from ls output: {path}")
            non_empty = False
        else:
            non_empty = size > 0

        # 2. Format via `file --brief` against the expected mapping.
        format_ok = await self._check_format(fmt, quoted, notes)

        # 3. Required sections via grep -F -i (directly, or on text
        # extracted from pdf / OOXML).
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
        )

    async def _check_format(self, fmt, quoted_path, notes) -> bool:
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
        # P4 fix 4: `file` wording varies by version/locale; fall
        # back to magic bytes / text head before declaring mismatch.
        if await self._magic_ok(fmt, quoted_path):
            notes.append(
                f"format ok by magic bytes ({fmt}); file said: {output}")
            return True
        notes.append(
            f"format mismatch: expected {fmt} "
            f"({'/'.join(expected)}), got: {output}"
        )
        return False

    async def _magic_ok(self, fmt, quoted_path) -> bool:
        """Magic-byte/text-head format confirmation (fix 4)."""
        res = await self.session.exec(
            f"head -c 512 -- {quoted_path} | od -An -tx1 | tr -d ' \\n'")
        hex_head = (res.get("output") or "").strip().lower()
        if not hex_head:
            return False
        if fmt in ("xlsx", "docx", "pptx", "zip"):
            return hex_head.startswith("504b0304")  # PK zip (OOXML)
        if fmt == "pdf":
            return hex_head.startswith("25504446")  # %PDF
        if fmt == "png":
            return hex_head.startswith("89504e47")
        if fmt in ("csv", "md", "txt", "json", "dxf", "ifc"):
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

    async def _check_sections(self, path, fmt, required):
        """Return (found, missing, notes) for the required sections.

        When no text can be extracted at all, both lists are empty and
        the note says the section check was skipped -- that does not fail
        the deliverable.
        """
        sections = [s for s in required if s and s.strip()]
        if not sections:
            return [], [], []
        quoted = shlex.quote(path)
        if fmt in _TEXT_FORMATS:
            return await self._grep_sections(quoted, sections, None)
        extract = await self._resolve_extractor(fmt, quoted)
        if extract is None:
            return [], [], ["section check skipped: no text extractor"]
        return await self._grep_sections(quoted, sections, extract)

    async def _grep_sections(self, quoted_path, sections, extract):
        """Grep each section with ``grep -F -i``; ``extract`` is the shell
        command producing the text to search, or None to grep the file
        directly (text formats)."""
        found, missing, notes = [], [], []
        for section in sections:
            pattern = shlex.quote(section)
            if extract is None:
                cmd = f"grep -F -q -i -- {pattern} {quoted_path}"
            else:
                cmd = (
                    f"{extract} 2>/dev/null | "
                    f"grep -F -q -i -- {pattern}"
                )
            res = await self.session.exec(cmd)
            if res["exit_code"] == 0:
                found.append(section)
            else:
                missing.append(section)
                if res["exit_code"] not in (0, 1):
                    notes.append(
                        "section search failed for "
                        f"'{section}': grep exit {res['exit_code']}"
                    )
        return found, missing, notes

    async def _resolve_extractor(self, fmt, quoted_path):
        """Return a shell command that extracts text from the file, or
        None when no extractor yields any text.

        pdf: pdftotext first, then strings. OOXML: python3 + zipfile
        first, then strings. Anything else has no text extractor.
        """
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
        if not result.exists:
            reasons.append("file not found")
        elif not result.non_empty:
            reasons.append("file is empty")
        if result.exists:
            for note in result.notes:
                if note.startswith("format mismatch:"):
                    reasons.append(note)
        if result.sections_missing:
            reasons.append(
                "missing sections: " + ", ".join(result.sections_missing)
            )
        return reasons

    def build_final_message(
        self, worker_summary: str, results: list[CheckResult]
    ) -> str:
        """Build the honest final message from the check results.

        Lists every deliverable with PASS/FAIL and its failure reasons,
        then the worker summary, then -- only when something failed -- a
        "Not completed:" list. A failed deliverable is never described
        as complete; when everything passed, that is stated explicitly.
        """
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
        lines.append("")
        lines.append("Worker summary:")
        lines.append(worker_summary.strip() or "(no worker summary)")
        if failed:
            lines.append("")
            lines.append("Not completed:")
            for result, detail in failed:
                lines.append(f"- {result.path}: {detail}")
        elif results:
            lines.append("")
            lines.append("All deliverables passed their final checks.")
        return "\n".join(lines)


def build_final_message(worker_summary, results):
    """Builds the honest final message without a session or plan.

    Module-level convenience wrapper around
    :meth:`ArtifactFinalizer.build_final_message`, which uses neither
    the session nor the plan -- only the worker summary and the check
    results. Kept so the ``ple.artifact_check`` re-export shim can
    expose this name at module level.
    """
    return ArtifactFinalizer(None, None).build_final_message(
        worker_summary, results)
