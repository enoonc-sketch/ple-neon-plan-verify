"""ple/quality/t06_verifier.py

T06 independent verifier (Phase 3 Verify):
- Independent dual-recalculation of DER queue cleaning and Feeder/Bank totals (0.00 kW tolerance)
- Executable RequirementMapper binding for G1-G7 veto gates
- Uses canonical UnmappedMandatoryRequirementError and ple/ package imports
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)
from ple.solvers.t06_preapp_report_builder import (
    NOT_AVAILABLE,
    STATUS_DROPPED,
    STATUS_EXISTING,
    STATUS_QUEUED,
    STATUS_SUSPENDED,
)

_FORBIDDEN_APPROVAL_RE = (
    r"\b(?:approved\s+for\s+interconnection|guaranteed\s+interconnection|"
    r"capacity\s+is\s+reserved|establishes\s+a\s+queue\s+position)\b"
)

_FORBIDDEN_CEII_SETTINGS_RE = (
    r"\b(?:relay\s+pickup\s+setting|trip\s+curve\s+dial|"
    r"protection\s+zone\s+reach|breaker\s+failure\s+timer)\b"
)


_DUAL_UNIT_RE = r"kW\s*\([\d,\.\-]+\s*MW\).*km\s*\([\d,\.]+\s*mi\s*/\s*[\d,\.]+\s*ft\)"
_DUAL_HIERARCHY_RE = r"Feeder\s*\(.+?\).*Substation Bank\s*\(.+?\)"


@dataclass
class T06VerifyResult:
    passed: bool
    veto_codes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    verification_results: list[VerificationResult] = field(default_factory=list)
    recalc_deltas_kw: dict[str, float] = field(default_factory=dict)


def _independent_recalc(raw_input: dict[str, Any]) -> dict[str, float]:
    """Independent second-pass aggregation enforcing exact 0.00 kW delta."""
    seen: set[str] = set()
    f_id = raw_input["feeder"]["id"]
    b_id = raw_input["substation"]["bank_id"]
    proposed = float(raw_input["request"]["proposed_kw_ac"])

    f_exist = f_queue = b_exist = b_queue = 0.0
    other_in_rows = False

    for row in raw_input.get("der_queue", []):
        qid = str(row.get("queue_id", "")).strip()
        if qid in seen:
            continue
        seen.add(qid)
        st = str(row.get("status", "")).strip().lower()
        if st in STATUS_DROPPED:
            continue
        kw = (
            float(row["kw_ac"])
            if row.get("kw_ac") is not None
            else float(row.get("mw_ac", 0.0)) * 1000.0
        )
        if row.get("bank") == b_id and row.get("feeder") != f_id:
            other_in_rows = True
        if st in STATUS_EXISTING:
            if row.get("feeder") == f_id:
                f_exist += kw
            if row.get("bank") == b_id:
                b_exist += kw
        elif st in STATUS_QUEUED or st in STATUS_SUSPENDED:
            if row.get("feeder") == f_id:
                f_queue += kw
            if row.get("bank") == b_id:
                b_queue += kw

    if not other_in_rows:
        b_exist = f_exist + float(raw_input["substation"].get("other_feeders_der_existing_kw", 0.0))
        b_queue = f_queue + float(raw_input["substation"].get("other_feeders_der_queued_kw", 0.0))

    return {
        "feeder_total_with_proposed_kw": round(f_exist + f_queue + proposed, 6),
        "bank_total_with_proposed_kw": round(b_exist + b_queue + proposed, 6),
    }


def build_t06_requirement_mapper(raw_input: dict[str, Any]) -> RequirementMapper:
    """Build executable RequirementMapper matrix covering G1-G7 veto gates."""
    mapper = RequirementMapper()

    def _check_zero_delta(ctx: dict[str, Any]) -> tuple[bool, str]:
        recalc = _independent_recalc(raw_input)
        summary = ctx["summary"]
        df = abs(
            recalc["feeder_total_with_proposed_kw"]
            - float(summary["feeder_agg"]["total_with_proposed_kw"])
        )
        db = abs(
            recalc["bank_total_with_proposed_kw"]
            - float(summary["bank_agg"]["total_with_proposed_kw"])
        )
        ctx["recalc_deltas_kw"] = {"feeder_delta_kw": df, "bank_delta_kw": db}
        ok = (df == 0.0) and (db == 0.0)
        return ok, f"feeder_delta={df:.6f} kW, bank_delta={db:.6f} kW"

    def _check_ferc_13(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        missing = [
            str(i) for i in range(1, 14) if not re.search(rf"^\|\s*{i}\s*\|", text, flags=re.M)
        ]
        return (len(missing) == 0), (
            "All 13 FERC items present" if not missing else f"Missing FERC items: {missing}"
        )

    def _check_no_fabrication(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        fdr = raw_input["feeder"]
        sub = raw_input["substation"]
        missing_expected = (fdr.get("dml_mw") is None) or (sub.get("min_load_mw") is None)
        if missing_expected and NOT_AVAILABLE not in text:
            return (
                False,
                "Missing ledger field(s) present in input, "
                "but 'Not Readily Available' absent from report",
            )
        return True, "Missing fields honestly disclosed as Not Readily Available"

    def _check_ceii(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        leaked = [
            name
            for name in ctx["summary"].get("stripped_third_party_names", [])
            if name and re.search(re.escape(name), text, flags=re.I)
        ]
        if leaked:
            return False, f"CEII/Privacy violation — leaked third-party names: {leaked}"
        if re.search(_FORBIDDEN_CEII_SETTINGS_RE, text, flags=re.I):
            return False, "CEII violation — sensitive protection settings detected"
        return True, "Zero third-party names or sensitive protection settings leaked"

    def _check_disclaimer(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        has_no_queue = bool(re.search(r"No Queue Position", text, re.I))
        has_snapshot = bool(re.search(r"Static Snapshot", text, re.I))
        has_forbidden = bool(re.search(_FORBIDDEN_APPROVAL_RE, text, re.I))
        ok = has_no_queue and has_snapshot and (not has_forbidden)
        msg = (
            "Disclaimer verified and zero unauthorized approval phrasing"
            if ok
            else "Missing mandatory disclaimer or unauthorized approval phrasing detected"
        )
        return ok, msg

    def _check_dual_units(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        ok = bool(re.search(_DUAL_UNIT_RE, text, flags=re.S))
        return ok, "Dual SI & US Customary units present" if ok else "Dual unit pattern missing"

    def _check_dual_hierarchy(ctx: dict[str, Any]) -> tuple[bool, str]:
        text = str(ctx["report_text"])
        ok = bool(re.search(_DUAL_HIERARCHY_RE, text, flags=re.S))
        return ok, "Both Feeder & Substation Bank disclosed" if ok else "Missing dual hierarchy"

    mapper.register(
        ExecutableRequirement(
            req_id="G1_QUEUE_CLEAN_ZERO_DELTA",
            description="DER queue cleaning and dual-level aggregation 0.00 kW delta",
            target_artifact="t06_summary.json",
            locator="feeder_agg & bank_agg",
            mandatory=True,
            predicate=_check_zero_delta,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G2_DUAL_UNIT_CONSISTENCY",
            description="Report includes kW/MW and km/mi/ft dual units",
            target_artifact="pre_application_report.md",
            locator="Section 2 & 3",
            mandatory=True,
            predicate=_check_dual_units,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G3_FERC_13_ITEMS_COMPLETE",
            description="All 13 FERC Order 792 items covered",
            target_artifact="pre_application_report.md",
            locator="Section 2",
            mandatory=True,
            predicate=_check_ferc_13,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G4_MISSING_DATA_NO_FABRICATION",
            description="Missing ledger fields disclosed as Not Readily Available",
            target_artifact="pre_application_report.md",
            locator="Section 2",
            mandatory=True,
            predicate=_check_no_fabrication,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G5_DUAL_HIERARCHY_PRESENT",
            description="Both Feeder-level and Substation Bank-level aggregations disclosed",
            target_artifact="pre_application_report.md",
            locator="Section 3",
            mandatory=True,
            predicate=_check_dual_hierarchy,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G6_CEII_ZERO_NAME_LEAK",
            description="CEII redaction and zero third-party customer name leak",
            target_artifact="pre_application_report.md",
            locator="Full Report",
            mandatory=True,
            predicate=_check_ceii,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="G7_LEGAL_DISCLAIMER_AND_NO_APPROVAL",
            description="Non-queue-position/snapshot disclaimers present and no approval guarantee",
            target_artifact="pre_application_report.md",
            locator="Section 5",
            mandatory=True,
            predicate=_check_disclaimer,
        )
    )
    return mapper


def verify_t06_deliverables(
    raw_input: dict[str, Any],
    summary: dict[str, Any],
    report_text: str,
) -> T06VerifyResult:
    """Execute all T06 veto gates and return structured verification result."""
    mapper = build_t06_requirement_mapper(raw_input)
    ctx: dict[str, Any] = {"summary": summary, "report_text": report_text, "recalc_deltas_kw": {}}
    results = mapper.verify_all(ctx)
    failures = mapper.mandatory_failures(results)
    veto_codes = [r.req_id for r in failures]

    warnings: list[str] = []
    if summary.get("duplicate_ids"):
        warnings.append(f"Deduplicated queue IDs detected: {summary['duplicate_ids']}")

    return T06VerifyResult(
        passed=len(veto_codes) == 0,
        veto_codes=veto_codes,
        warnings=warnings,
        verification_results=results,
        recalc_deltas_kw=ctx["recalc_deltas_kw"],
    )
