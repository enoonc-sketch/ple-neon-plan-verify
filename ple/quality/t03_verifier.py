"""WP-04 T03 Verifier: six hard engineering gates & veto checks for mv-conveyance-study."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ple.engineering.t03_power_delivery_study import (
    PowerFlowResult,
    ShortCircuitBusResult,
    solve_zbus_gauss_crosscheck,
)
from ple.planner.dag import WorkDAG, WorkNode
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


@dataclass
class GateResult:
    gate_id: str
    name: str
    veto: bool
    passed: bool
    metrics: dict[str, Any] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)


@dataclass
class VerificationSummary:
    gates: list[GateResult] = field(default_factory=list)

    @property
    def overall_pass(self) -> bool:
        return all(g.passed for g in self.gates if g.veto)

    @property
    def veto_failures(self) -> list[GateResult]:
        return [g for g in self.gates if g.veto and not g.passed]


def build_t03_default_dag() -> WorkDAG:
    """Standard staged DAG for T03 mv-conveyance-study using canonical WorkDAG."""
    return WorkDAG(
        [
            WorkNode("W1_DISCOVER", "Inspect workspace & parse inputs_t03.json", "PLAN", []),
            WorkNode("W2_PLAN", "Build case matrix, limits & requirement map", "PLAN", ["W1_DISCOVER"]),
            WorkNode("W3_BASE_PF_SC", "Run Case 0/1/2(N-1)/3 power flow & C37.010 short-circuit", "WORK", ["W2_PLAN"]),
            WorkNode(
                "W4_MITIGATE",
                "Optimize Level 1/2/3 mitigations & re-run Case 4 full matrix",
                "WORK",
                ["W3_BASE_PF_SC"],
            ),
            WorkNode(
                "W5_DUAL_VERIFY",
                "Run independent Solver B cross-check & 6-gate verifier",
                "VERIFY",
                ["W4_MITIGATE"],
            ),
            WorkNode(
                "W6_REPORT",
                "Generate engineering report, tables & script package",
                "FINALIZE",
                ["W5_DUAL_VERIFY"],
            ),
        ]
    )


def _resolve_dotted_key(data: Any, dotted: str) -> tuple[bool, Any]:
    cur = data
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _section_predicate(relpath: str, pattern: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        root = Path(bundle["workspace_root"])
        target = root / relpath
        if not target.is_file():
            return False, f"report_missing: {relpath}"
        text = target.read_text(encoding="utf-8", errors="ignore")
        ok = re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None
        return ok, (f"matched '{pattern}'" if ok else f"section_missing: '{pattern}'")

    return _check


def _json_key_predicate(relpath: str, dotted_key: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        root = Path(bundle["workspace_root"])
        target = root / relpath
        if not target.is_file():
            return False, f"json_missing: {relpath}"
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return False, f"invalid_json: {exc}"
        found, val = _resolve_dotted_key(payload, dotted_key)
        ok = found and val not in (None, "", [], {})
        return ok, (f"key '{dotted_key}' present" if ok else f"key_missing_or_empty: '{dotted_key}'")

    return _check


def _file_exists_predicate(relpath: str) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        root = Path(bundle["workspace_root"])
        target = root / relpath
        ok = target.is_file() and target.stat().st_size > 0
        return ok, (f"size={target.stat().st_size}B" if ok else f"missing_or_empty: {relpath}")

    return _check


def build_t03_requirement_mapper(
    report_relpath: str = "report/mv_conveyance_report.md",
    results_relpath: str = "output/t03_results.json",
    script_relpath: str = "output/t03_power_delivery_study.py",
) -> RequirementMapper:
    """Build 13 mandatory executable requirement bindings on canonical RequirementMapper."""
    mapper = RequirementMapper()
    sections = [
        ("REQ-SEC-1", "Section 1 Executive Summary & Key Findings", r"Section\s*1|Executive\s+Summary"),
        ("REQ-SEC-2", "Section 2 System Modeling & Input Assumptions", r"Section\s*2|System\s+Modeling"),
        ("REQ-SEC-3", "Section 3 Baseline (N-0) & Contingency (N-1) Power Flow", r"Section\s*3|Power\s+Flow\s+Results"),
        ("REQ-SEC-4", "Section 4 Short-Circuit & Equipment Duty", r"Section\s*4|Short-Circuit"),
        (
            "REQ-SEC-5",
            "Section 5 Bottleneck Mitigation Analysis & Verification",
            r"Section\s*5|Bottleneck\s+Mitigation",
        ),
        ("REQ-SEC-6", "Appendix Dual-Verification Log & Convergence Diagnostics", r"Appendix|Dual-Verification"),
    ]
    for req_id, desc, regex in sections:
        mapper.register(
            ExecutableRequirement(
                req_id=req_id,
                description=desc,
                target_artifact=report_relpath,
                locator=f"regex:{regex}",
                mandatory=True,
                predicate=_section_predicate(report_relpath, regex),
            )
        )

    json_keys = [
        ("REQ-DATA-C0", "Case 0 Baseline Existing results", "cases.Case_0_Existing"),
        ("REQ-DATA-C1", "Case 1 Future N-0 results", "cases.Case_1_Future_N0"),
        ("REQ-DATA-C3", "Case 3 Min-Load / Light-Load results", "cases.Case_3_LightLoad"),
        ("REQ-DATA-SC", "Short-circuit Zbus & IEEE C37.010 X/R", "short_circuit"),
        ("REQ-DATA-MIT", "Post-mitigation Case 4 verified suite", "mitigation.post_cases"),
        ("REQ-DATA-DUAL", "Dual-solver cross-check diagnostics", "dual_verification"),
    ]
    for req_id, desc, key in json_keys:
        mapper.register(
            ExecutableRequirement(
                req_id=req_id,
                description=desc,
                target_artifact=results_relpath,
                locator=f"json:{key}",
                mandatory=True,
                predicate=_json_key_predicate(results_relpath, key),
            )
        )

    mapper.register(
        ExecutableRequirement(
            req_id="REQ-SCRIPT",
            description="Reproducible Python calculation script",
            target_artifact=script_relpath,
            locator="file:non_empty",
            mandatory=True,
            predicate=_file_exists_predicate(script_relpath),
        )
    )
    return mapper


def verify_t03_study(
    base_net: dict[str, Any],
    baseline_cases: dict[str, PowerFlowResult],
    post_net: dict[str, Any],
    post_cases: dict[str, PowerFlowResult],
    sc_results: list[ShortCircuitBusResult],
    workspace_root: Path | None = None,
    requirement_mapper: RequirementMapper | None = None,
    v_n0_limits: tuple[float, float] = (0.95, 1.05),
    v_n1_limits: tuple[float, float] = (0.917, 1.058),
) -> VerificationSummary:
    """Execute all 6 T03 verification gates and return structured pass/fail report."""
    summary = VerificationSummary()

    # Gate V1 [VETO]: Per-unit ONAN base, utility/xfmr impedance, Q/PF retention
    v1_fails: list[str] = []
    if float(base_net.get("utility_source", {}).get("mva_sc_3ph", 0.0)) <= 0:
        v1_fails.append("Missing or non-positive utility_source.mva_sc_3ph")
    for xf in base_net.get("transformers", []):
        if "s_onan_mva" not in xf or "z_pct_on_onan" not in xf:
            v1_fails.append(f"Xfmr {xf.get('id')} missing ONAN base fields (s_onan_mva / z_pct_on_onan)")
        elif xf.get("s_onaf_mva") and float(xf["s_onan_mva"]) > float(xf["s_onaf_mva"]):
            v1_fails.append(f"Xfmr {xf.get('id')} s_onan_mva > s_onaf_mva (possible rating swap)")
    for ld in base_net.get("loads", []):
        if float(ld.get("pf_exist", 1.0)) == 1.0 and not ld.get("explicit_unity_pf", False):
            v1_fails.append(f"Load at {ld.get('bus')} has pf_exist=1.0 without explicit_unity_pf=True")
    if len(base_net.get("contingencies", [])) < 1:
        v1_fails.append("No N-1 contingencies defined")
    summary.gates.append(GateResult("V1", "Per-Unit ONAN & Modeling Integrity", True, not v1_fails, failures=v1_fails))

    # Gate V2 [VETO]: Convergence (<1e-8 p.u.) & Power Conservation (<1e-6 p.u.)
    v2_fails: list[str] = []
    max_mis = 0.0
    max_p_res = 0.0
    for tag, suite in (("base", baseline_cases), ("post", post_cases)):
        for cid, res in suite.items():
            max_mis = max(max_mis, res.max_mismatch_pu)
            max_p_res = max(max_p_res, res.p_balance_residual_pu)
            if not res.converged or res.max_mismatch_pu >= 1e-8:
                v2_fails.append(f"{tag}/{cid}: mismatch={res.max_mismatch_pu:.2e} (>=1e-8)")
            if res.p_balance_residual_pu >= 1e-6:
                v2_fails.append(f"{tag}/{cid}: P-balance residual={res.p_balance_residual_pu:.2e} (>=1e-6)")
    summary.gates.append(
        GateResult(
            "V2",
            "Convergence & Power Conservation",
            True,
            not v2_fails,
            metrics={"max_mismatch_pu": max_mis, "max_p_balance_residual_pu": max_p_res},
            failures=v2_fails,
        )
    )

    # Gate V3 [VETO]: Independent Dual-Solver Cross-Check (V < 0.01%, I < 0.05%)
    v3_fails: list[str] = []
    max_v_diff_pct = 0.0
    max_i_diff_pct = 0.0
    for cid in ("Case_1_Future_N0", "Case_3_LightLoad"):
        if cid not in post_cases:
            continue
        res_a = post_cases[cid]
        mode = "light" if cid == "Case_3_LightLoad" else "future"
        net_for_b = post_net
        if cid == "Case_3_LightLoad":
            net_for_b = deepcopy(post_net)
            for cap in net_for_b.get("capacitors", []):
                if cap.get("switched", True):
                    cap["status"] = "open"
        res_b = solve_zbus_gauss_crosscheck(net_for_b, case_id=cid, mode=mode, is_contingency=False)
        for bus, va in res_a.v_mag_pu.items():
            vb = res_b.v_mag_pu[bus]
            diff_pct = 100.0 * abs(va - vb) / max(va, 1e-9)
            max_v_diff_pct = max(max_v_diff_pct, diff_pct)
            if diff_pct >= 0.01:
                v3_fails.append(f"{cid}:{bus} V diff={diff_pct:.4f}% (>=0.01%)")
        b_map = {br["id"]: br["i_a"] for br in res_b.branch_results}
        for br in res_a.branch_results:
            ia = br["i_a"]
            ib = b_map.get(br["id"], 0.0)
            if ia > 1.0:
                diff_pct = 100.0 * abs(ia - ib) / ia
                max_i_diff_pct = max(max_i_diff_pct, diff_pct)
                if diff_pct >= 0.05:
                    v3_fails.append(f"{cid}:Branch {br['id']} I diff={diff_pct:.4f}% (>=0.05%)")
    summary.gates.append(
        GateResult(
            "V3",
            "Dual-Solver Cross-Check (NR vs Z-Bus)",
            True,
            not v3_fails,
            metrics={"max_v_diff_pct": round(max_v_diff_pct, 6), "max_i_diff_pct": round(max_i_diff_pct, 6)},
            failures=v3_fails,
        )
    )

    # Gate V4: Completeness & Anti-Constant-Scenario Check
    v4_fails: list[str] = []
    required_prefixes = ("Case_0_Existing", "Case_1_Future_N0", "Case_3_LightLoad")
    for req in required_prefixes:
        if req not in baseline_cases:
            v4_fails.append(f"Missing baseline case {req}")
    if not any(k.startswith("Case_2") for k in baseline_cases):
        v4_fails.append("Missing N-1 contingency cases (Case_2*)")
    p_losses = {round(r.p_loss_mw, 5) for r in baseline_cases.values()}
    if len(baseline_cases) >= 3 and len(p_losses) == 1:
        v4_fails.append("W_SCENARIO_CONSTANT: all scenarios produced identical P_loss_mw")
    summary.gates.append(GateResult("V4", "Case Matrix & Anti-Constant Guard", True, not v4_fails, failures=v4_fails))

    # Gate V5 [VETO]: Post-Mitigation Compliance (Range A/B, Ampacity <=100%, Light-Load <=1.05, SC Duty)
    v5_fails: list[str] = []
    util_bus = post_net.get("utility_source", {}).get("bus", "UTIL")
    for cid, res in post_cases.items():
        vmin_lim, vmax_lim = v_n1_limits if cid.startswith("Case_2") else v_n0_limits
        for bus, v in res.v_mag_pu.items():
            if bus in ("GRID_INF", util_bus):
                continue
            if v < vmin_lim or v > vmax_lim:
                v5_fails.append(f"Post {cid}:{bus} V={v:.4f} outside [{vmin_lim}, {vmax_lim}]")
        for br in res.branch_results:
            if br["status"] == "closed" and br["loading_pct"] > 100.0:
                v5_fails.append(f"Post {cid}:Branch {br['id']} loading={br['loading_pct']}% (>100%)")
        for xf in res.transformer_results:
            if xf["status"] == "closed" and xf["governing_loading_pct"] > 100.0:
                v5_fails.append(f"Post {cid}:Xfmr {xf['id']} loading={xf['governing_loading_pct']}% (>100%)")
    for sc in sc_results:
        if sc.status != "PASS":
            v5_fails.append(
                f"SC {sc.bus}: Ik_asym={sc.ik_asym_ka} kA vs rating={sc.breaker_rating_ka} kA ({sc.duty_pct}%)"
            )
    summary.gates.append(
        GateResult("V5", "Post-Mitigation & Short-Circuit Compliance", True, not v5_fails, failures=v5_fails)
    )

    # Gate V6: Executable Requirement-to-Deliverable Coverage (canonical RequirementMapper)
    v6_fails: list[str] = []
    v6_metrics: dict[str, Any]
    if workspace_root is not None and requirement_mapper is not None:
        all_results = requirement_mapper.verify_all({"workspace_root": str(workspace_root)})
        failures = requirement_mapper.mandatory_failures(all_results)
        for miss in failures:
            v6_fails.append(f"{miss.req_id} ({miss.target_artifact}): {miss.detail}")
        mandatory_total = sum(1 for r in all_results if r.mandatory)
        v6_metrics = {"mandatory_passed": mandatory_total - len(failures), "mandatory_total": mandatory_total}
    else:
        v6_metrics = {"skipped": True}
    summary.gates.append(
        GateResult("V6", "Deliverable Requirement Mapping", True, not v6_fails, metrics=v6_metrics, failures=v6_fails)
    )

    return summary
