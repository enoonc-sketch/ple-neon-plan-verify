"""T27-specific executable requirement bindings built on canonical RequirementMapper."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


def build_wind_t27_requirement_mapper() -> RequirementMapper:
    """Build executable requirement bindings matching T27 §9 & §10."""

    def _has_section(sec_prefix: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
        def _check(state: dict[str, Any]) -> tuple[bool, str]:
            sections = state.get("report_sections", [])
            found = any(sec_prefix.lower() in str(s).lower() for s in sections)
            return found, f"section '{sec_prefix}' {'present' if found else 'MISSING'}"

        return _check

    def _has_verifier_family(family: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
        def _check(state: dict[str, Any]) -> tuple[bool, str]:
            fam_map: dict[str, bool] = state.get("verifier_families", {})
            if family not in fam_map:
                return False, f"check family '{family}' NOT REGISTERED"
            return fam_map[family], f"check family '{family}'={'PASS' if fam_map[family] else 'FAIL'}"

        return _check

    def _check_pdf_nonzero(state: dict[str, Any]) -> tuple[bool, str]:
        pages = int(state.get("pdf_page_count", 0))
        return pages >= 2, f"pdf_page_count={pages} (requires >=2)"

    def _check_dxf_non_placeholder(state: dict[str, Any]) -> tuple[bool, str]:
        entity_count = int(state.get("dxf_entity_count", 0))
        has_placeholder = bool(state.get("dxf_has_placeholder_text", False))
        ok = entity_count >= 20 and not has_placeholder
        return ok, f"dxf_entities={entity_count}, placeholder={has_placeholder}"

    def _check_dual_basis_columns(state: dict[str, Any]) -> tuple[bool, str]:
        cols = {str(c).lower() for c in state.get("wall_table_columns", [])}
        ok = any("lrfd" in c for c in cols) and any("asd" in c for c in cols)
        return ok, f"columns={sorted(cols)}"

    mapper = RequirementMapper()
    reqs = [
        ExecutableRequirement(
            "R01", "Section 1 Executive Summary", "report.pdf", "Section 1", True, _has_section("Section 1")
        ),
        ExecutableRequirement(
            "R02", "Section 2 ASCE 7 Parameters", "report.pdf", "Section 2", True, _has_section("Section 2")
        ),
        ExecutableRequirement(
            "R03", "Section 3 Diaphragm Analysis", "report.pdf", "Section 3", True, _has_section("Section 3")
        ),
        ExecutableRequirement(
            "R04", "Section 4 Shear Wall Distribution", "report.pdf", "Section 4", True, _has_section("Section 4")
        ),
        ExecutableRequirement(
            "R05", "Appendix Dual Verification Log", "report.pdf", "Appendix", True, _has_section("Appendix")
        ),
        ExecutableRequirement(
            "R06", "LRFD & ASD Dual Columns", "tables.xlsx", "LRFD/ASD", True, _check_dual_basis_columns
        ),
        ExecutableRequirement(
            "R07", "PDF Page Integrity", "report.pdf", "pdf_page_count", True, _check_pdf_nonzero
        ),
        ExecutableRequirement(
            "R08", "DXF Non-Placeholder Geometry", "diaphragm.dxf", "dxf_entities", True, _check_dxf_non_placeholder
        ),
        ExecutableRequirement(
            "R09",
            "Windward Integral Dual Check",
            "verifier_ledger.json",
            "WINDWARD_MOMENT_INTEGRAL_DUAL",
            True,
            _has_verifier_family("WINDWARD_MOMENT_INTEGRAL_DUAL"),
        ),
        ExecutableRequirement(
            "R10",
            "Parapet Inclusion Gate",
            "verifier_ledger.json",
            "PARAPET_GCPN_INCLUSION",
            True,
            _has_verifier_family("PARAPET_GCPN_INCLUSION"),
        ),
        ExecutableRequirement(
            "R11",
            "16 psf Minimum Envelope Gate",
            "verifier_ledger.json",
            "MIN_16PSF_ENVELOPE",
            True,
            _has_verifier_family("MIN_16PSF_ENVELOPE"),
        ),
        ExecutableRequirement(
            "R12",
            "Global Static Equilibrium Gate",
            "verifier_ledger.json",
            "GLOBAL_STATIC_EQUILIBRIUM",
            True,
            _has_verifier_family("GLOBAL_STATIC_EQUILIBRIUM"),
        ),
        ExecutableRequirement(
            "R13",
            "Negative Torsion No-Reduction",
            "verifier_ledger.json",
            "NEGATIVE_TORSION_NO_REDUCTION",
            True,
            _has_verifier_family("NEGATIVE_TORSION_NO_REDUCTION"),
        ),
        ExecutableRequirement(
            "R14",
            "Collector Boundary Zero",
            "verifier_ledger.json",
            "COLLECTOR_BOUNDARY_ZERO",
            True,
            _has_verifier_family("COLLECTOR_BOUNDARY_ZERO"),
        ),
        ExecutableRequirement(
            "R15",
            "Multi-Case Non-Degeneracy",
            "verifier_ledger.json",
            "MULTI_CASE_NON_DEGENERACY",
            True,
            _has_verifier_family("MULTI_CASE_NON_DEGENERACY"),
        ),
    ]
    for req in reqs:
        mapper.register(req)
    return mapper
