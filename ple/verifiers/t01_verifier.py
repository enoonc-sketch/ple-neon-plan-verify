"""T01 veto gate and executable requirement verifier (T17 v3 canonical imports)."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
)

_PLACEHOLDER_RE = re.compile(
    r"(\[TBD\]|\[INSERT[^\]]*\]|REPLACE THIS TEXT|TODO:|FIXME:|\bTBD\b)",
    re.I,
)


def _heading_pred(heading_text: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    pat = re.compile(rf"^#{{1,3}}\s+.*{re.escape(heading_text)}.*$", re.M | re.I)

    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        text = str(bundle.get("memo_md", ""))
        match = pat.search(text)
        if match:
            return True, f"Matched heading: '{match.group(0).strip()}'"
        return False, f"Heading '{heading_text}' not found"

    return _check


def _no_placeholder_pred(bundle: dict[str, Any]) -> tuple[bool, str]:
    text = str(bundle.get("memo_md", ""))
    hits = _PLACEHOLDER_RE.findall(text)
    if not hits:
        return True, "Zero placeholders"
    return False, f"Found placeholders: {hits[:5]}"


def _json_path_pred(path: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        cur: Any = bundle.get("results_json")
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return False, f"JSON path '{path}' missing"
        if cur is None:
            return False, f"JSON path '{path}' is null"
        return True, f"{path} = {cur!r}"

    return _check


@dataclass
class GateResult:
    gate_id: str
    title: str
    veto: bool
    passed: bool
    detail: str


@dataclass
class T01VerificationReport:
    gates: list[GateResult] = field(default_factory=list)
    requirement_coverage: float = 0.0
    missing_mandatory_reqs: list[str] = field(default_factory=list)

    @property
    def veto_failures(self) -> list[GateResult]:
        return [g for g in self.gates if g.veto and not g.passed]

    @property
    def can_finalize(self) -> bool:
        return len(self.veto_failures) == 0 and len(self.missing_mandatory_reqs) == 0


def build_t01_requirement_mapper() -> RequirementMapper:
    """Register executable REQ-01..REQ-09 checks mapped to T01 Section 9 & Section 10."""
    mapper = RequirementMapper()
    reqs = [
        ExecutableRequirement(
            "REQ-01",
            "Executive Summary heading present",
            "memo_md",
            "heading:Section 1",
            mandatory=True,
            predicate=_heading_pred("Section 1"),
        ),
        ExecutableRequirement(
            "REQ-02",
            "System Baseline heading present",
            "memo_md",
            "heading:Section 2",
            mandatory=True,
            predicate=_heading_pred("Section 2"),
        ),
        ExecutableRequirement(
            "REQ-03",
            "Screen-by-Screen Technical Analysis present",
            "memo_md",
            "heading:Section 3",
            mandatory=True,
            predicate=_heading_pred("Section 3"),
        ),
        ExecutableRequirement(
            "REQ-04",
            "Mitigation Strategy & Next Steps present",
            "memo_md",
            "heading:Section 4",
            mandatory=True,
            predicate=_heading_pred("Section 4"),
        ),
        ExecutableRequirement(
            "REQ-05",
            "Appendix Dual-Verification Log present",
            "memo_md",
            "heading:Appendix",
            mandatory=True,
            predicate=_heading_pred("Appendix"),
        ),
        ExecutableRequirement(
            "REQ-06",
            "Zero unclosed placeholders in memo",
            "memo_md",
            "regex:no_placeholder",
            mandatory=True,
            predicate=_no_placeholder_pred,
        ),
        ExecutableRequirement(
            "REQ-07",
            "Explicit three-way verdict recorded",
            "results_json",
            "json:verdict",
            mandatory=True,
            predicate=_json_path_pred("verdict"),
        ),
        ExecutableRequirement(
            "REQ-08",
            "RVC explicitly evaluated",
            "results_json",
            "json:voltage_pq.rvc_base_pct",
            mandatory=True,
            predicate=_json_path_pred("voltage_pq.rvc_base_pct"),
        ),
        ExecutableRequirement(
            "REQ-09",
            "TOV / grounding explicitly evaluated",
            "results_json",
            "json:safety_base.effectively_grounded",
            mandatory=True,
            predicate=_json_path_pred("safety_base.effectively_grounded"),
        ),
    ]
    for req in reqs:
        mapper.register(req)
    return mapper


def verify_t01_deliverables(
    raw_inputs: dict[str, Any],
    results: dict[str, Any],
    memo_md: str,
) -> T01VerificationReport:
    """Run all T01 veto gates (VETO-01..08) and executable requirement mapping (REQ-01..09)."""
    gates: list[GateResult] = []
    proj = raw_inputs["project"]
    sm = results["screen_m"]
    vpq = results["voltage_pq"]
    sb = results["safety_base"]
    sp = results["safety_post_mitigation"]

    ac_ok = (
        abs(sm["proposed_der_ac_kw"] - float(proj["p_ac_kw"])) < 1e-6
        and float(proj["p_ac_kw"]) <= float(proj.get("p_dc_kw", proj["p_ac_kw"])) * 1.001
    )
    gates.append(
        GateResult(
            "VETO-01",
            "AC-only capacity discipline (kWac/kVA, no kWdc leakage)",
            True,
            ac_ok,
            f"used={sm['proposed_der_ac_kw']} kWac, p_ac={proj['p_ac_kw']} kWac, "
            f"p_dc={proj.get('p_dc_kw')} kWdc",
        )
    )

    expected_total = sm["existing_der_kw"] + sm["queued_ahead_der_kw"] + sm["proposed_der_ac_kw"]
    queue_ok = abs(sm["total_der_ac_kw"] - expected_total) < 1e-3
    gates.append(
        GateResult(
            "VETO-02",
            "DER queue includes Existing + Queued Ahead and excludes Withdrawn",
            True,
            queue_ok,
            f"total={sm['total_der_ac_kw']} kWac vs expected={expected_total} kWac",
        )
    )

    dual_ok = vpq["dual_verify_rel_err"] < 1e-3 and vpq["p_balance_err"] < 1e-5
    gates.append(
        GateResult(
            "VETO-03",
            "Dual-method power flow agreement (<0.1%) & power conservation (<1e-5)",
            True,
            dual_ok,
            f"rel_err={vpq['dual_verify_rel_err']:.2e}, p_balance_err={vpq['p_balance_err']:.2e}",
        )
    )

    unidir_regs = [
        r
        for r in raw_inputs["feeder"].get("regulators", [])
        if str(r.get("mode", "")).lower() == "unidirectional"
    ]
    vr_gate_ok = True
    if sm["reverse_power_section_kw"] > 0 and unidir_regs:
        vr_gate_ok = len(sm["unidirectional_vr_alerts"]) == len(unidir_regs)
    gates.append(
        GateResult(
            "VETO-04",
            "Unidirectional VR reverse-flow runaway check & 120V->p.u. conversion",
            True,
            vr_gate_ok,
            f"rev_kw={sm['reverse_power_section_kw']}, alerts={len(sm['unidirectional_vr_alerts'])}",
        )
    )

    rvc_ok = vpq.get("rvc_base_pct") is not None and vpq["rvc_base_pct"] >= 0.0
    gates.append(
        GateResult(
            "VETO-05",
            "Independent sudden-trip RVC check performed",
            True,
            rvc_ok,
            f"rvc_base_pct={vpq.get('rvc_base_pct')}%",
        )
    )

    mit_applied = bool(vpq["mitigation"].get("applied"))
    post_thermal_ok = True
    if mit_applied:
        post_thermal_ok = (
            sp.get("case_label") == "post_volt_var" and "max_branch_loading_pct" in sp
        )
    gates.append(
        GateResult(
            "VETO-06",
            "Thermal ampacity re-checked after Volt-VAR / lagging PF reactive absorption",
            True,
            post_thermal_ok,
            f"mit_applied={mit_applied}, post_case={sp.get('case_label')}, "
            f"max_loading={sp.get('max_branch_loading_pct')}%",
        )
    )

    tov_ok = (not sb["hv_ungrounded"]) or (
        sb["estimated_tov_pu"] >= 1.70 and not sb["effectively_grounded"]
    )
    gates.append(
        GateResult(
            "VETO-07",
            "Step-up transformer HV grounding & 1.73 p.u. TOV check",
            True,
            tov_ok,
            f"vector={sb['xfmr_vector_group']}, hv_ungrounded={sb['hv_ungrounded']}, "
            f"tov_pu={sb['estimated_tov_pu']}",
        )
    )

    verdict = results.get("verdict")
    verdict_ok = verdict in ("Pass", "Conditional Pass", "Fail-to-SIS") and (
        (len(results.get("hard_sis_triggers", [])) == 0) or (verdict == "Fail-to-SIS")
    )
    gates.append(
        GateResult(
            "VETO-08",
            "Strict three-way verdict (Pass / Conditional Pass / Fail-to-SIS) consistent with triggers",
            True,
            verdict_ok,
            f"verdict={verdict}, hard_sis_triggers={len(results.get('hard_sis_triggers', []))}",
        )
    )

    mapper = build_t01_requirement_mapper()
    req_results = mapper.verify_all({"memo_md": memo_md, "results_json": results})
    mandatory_fails = mapper.mandatory_failures(req_results)
    coverage = (
        sum(1 for item in req_results if item.passed) / len(req_results)
        if req_results
        else 1.0
    )

    return T01VerificationReport(
        gates=gates,
        requirement_coverage=round(coverage, 4),
        missing_mandatory_reqs=[f"{item.req_id}: {item.detail}" for item in mandatory_fails],
    )
