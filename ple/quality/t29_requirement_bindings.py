"""ple/quality/t29_requirement_bindings.py — T29 8/8 requirement bindings for canonical RequirementMapper."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


def build_t29_requirement_mapper() -> RequirementMapper:
    """Register T29 §9–§10 mandatory deliverables (8/8) onto canonical RequirementMapper."""
    mapper = RequirementMapper()

    def _has_heading(heading: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
        def _check(art: dict[str, Any]) -> tuple[bool, str]:
            md = str(art.get("report_md", ""))
            ok = heading.lower() in md.lower()
            return ok, f"Found '{heading}'" if ok else f"Missing section '{heading}'"

        return _check

    def _check_callout(art: dict[str, Any]) -> tuple[bool, str]:
        callout = str(art.get("drawing_callout", ""))
        has_ga = bool(re.search(r"\b(?:22|20|18|16)\s*GA\b", callout, re.IGNORECASE))
        has_pat = bool(re.search(r"\b36/[4579]\b", callout))
        has_fy = "FY=" in callout.upper()
        ok = has_ga and has_pat and has_fy
        return (
            ok,
            "Callout contains Gauge, Pattern, and Fy" if ok else f"Incomplete callout: {callout}",
        )

    def _check_all_dcr(art: dict[str, Any]) -> tuple[bool, str]:
        summary = art.get("summary_json", {})
        zones: list[dict[str, Any]] = summary.get("zones", []) if isinstance(summary, dict) else []
        if not zones:
            return False, "No zones found in summary_json"
        failures: list[str] = []
        for z in zones:
            dcrs: dict[str, float] = z.get("dcrs", {})
            for k, v in dcrs.items():
                if v > 1.0:
                    failures.append(f"{z['zone_id']}.{k}={v:.3f}")
        if failures:
            return False, f"DCR > 1.00 violations: {', '.join(failures)}"
        return True, f"All 6 limit states <= 1.00 across {len(zones)} zones"

    def _check_diaph_class(art: dict[str, Any]) -> tuple[bool, str]:
        summary = art.get("summary_json", {})
        diaph: dict[str, Any] = (
            summary.get("diaphragm_deflection", {}) if isinstance(summary, dict) else {}
        )
        ok = (
            float(diaph.get("G_prime_weighted_k_in", 0.0)) > 0.0
            and float(diaph.get("delta_total_in", 0.0)) > 0.0
            and diaph.get("classification") in ("FLEXIBLE", "RIGID")
        )
        g_val = diaph.get("G_prime_weighted_k_in")
        cls_val = diaph.get("classification")
        return ok, f"G'={g_val} k/in, class={cls_val}"

    def _check_economy(art: dict[str, Any]) -> tuple[bool, str]:
        summary = art.get("summary_json", {})
        zones: list[dict[str, Any]] = summary.get("zones", []) if isinstance(summary, dict) else []
        patterns = {str(z.get("selected_pattern")) for z in zones if not z.get("is_local_special")}
        gauges = {z.get("gauge") for z in zones if not z.get("is_local_special") and isinstance(z.get("gauge"), (str, int, float))}
        if len(gauges) != 1:
            return False, f"Main roof gauges not uniform: {gauges}"
        if len(zones) >= 2 and len(patterns) < 2:
            return (
                False,
                f"No stepped fastener zoning applied across {len(zones)} zones: {patterns}",
            )
        return True, f"Uniform gauge={next(iter(gauges))}, stepped patterns={sorted(patterns)}"

    bindings = [
        ExecutableRequirement(
            "REQ-SEC1-CALLOUT",
            "Drawing callout in Section 1",
            "drawing_callout",
            "Section 1",
            True,
            _check_callout,
        ),
        ExecutableRequirement(
            "REQ-SEC2-LOADS-ZONES",
            "Loads & zoning map",
            "report_md",
            "Section 2",
            True,
            _has_heading("Section 2"),
        ),
        ExecutableRequirement(
            "REQ-SEC3-SIX-DCR-MATRIX",
            "Six-limit-state DCR table",
            "report_md",
            "Section 3",
            True,
            _has_heading("Section 3"),
        ),
        ExecutableRequirement(
            "REQ-SEC4-DETAILED-CALC",
            "Detailed step-by-step calcs",
            "report_md",
            "Section 4",
            True,
            _has_heading("Section 4"),
        ),
        ExecutableRequirement(
            "REQ-SEC5-QA-NOTES",
            "Installation & QA notes",
            "report_md",
            "Section 5",
            True,
            _has_heading("Section 5"),
        ),
        ExecutableRequirement(
            "REQ-ALL-DCR-LE-1",
            "All 6 DCR <= 1.00",
            "summary_json",
            "zones.*.dcrs",
            True,
            _check_all_dcr,
        ),
        ExecutableRequirement(
            "REQ-DIAPH-STIFFNESS-CLASS",
            "G' & ASCE 7 12.3.1.3 class",
            "summary_json",
            "diaphragm_deflection",
            True,
            _check_diaph_class,
        ),
        ExecutableRequirement(
            "REQ-ZONING-ECONOMY",
            "Uniform gauge + stepped zoning",
            "summary_json",
            "zones.*.selected_pattern",
            True,
            _check_economy,
        ),
    ]
    for item in bindings:
        mapper.register(item)
    return mapper
