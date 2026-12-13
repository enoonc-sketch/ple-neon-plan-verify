# ple/quality/t17_verifier.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper, VerificationResult

REQUIRED_REPORT_SECTIONS = (
    "Section 1 — Executive Pre-Excavation Determination",
    "Section 2 — Summary of Design Revisions & Discrepancies",
    "Section 3 — Six-Line Stability & Structural Verification Matrix",
    "Section 4 — Detailed Engineering Audit & Root-Cause Findings",
    "Section 5 — Mandatory Corrective Actions & Instrumentation Plan",
)


@dataclass(frozen=True)
class CriticDefect:
    code: str
    severity: str  # FATAL | WARN
    message: str


def build_t17_requirement_mapper() -> RequirementMapper:
    """Bind T17 §9–§10 requirements to executable predicates (WP-04)."""
    mapper = RequirementMapper()

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-01",
        description="All 5 mandatory report sections present",
        target_artifact="report.md",
        locator="Section 1..5 headings",
        mandatory=True,
        predicate=lambda b: (
            all(sec in b.get("report_text", "") for sec in REQUIRED_REPORT_SECTIONS),
            "Missing sections: "
            + ", ".join(s for s in REQUIRED_REPORT_SECTIONS if s not in b.get("report_text", "")),
        ),
    ))

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-02",
        description="All excavation stages traversed (no intermediate cantilever skip)",
        target_artifact="results.json",
        locator="stage_results",
        mandatory=True,
        predicate=lambda b: (
            len({r["stage"] for r in b.get("stage_results", [])}) >= b.get("expected_stage_count", 1),
            f"Covered {len({r['stage'] for r in b.get('stage_results', [])})}"
            f" / {b.get('expected_stage_count', 1)} stages",
        ),
    ))

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-03",
        description="Clay layers checked under both short_term and long_term modes",
        target_artifact="results.json",
        locator="stage_results[*].mode",
        mandatory=True,
        predicate=lambda b: (
            (not b.get("has_clay", False))
            or {"short_term", "long_term"}.issubset({r["mode"] for r in b.get("stage_results", [])}),
            "Clay dual-mode envelope check",
        ),
    ))

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-04",
        description="Release decision strictly consistent with six-line results",
        target_artifact="results.json",
        locator="release_decision",
        mandatory=True,
        predicate=lambda b: _check_decision_consistency(b),
    ))

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-05",
        description="Monitoring plan specifies yellow and red alarm thresholds",
        target_artifact="report.md",
        locator="Section 5",
        mandatory=True,
        predicate=lambda b: (
            ("黄" in b.get("report_text", "") or "Yellow" in b.get("report_text", ""))
            and ("红" in b.get("report_text", "") or "Red" in b.get("report_text", "")),
            "Yellow/Red monitoring stop-work thresholds check",
        ),
    ))

    mapper.register(ExecutableRequirement(
        req_id="T17-REQ-06",
        description="Every fatal flaw paired with quantified corrective target",
        target_artifact="report.md",
        locator="Section 5",
        mandatory=True,
        predicate=lambda b: (
            (b.get("release_decision") != "HOLD") or bool(b.get("quantified_remediations")),
            f"Quantified remediations count={len(b.get('quantified_remediations', []))}",
        ),
    ))

    return mapper


def _check_decision_consistency(bundle: dict[str, Any]) -> tuple[bool, str]:
    decision = bundle.get("release_decision")
    any_fail = any(r.get("status") == "FAIL" for r in bundle.get("stage_results", []))
    if any_fail and decision != "HOLD":
        return False, f"Veto breach: stage FAIL exists but decision={decision!r}"
    if (not any_fail) and decision == "HOLD":
        return False, "Decision=HOLD with zero failing stages"
    return True, f"Consistent decision={decision}"


def run_t17_critic(bundle: dict[str, Any]) -> list[CriticDefect]:
    """Offline deterministic Critic defect detector (contributes to P1 >=40 defect corpus)."""
    defects: list[CriticDefect] = []
    rows = bundle.get("stage_results", [])

    if len(rows) >= 2:
        m_vals = {r["m_max_a"] for r in rows}
        if len(m_vals) == 1:
            defects.append(CriticDefect("D_SCENARIO_CONSTANT", "FATAL", "Identical M_max copied across all stages"))

    for r in rows:
        if r.get("eq_res_a", 0.0) > 1e-5:
            defects.append(
                CriticDefect(
                    "D_EQUILIBRIUM_RESIDUAL",
                    "FATAL",
                    f"Stage {r['stage']} Method A residual={r['eq_res_a']:.2e}",
                )
            )

    if not bundle.get("overexcav_margin_checked", False):
        defects.append(
            CriticDefect(
                "D_OVEREXCAV_OMITTED",
                "FATAL",
                "Missing +0.5 m over-excavation margin before strut install",
            )
        )

    if bundle.get("submitted_claims") and not bundle.get("forensic_diffs"):
        defects.append(
            CriticDefect(
                "D_FORENSIC_DIFF_MISSING",
                "FATAL",
                "No quantitative diff against submitted calculation",
            )
        )

    return defects


def verify_t17_deliverable(bundle: dict[str, Any]) -> tuple[bool, list[VerificationResult], list[CriticDefect]]:
    mapper = build_t17_requirement_mapper()
    req_results = mapper.verify_all(bundle)
    defects = run_t17_critic(bundle)
    passed = (
        len(RequirementMapper.mandatory_failures(req_results)) == 0
        and not any(d.severity == "FATAL" for d in defects)
    )
    return passed, req_results, defects
