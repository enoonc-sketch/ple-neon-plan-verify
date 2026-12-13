from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ple.engineering.t15_construction_loads_checker import (
    check_crash_deck_impact,
    check_critical_lift,
    check_existing_roof_capacity,
    design_spreader_beam,
    verify_schedule_windows,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

Predicate = Callable[[dict[str, Any]], tuple[bool, str]]


def _make_section_regex_predicate(artifact_key: str, pattern: str, min_matches: int = 1) -> Predicate:
    compiled = re.compile(pattern, re.IGNORECASE | re.MULTILINE)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        content = str(bundle.get(artifact_key, ""))
        matches = compiled.findall(content)
        if len(matches) >= min_matches:
            return True, f"Matched {len(matches)} occurrence(s) of /{pattern}/ in {artifact_key}"
        return False, f"Missing required pattern /{pattern}/ in {artifact_key} (found {len(matches)} < {min_matches})"

    return _check


def _make_json_path_predicate(
    artifact_key: str,
    dotted_path: str,
    check_fn: Callable[[Any], bool],
    fail_msg: str,
) -> Predicate:
    parts = dotted_path.split(".")

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        cur: Any = bundle.get(artifact_key)
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return False, f"Missing path '{dotted_path}' in {artifact_key}"
        if check_fn(cur):
            return True, f"{artifact_key}.{dotted_path} = {cur!r} PASSED"
        return False, f"{artifact_key}.{dotted_path} = {cur!r} FAILED: {fail_msg}"

    return _check


@dataclass(frozen=True)
class GateOutcome:
    gate_id: str
    name: str
    passed: bool
    veto: bool
    findings: tuple[str, ...] = ()


@dataclass(frozen=True)
class VerificationReport:
    overall_passed: bool
    veto_triggered: bool
    gates: tuple[GateOutcome, ...]
    requirement_results: tuple[VerificationResult, ...]
    mandatory_total: int
    mandatory_passed: int
    repair_hints: tuple[str, ...] = field(default_factory=tuple)


def build_t15_requirement_mapper() -> RequirementMapper:
    """构造 T15 交付物 6 大核心章节与强制技术条款的可执行映射器（接入 T17 v3 Canonical 接口）。"""
    mapper = RequirementMapper()
    requirements = [
        ExecutableRequirement(
            req_id="T15-REQ-S1",
            description="Section 1: Executive Summary, Scope & Operational Constraints",
            target_artifact="method_package_md",
            locator="Section 1",
            mandatory=True,
            predicate=_make_section_regex_predicate("method_package_md", r"Section\s+1\b"),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-S2",
            description=(
                "Section 2: Structural Safety, Construction Loads & Temporary Works "
                "(ASCE 37 + Crash Deck + Dunnage)"
            ),
            target_artifact="method_package_md",
            locator="Section 2",
            mandatory=True,
            predicate=_make_section_regex_predicate(
                "method_package_md", r"Section\s+2\b.*ASCE(?:/SEI)?\s*37", min_matches=1
            ),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-S3",
            description="Section 3: Critical Lift Plan & Overhead Protection (OSHA 1926.753)",
            target_artifact="method_package_md",
            locator="Section 3",
            mandatory=True,
            predicate=_make_section_regex_predicate("method_package_md", r"1926\.753"),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-S4",
            description="Section 4: 8-Stage Phased Construction Sequence & Hold Points",
            target_artifact="method_package_md",
            locator="Section 4",
            mandatory=True,
            predicate=_make_section_regex_predicate("method_package_md", r"Hold\s*Point\s*[1-5]", min_matches=5),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-S5",
            description="Section 5: Five-Protection Plans (Zero-Leak, NFPA 241, Vibration/Noise, Egress/MEP, GPR)",
            target_artifact="method_package_md",
            locator="Section 5",
            mandatory=True,
            predicate=_make_section_regex_predicate("method_package_md", r"NFPA\s*241"),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-S6",
            description="Section 6: Real-Time SHM Green/Yellow/Red Thresholds & 5-Min Emergency Card",
            target_artifact="method_package_md",
            locator="Section 6",
            mandatory=True,
            predicate=_make_section_regex_predicate("method_package_md", r"(?:PPV|预警|停工|Red)"),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-GPR",
            description="GPR non-destructive scan enforced as Stage 0 Hold Point 1",
            target_artifact="controls_json",
            locator="stage0_gpr_hold_point",
            mandatory=True,
            predicate=_make_json_path_predicate(
                "controls_json",
                "stage0_gpr_hold_point",
                lambda v: v is True,
                "GPR scan must be a mandatory Stage 0 Hold Point before any drilling/anchoring.",
            ),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-AHU",
            description="AHU fresh-air intake sealing/filtration & NFPA 241 fire watch >= 30 min",
            target_artifact="controls_json",
            locator="hot_work.ahu_intake_sealed",
            mandatory=True,
            predicate=_make_json_path_predicate(
                "controls_json",
                "hot_work.ahu_intake_sealed",
                lambda v: v is True,
                "AHU fresh-air intakes must be sealed/filtered prior to hot work.",
            ),
        ),
        ExecutableRequirement(
            req_id="T15-REQ-BRACING",
            description="Temporary lateral bracing / guy wires installed concurrently per erected bay",
            target_artifact="controls_json",
            locator="erection.temp_bracing_every_bay",
            mandatory=True,
            predicate=_make_json_path_predicate(
                "controls_json",
                "erection.temp_bracing_every_bay",
                lambda v: v is True,
                "Each erected bay must have immediate temporary bracing/guy wires.",
            ),
        ),
    ]
    for req in requirements:
        mapper.register(req)
    return mapper


def run_t15_verification(
    pkg_input: dict[str, Any],
    calc_inputs: dict[str, Any],
    deliverable_bundle: dict[str, Any],
) -> VerificationReport:
    """执行 T15 五道验收门禁（G0 Schema -> G1 双算复核 -> G2 一票否决红线 -> G3 需求映射 -> G4 对抗审图）。"""
    gates: list[GateOutcome] = []
    repair_hints: list[str] = []

    # --- G0: Schema 完整性 ---
    required_sections = ("existing_structure", "new_frame", "crane_plan", "occupancy", "phasing")
    missing_keys = [k for k in required_sections if k not in pkg_input]
    g0_ok = len(missing_keys) == 0
    gates.append(
        GateOutcome(
            gate_id="G0",
            name="Schema & Input Completeness",
            passed=g0_ok,
            veto=True,
            findings=tuple(f"Missing top-level schema key: {k}" for k in missing_keys),
        )
    )
    if not g0_ok:
        repair_hints.append(f"补齐 method_pkg_t15.json 缺失键: {missing_keys}")

    # --- G1: 独立双算复核 ---
    roof_res = check_existing_roof_capacity(**calc_inputs["roof"])
    dunnage_res = design_spreader_beam(**calc_inputs["spreader"])
    impact_res = check_crash_deck_impact(**calc_inputs["crash_deck_impact"])
    lift_res = check_critical_lift(**calc_inputs["critical_lift"])

    g1_findings: list[str] = []
    for label, res in (
        ("Roof ASCE 37", roof_res),
        ("Spreader Beam", dunnage_res),
        ("Crash Deck Impact", impact_res),
        ("Critical Lift", lift_res),
    ):
        if not res.passed:
            g1_findings.append(f"{label} FAILED: {res.notes}")
            repair_hints.append(f"修正 {label} 设计参数或荷载路径: {res.notes}")

    gates.append(
        GateOutcome(
            gate_id="G1",
            name="Independent Engineering Dual-Calculation",
            passed=len(g1_findings) == 0,
            veto=True,
            findings=tuple(g1_findings),
        )
    )

    # --- G2: 一票否决安全红线 ---
    controls = deliverable_bundle.get("controls_json", {})
    sched_res = verify_schedule_windows(deliverable_bundle.get("schedule_tasks", []))
    g2_findings: list[str] = []

    if not roof_res.crash_deck_included:
        g2_findings.append("VETO-1: Crash Deck self-weight missing from ASCE 37 load combination.")
    if not lift_res.overhead_protection_compliant:
        g2_findings.append(
            "VETO-2: Overhead lift over occupied zone lacks exclusion zone or rated crash deck (OSHA 1926.753)."
        )
    if not lift_res.wind_cutoff_compliant:
        g2_findings.append("VETO-3: Crane wind cutoff exceeds 20-25 mph redline.")
    if not controls.get("stage0_gpr_hold_point", False):
        g2_findings.append("VETO-4: GPR non-destructive scan missing as Stage 0 Hold Point 1.")
    if not controls.get("dunnage_over_primary_columns_only", False):
        g2_findings.append("VETO-5: Laydown not restricted to primary columns/girders via spreader beams.")
    hot_work = controls.get("hot_work", {})
    if not hot_work.get("ahu_intake_sealed", False) or int(hot_work.get("fire_watch_minutes", 0)) < 30:
        g2_findings.append("VETO-6: NFPA 241 violation — AHU intake not sealed or fire watch < 30 min.")
    if not controls.get("erection", {}).get("temp_bracing_every_bay", False):
        g2_findings.append("VETO-7: Unfinished frame lacks concurrent temporary bracing/guy wires per bay.")
    if not sched_res.passed:
        g2_findings.extend(f"VETO-8 (Schedule Window): {v}" for v in sched_res.violations)

    for f in g2_findings:
        repair_hints.append(f"立即修复一票否决项 -> {f}")

    gates.append(
        GateOutcome(
            gate_id="G2",
            name="Red-Line Safety Veto Gates",
            passed=len(g2_findings) == 0,
            veto=True,
            findings=tuple(g2_findings),
        )
    )

    # --- G3: 需求到交付物可执行映射 ---
    mapper = build_t15_requirement_mapper()
    req_results = mapper.verify_all(deliverable_bundle)
    failed_mandatory = mapper.mandatory_failures(req_results)
    mandatory_total = sum(1 for r in req_results if r.mandatory)
    mandatory_passed = mandatory_total - len(failed_mandatory)
    g3_findings = tuple(f"{r.req_id} ({r.locator}): {r.detail}" for r in failed_mandatory)
    for f in g3_findings:
        repair_hints.append(f"补齐交付物映射缺口 -> {f}")
    gates.append(
        GateOutcome(
            gate_id="G3",
            name="Executable Requirement-to-Deliverable Coverage",
            passed=len(failed_mandatory) == 0,
            veto=False,
            findings=g3_findings,
        )
    )

    # --- G4: 零渗漏与监测阈值对抗审图 ---
    g4_findings: list[str] = []
    water = controls.get("waterproofing", {})
    max_open = int(pkg_input.get("phasing", {}).get("max_open_penetrations_per_day", 2))
    if not water.get("rigid_waterproof_caps", False) or int(water.get("planned_open_penetrations", 99)) > max_open:
        g4_findings.append(
            f"ADVERSARIAL-LEAK: Must use rigid removable waterproof caps and keep open penetrations <= {max_open}/day."
        )
    shm = controls.get("shm_thresholds", {})
    max_ppv = float(pkg_input.get("occupancy", {}).get("max_ppv_mm_s", 5.0))
    if float(shm.get("red_ppv_mm_s", 999.0)) > max_ppv or not shm.get("has_three_tier_levels", False):
        g4_findings.append(
            f"ADVERSARIAL-SHM: Red-tier PPV stop threshold must be <= {max_ppv} mm/s with Green/Yellow/Red tiers."
        )
    for f in g4_findings:
        repair_hints.append(f"对抗审图整改 -> {f}")

    gates.append(
        GateOutcome(
            gate_id="G4",
            name="Adversarial Waterproofing & SHM Audit",
            passed=len(g4_findings) == 0,
            veto=True,
            findings=tuple(g4_findings),
        )
    )

    veto_triggered = any((not g.passed) and g.veto for g in gates)
    overall_passed = all(g.passed for g in gates)
    return VerificationReport(
        overall_passed=overall_passed,
        veto_triggered=veto_triggered,
        gates=tuple(gates),
        requirement_results=tuple(req_results),
        mandatory_total=mandatory_total,
        mandatory_passed=mandatory_passed,
        repair_hints=tuple(repair_hints),
    )
