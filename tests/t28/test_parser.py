from __future__ import annotations

from ple.planner.parser import parse_instruction


def test_parse_t28_instruction_extracts_standards_and_files() -> None:
    text = (
        "Extract seismic parameters per ASCE 7-16, compute Cs and Fpx, "
        "verify ASD 0.7E and snow >= 30 psf, and write seismic_t28.json."
    )
    parsed = parse_instruction(text)
    assert any("ASCE 7" in s for s in parsed.standards)
    assert "seismic_t28.json" in parsed.files
    assert len(parsed.verbs) >= 2


def test_parse_instruction_returns_constraints() -> None:
    text = "Verify snow load >= 30 psf and building height <= 48.8 m per ASCE 7-16."
    parsed = parse_instruction(text)
    assert len(parsed.constraints) >= 2
    assert len(parsed.standards) >= 1
