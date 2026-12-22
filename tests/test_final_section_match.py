#!/usr/bin/env python3
"""2026-12-22 final-check section matching regression.

Gate-cleared T07/T16 deliverables failed final check with every
section "missing": final used grep -F exact on tag-stripped OOXML
(split runs -> extra spaces, & -> &amp;), gate used ET paragraph
text + normalized matching. Also docx missing sections never entered
det_gaps, so VERIFY repair never saw them.
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."),
)
from ple.quality.artifact_check import ArtifactFinalizer
from ple.quality.register_gate import structure_gaps


class FakeSession:
    def __init__(self, cwd):
        self.cwd = cwd

    async def exec(self, cmd):
        r = subprocess.run(
            ["bash", "-c", cmd], cwd=self.cwd,
            capture_output=True, text=True, timeout=60,
        )
        return {"exit_code": r.returncode, "output": r.stdout}


def make_docx(path, paragraphs_xml):
    body = "".join(f"<w:p>{p}</w:p>" for p in paragraphs_xml)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml)
        z.writestr("[Content_Types].xml", "<Types/>")


def run_checks():
    with tempfile.TemporaryDirectory() as td:
        # Split runs + escaped ampersand, as generate scripts produce.
        make_docx(os.path.join(td, "memo.docx"), [
            "<w:r><w:t>1.</w:t></w:r><w:r><w:t>Executive Summary</w:t></w:r>",
            "<w:r><w:t>3. Schedule Feasibility &amp; 11/30 "
            "Resubmittal Commitment</w:t></w:r>",
            "<w:r><w:t>Body text.</w:t></w:r>",
        ])
        fin = ArtifactFinalizer(FakeSession(td), plan=None)
        found, missing, notes = asyncio.run(fin._check_sections(
            "memo.docx", "docx",
            ["1. Executive Summary",
             "3. Schedule Feasibility & 11/30 Resubmittal Commitment",
             "4. Prerequisites & Action Items"],
        ))
        assert found == [
            "1. Executive Summary",
            "3. Schedule Feasibility & 11/30 Resubmittal Commitment",
        ], (found, missing, notes)
        assert missing == ["4. Prerequisites & Action Items"], missing

        # Auto-numbered heading: number not in text.
        make_docx(os.path.join(td, "auto.docx"), [
            "<w:r><w:t>Executive Summary</w:t></w:r>",
        ])
        found, missing, _ = asyncio.run(fin._check_sections(
            "auto.docx", "docx", ["1. Executive Summary"]))
        assert found == ["1. Executive Summary"] and not missing, (found, missing)

    # docx missing sections must surface as structure gaps (det_gaps).
    gaps = structure_gaps(
        "memo.docx", "docx",
        ["1. Executive Summary", "4. Prerequisites & Action Items"],
        {"text": "1. Executive Summary\nBody."},
    )
    assert len(gaps) == 1 and "Prerequisites" in gaps[0], gaps
    gaps = structure_gaps(
        "memo.docx", "docx", ["1. Executive Summary"],
        {"text": "1. Executive Summary\nBody."},
    )
    assert gaps == [], gaps
    print("test_final_section_match: 4/4 passed")


if __name__ == "__main__":
    run_checks()
