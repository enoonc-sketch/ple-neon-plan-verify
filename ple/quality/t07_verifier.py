from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ple.engineering.t07_pto_audit_engine import (
    GateItem,
    ModuleSpec,
    Panel120Spec,
    PunchItem,
    RapidShutdownTest,
    ReleaseDecision,
    StringTestRecord,
    audit_strings,
    check_nec_690_7_max_voltage,
    check_nec_690_12_rapid_shutdown,
    check_nec_705_12_120_rule,
    consistency_assertion,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
)


@dataclass(frozen=True)
class VerificationGateResult:
    gate_code: str
    passed: bool
    severity: str  # "VETO" | "MAJOR" | "MINOR"
    message: str


def _heading_predicate(artifact: str, heading: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    pat = re.compile(rf"^#{{1,4}}\s+.*{re.escape(heading)}", re.MULTILINE | re.IGNORECASE)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        if artifact not in bundle:
            return False, f"Artifact '{artifact}' not produced"
        ok = bool(pat.search(str(bundle[artifact])))
        return ok, "Heading found" if ok else f"Missing heading '{heading}'"

    return _check


def _regex_predicate(artifact: str, pattern: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    pat = re.compile(pattern, re.IGNORECASE | re.MULTILINE | re.DOTALL)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        if artifact not in bundle:
            return False, f"Artifact '{artifact}' not produced"
        ok = bool(pat.search(str(bundle[artifact])))
        return ok, "Pattern matched" if ok else f"Pattern not matched: {pattern}"

    return _check


def _table_columns_predicate(
    artifact: str,
    columns: Sequence[str],
) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    cols = tuple(columns)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        if artifact not in bundle:
            return False, f"Artifact '{artifact}' not produced"
        text = str(bundle[artifact])
        missing = [c for c in cols if c not in text]
        ok = len(missing) == 0
        return ok, "All table columns present" if ok else f"Missing columns: {missing}"

    return _check


def _json_path_predicate(artifact: str, dotted_path: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    parts = dotted_path.split(".")

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        if artifact not in bundle:
            return False, f"Artifact '{artifact}' not produced"
        curr: Any = bundle[artifact]
        for part in parts:
            if isinstance(curr, dict) and part in curr:
                curr = curr[part]
            else:
                return False, f"Missing JSON path '{dotted_path}'"
        ok = curr is not None and curr != "" and curr != []
        return ok, f"Path '{dotted_path}' populated" if ok else f"Empty JSON path '{dotted_path}'"

    return _check


def build_t07_requirement_mapper() -> RequirementMapper:
    """将 T07 第九节与第十节全部强制要求绑定为 canonical RequirementMapper 可执行检查。"""
    mapper = RequirementMapper()
    requirements = [
        ExecutableRequirement(
            req_id="T07-R01",
            description="Formal Memo Header 完整字段",
            target_artifact="pto_memo.md",
            locator="Header",
            mandatory=True,
            predicate=_regex_predicate(
                "pto_memo.md",
                r"TO:.*FROM:.*DATE:.*SUBJECT:.*RELEASE\s+DETERMINATION:",
            ),
        ),
        ExecutableRequirement(
            req_id="T07-R02",
            description="Section 1 Executive Release Decision & Hold-Point Summary",
            target_artifact="pto_memo.md",
            locator="Section 1",
            mandatory=True,
            predicate=_heading_predicate("pto_memo.md", "Executive Release Decision"),
        ),
        ExecutableRequirement(
            req_id="T07-R03",
            description="Section 2 Commissioning Evidence Chain Audit Matrix 必需列",
            target_artifact="pto_memo.md",
            locator="Section 2",
            mandatory=True,
            predicate=_table_columns_predicate("pto_memo.md", ["Gate ID", "门禁等级", "状态"]),
        ),
        ExecutableRequirement(
            req_id="T07-R04",
            description="Section 3 Quantitative Electrical Verification",
            target_artifact="pto_memo.md",
            locator="Section 3",
            mandatory=True,
            predicate=_heading_predicate("pto_memo.md", "Quantitative Electrical Verification"),
        ),
        ExecutableRequirement(
            req_id="T07-R05",
            description="Section 4 Categorized Punch List & Corrective Action Plan",
            target_artifact="pto_memo.md",
            locator="Section 4",
            mandatory=True,
            predicate=_heading_predicate("pto_memo.md", "Categorized Punch List"),
        ),
        ExecutableRequirement(
            req_id="T07-R06",
            description="Section 5 Energization Sequence & Facility Emergency Protocol",
            target_artifact="pto_memo.md",
            locator="Section 5",
            mandatory=True,
            predicate=_heading_predicate("pto_memo.md", "Energization Sequence"),
        ),
        ExecutableRequirement(
            req_id="T07-R07",
            description="audit_t07.json 包含全部标准 Schema 字段",
            target_artifact="audit_t07.json",
            locator="json:panel_120_rule.opposite_end_installed",
            mandatory=True,
            predicate=_json_path_predicate("audit_t07.json", "panel_120_rule.opposite_end_installed"),
        ),
    ]
    for req in requirements:
        mapper.register(req)
    return mapper


def verify_t07_package(
    memo_text: str,
    memo_declared_decision: ReleaseDecision,
    gates: Sequence[GateItem],
    punch_list: Sequence[PunchItem],
    module_spec: ModuleSpec,
    strings: Sequence[StringTestRecord],
    panel_spec: Panel120Spec,
    rsd_test: RapidShutdownTest,
    source_doc_registry: dict[str, str],  # doc_ref -> canonical_date
    audit_json: dict[str, Any],
) -> list[VerificationGateResult]:
    """T07 Phase 3 独立复核器：5 道验证门（含 3 道一票否决 VETO 门）。"""
    results: list[VerificationGateResult] = []

    str_results = audit_strings(strings, module_spec)
    failed_ids = [s.string_id for s in str_results if not s.overall_ok]
    missing_in_memo = [sid for sid in failed_ids if sid not in memo_text]
    results.append(
        VerificationGateResult(
            gate_code="G-V1_STRING_AUDIT",
            passed=len(strings) > 0 and len(missing_in_memo) == 0,
            severity="VETO",
            message=(
                f"Audited {len(strings)} strings; failed={failed_ids}; "
                f"unreported_in_memo={missing_in_memo}"
            ),
        )
    )

    vmax_ok, vmax_v, _vmax_msg = check_nec_690_7_max_voltage(module_spec)
    panel_res = check_nec_705_12_120_rule(panel_spec)
    rsd_ok, _rsd_findings = check_nec_690_12_rapid_shutdown(rsd_test)
    contradictions: list[str] = []
    if not panel_res.overall_ok and re.search(r"120%\s*规则.*(?:全部合格|完全合规|PASS)", memo_text):
        contradictions.append("Memo falsely claims 120% rule PASS despite violation")
    if not rsd_ok and re.search(r"快速关断.*(?:实测合格|PASS)", memo_text):
        contradictions.append("Memo falsely claims Rapid Shutdown PASS despite failure/missing test")
    results.append(
        VerificationGateResult(
            gate_code="G-V2_CODE_RECALC",
            passed=len(contradictions) == 0,
            severity="VETO",
            message=(
                f"NEC690.7={vmax_ok}({vmax_v}V), NEC705.12={panel_res.overall_ok}, "
                f"NEC690.12={rsd_ok}; contradictions={contradictions}"
            ),
        )
    )

    try:
        consistency_assertion(memo_declared_decision, gates, punch_list, str_results)
        header_match = memo_declared_decision.value in memo_text
        v3_ok = header_match
        v3_msg = (
            "Decision 100% consistent with Hard Gates & Punch List"
            if header_match
            else f"Memo text missing declared decision string '{memo_declared_decision.value}'"
        )
    except AssertionError as exc:
        v3_ok = False
        v3_msg = str(exc)
    results.append(
        VerificationGateResult(
            gate_code="G-V3_CONSISTENCY",
            passed=v3_ok,
            severity="VETO",
            message=v3_msg,
        )
    )

    bad_refs: list[str] = []
    for g in gates:
        if g.doc_ref and g.doc_ref != "MISSING":
            if g.doc_ref not in source_doc_registry:
                bad_refs.append(f"Unknown doc_ref '{g.doc_ref}' in {g.gate_id}")
            elif g.doc_date and source_doc_registry[g.doc_ref] != g.doc_date:
                bad_refs.append(
                    f"Date mismatch for {g.doc_ref}: gate has '{g.doc_date}', "
                    f"source has '{source_doc_registry[g.doc_ref]}'"
                )
    results.append(
        VerificationGateResult(
            gate_code="G-V4_EVIDENCE_TRACEABILITY",
            passed=len(bad_refs) == 0,
            severity="MAJOR",
            message=(
                "All document refs and dates match source registry"
                if not bad_refs
                else "; ".join(bad_refs)
            ),
        )
    )

    mapper = build_t07_requirement_mapper()
    cov_results = mapper.verify_all({"pto_memo.md": memo_text, "audit_t07.json": audit_json})
    failures = RequirementMapper.mandatory_failures(cov_results)
    mandatory_total = sum(1 for r in cov_results if r.mandatory)
    mandatory_passed = mandatory_total - len(failures)
    results.append(
        VerificationGateResult(
            gate_code="G-V5_REQUIREMENT_MAP",
            passed=len(failures) == 0,
            severity="MAJOR",
            message=(
                f"Mandatory requirements {mandatory_passed}/{mandatory_total}; "
                f"missing={[f.req_id for f in failures]}"
            ),
        )
    )
    return results
