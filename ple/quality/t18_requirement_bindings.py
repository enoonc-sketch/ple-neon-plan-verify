"""T18 Emergency Spillway executable requirement bindings on canonical RequirementMapper."""

from __future__ import annotations

import re
from typing import Any

from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


def _heading_predicate(expected_heading: str) -> Any:
    pattern = re.compile(rf"^#+\s*.*{re.escape(expected_heading)}", re.MULTILINE | re.IGNORECASE)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        text = str(bundle.get("spillway_review_report.md", ""))
        if pattern.search(text):
            return True, f"Heading '{expected_heading}' present"
        return False, f"Missing heading '{expected_heading}' in spillway_review_report.md"

    return _check


def _csv_columns_predicate(artifact_key: str, required_cols: list[str]) -> Any:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        raw = str(bundle.get(artifact_key, "")).strip()
        if not raw:
            return False, f"Missing or empty {artifact_key}"
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if len(lines) < 2:
            return False, f"{artifact_key} has no data rows"
        header = [c.strip() for c in lines[0].split(",")]
        missing = [c for c in required_cols if c not in header]
        if missing:
            return False, f"{artifact_key} missing columns: {missing}"
        return True, f"{artifact_key} has all {len(required_cols)} required columns ({len(lines) - 1} rows)"

    return _check


def _ledger_gate_predicate(gate_key: str) -> Any:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        ledger = bundle.get("spillway_verification_ledger.json", {})
        gates = ledger.get("gates", {}) if isinstance(ledger, dict) else {}
        val = gates.get(gate_key)
        if val is True:
            return True, f"gates.{gate_key} == True"
        return False, f"Expected gates.{gate_key} == True, got {val!r}"

    return _check


def build_t18_requirement_mapper() -> RequirementMapper:
    """Bind all 12 mandatory T18 requirements (MAP-01..MAP-12) to executable predicates."""
    mapper = RequirementMapper()
    specs: list[ExecutableRequirement] = [
        ExecutableRequirement(
            "MAP-01",
            "Section 1 Executive Findings",
            "spillway_review_report.md",
            "Section 1",
            True,
            _heading_predicate("Executive Findings"),
        ),
        ExecutableRequirement(
            "MAP-02",
            "Section 2 Review Comment Root-Cause Matrix",
            "spillway_review_report.md",
            "Section 2",
            True,
            _heading_predicate("Review Comment Root-Cause Matrix"),
        ),
        ExecutableRequirement(
            "MAP-03",
            "Section 3 Reconstructed Stage-Discharge Rating Curve",
            "spillway_review_report.md",
            "Section 3",
            True,
            _heading_predicate("Reconstructed Stage-Discharge Rating Curve"),
        ),
        ExecutableRequirement(
            "MAP-04",
            "Section 4 Reservoir Flood Routing & Freeboard Verification",
            "spillway_review_report.md",
            "Section 4",
            True,
            _heading_predicate("Reservoir Flood Routing & Freeboard Verification"),
        ),
        ExecutableRequirement(
            "MAP-05",
            "Section 5 Exit Channel Stability",
            "spillway_review_report.md",
            "Section 5",
            True,
            _heading_predicate("Exit Channel Stability"),
        ),
        ExecutableRequirement(
            "MAP-06",
            "Reconstructed rating curve CSV columns",
            "reconstructed_rating_curve.csv",
            "header",
            True,
            _csv_columns_predicate(
                "reconstructed_rating_curve.csv",
                [
                    "wse_m",
                    "h_res_m",
                    "q_energy_n_high_m3s",
                    "q_energy_n_low_m3s",
                    "q_naive_weir_m3s",
                    "overest_pct",
                ],
            ),
        ),
        ExecutableRequirement(
            "MAP-07",
            "Flood routing summary CSV columns",
            "flood_routing_summary.csv",
            "header",
            True,
            _csv_columns_predicate(
                "flood_routing_summary.csv",
                [
                    "case_id",
                    "clogging_frac",
                    "manning_n",
                    "z_peak_mp_m",
                    "z_peak_rk4_m",
                    "freeboard_m",
                    "v_max_m_s",
                    "tau0_pa",
                    "overall_pass",
                ],
            ),
        ),
        ExecutableRequirement(
            "MAP-08",
            "Dual solver convergence gate",
            "spillway_verification_ledger.json",
            "gates.dual_solver_pass",
            True,
            _ledger_gate_predicate("dual_solver_pass"),
        ),
        ExecutableRequirement(
            "MAP-09",
            "Dual roughness envelope gate",
            "spillway_verification_ledger.json",
            "gates.dual_roughness_pass",
            True,
            _ledger_gate_predicate("dual_roughness_pass"),
        ),
        ExecutableRequirement(
            "MAP-10",
            "Clogging matrix gate",
            "spillway_verification_ledger.json",
            "gates.clogging_matrix_pass",
            True,
            _ledger_gate_predicate("clogging_matrix_pass"),
        ),
        ExecutableRequirement(
            "MAP-11",
            "Headcut erosion check gate",
            "spillway_verification_ledger.json",
            "gates.erosion_checked",
            True,
            _ledger_gate_predicate("erosion_checked"),
        ),
        ExecutableRequirement(
            "MAP-12",
            "Retrofit secondary re-routing gate",
            "spillway_verification_ledger.json",
            "gates.retrofit_verified_pass",
            True,
            _ledger_gate_predicate("retrofit_verified_pass"),
        ),
    ]
    for item in specs:
        mapper.register(item)
    return mapper
