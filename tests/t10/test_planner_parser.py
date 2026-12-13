from __future__ import annotations

from ple.planner.parser import parse_instruction


def test_parser_extracts_t10_standards_files_constraints_and_requirements() -> None:
    text = """
    Verify and compare spread footing vs aggregate pier for 6 buildings.
    Reference FHWA-NHI-06-088, FHWA-NHI-17-037, ASCE 7, and campus_t10.json.
    Module t10_foundation_comparison.py, output Markdown report.
    Requirements: FS >= 3.0, <= 25.4 mm, <= 12.7 mm.
    """
    parsed = parse_instruction(text)

    assert "compare" in parsed.verbs
    assert "verify" in parsed.verbs
    assert "FHWA-NHI-06-088" in parsed.standards
    assert "FHWA-NHI-17-037" in parsed.standards
    assert "ASCE 7" in parsed.standards
    assert "campus_t10.json" in parsed.files
    assert "t10_foundation_comparison.py" in parsed.files
    assert "md" in parsed.formats
    assert any("FS" in c for c in parsed.constraints)
    assert any("25.4" in c for c in parsed.constraints)
