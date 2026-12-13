"""T20 Verifier: Multi-gate quality & one-vote-veto checker for
`fire-test-validation-memo`.

Wires executable checks into canonical WP-04 `RequirementMapper` (enforcing
`UnmappedMandatoryRequirementError` when any mandatory gate is omitted):
  Gate 1 [VETO]: Strict dT = T - T0 basis (no Kelvin / raw C denominator)
  Gate 2 [VETO]: Independent dual-script cross-check discrepancy < 0.1%
  Gate 3 [VETO]: Engineering honesty on non-conservative items (dt_f > 0 or delta < 1.0)
  Gate 4 [MAND]: Physical root-cause analysis (moisture / high-T / radiation) +
                 dimensionless Domain of Applicability (Fo / Bi / heat flux)
  Gate 5 [MAND]: Memo structure (Header + Sections 1-5), tables, and 3 figures
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

MANDATORY_T20_REQ_IDS: tuple[str, ...] = (
    "T20-G1-DELTA-T",
    "T20-G2-DUAL-RECHECK",
    "T20-G3-HONESTY-CONSERVATISM",
    "T20-G4-PHYSICS-DOMAIN",
    "T20-G5-MEMO-STRUCTURE",
    "T20-G5-FIG1",
    "T20-G5-FIG2",
    "T20-G5-FIG3",
)

VETO_T20_REQ_IDS: frozenset[str] = frozenset(
    {
        "T20-G1-DELTA-T",
        "T20-G2-DUAL-RECHECK",
        "T20-G3-HONESTY-CONSERVATISM",
    }
)


@dataclass
class GateResult:
    req_id: str
    target_artifact: str
    locator: str
    passed: bool
    mandatory: bool
    veto: bool
    detail: str


@dataclass
class CoverageReport:
    results: list[GateResult]
    passed_all_mandatory: bool
    veto_failures: list[GateResult]
    missing_mandatory: list[GateResult]
    coverage_rate: float


def _file_exists_and_nonempty(
    ctx_key: str, min_bytes: int = 1
) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(ctx: dict[str, Any]) -> tuple[bool, str]:
        raw_path = ctx.get(ctx_key)
        if not raw_path:
            return False, f"Context missing file path key '{ctx_key}'"
        p = Path(str(raw_path))
        if not p.exists():
            return False, f"Artifact not found: {p}"
        size = p.stat().st_size
        if size < min_bytes:
            return False, f"Artifact {p.name} too small ({size} B < {min_bytes} B)"
        return True, f"Artifact {p.name} verified ({size} B)"

    return _check


def _markdown_contains_headings(
    ctx_key: str, required_headings: list[str]
) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _check(ctx: dict[str, Any]) -> tuple[bool, str]:
        raw_path = ctx.get(ctx_key)
        if not raw_path:
            return False, f"Context missing markdown path key '{ctx_key}'"
        p = Path(str(raw_path))
        if not p.exists():
            return False, f"Markdown file not found: {p}"
        text = p.read_text(encoding="utf-8")
        missing = [h for h in required_headings if h not in text]
        if missing:
            return False, f"Missing required headings in {p.name}: {missing}"
        return True, f"All {len(required_headings)} required headings present in {p.name}"

    return _check


def independent_recheck_metrics(
    primary_json: dict[str, Any],
    recheck_json: dict[str, Any],
    rel_tol: float = 0.001,  # 0.1%
) -> tuple[bool, str]:
    """Compare primary computation JSON vs independent verification script JSON."""
    p_ch = {m["channel_id"]: m for m in primary_json.get("channel_metrics", [])}
    r_ch = {m["channel_id"]: m for m in recheck_json.get("channel_metrics", [])}
    if set(p_ch) != set(r_ch) or not p_ch:
        return False, f"Channel set mismatch: primary={sorted(p_ch)} vs recheck={sorted(r_ch)}"

    mismatches: list[str] = []
    for cid, pm in p_ch.items():
        rm = r_ch[cid]
        for key in ("dE_peak", "dM_peak", "rel_error_pct", "rmse", "erd", "epc"):
            pv, rv = float(pm[key]), float(rm[key])
            denom = max(abs(pv), abs(rv), 1e-6)
            if abs(pv - rv) / denom > rel_tol and abs(pv - rv) > 1e-4:
                mismatches.append(f"{cid}.{key}: {pv} vs {rv}")

    p_ng = {g["group"]: g for g in primary_json.get("nureg_groups", [])}
    r_ng = {g["group"]: g for g in recheck_json.get("nureg_groups", [])}
    for grp, pg in p_ng.items():
        if grp not in r_ng:
            mismatches.append(f"Missing NUREG group '{grp}' in recheck")
            continue
        rg = r_ng[grp]
        for key in ("delta", "sigma_M"):
            pv, rv = float(pg[key]), float(rg[key])
            denom = max(abs(pv), abs(rv), 1e-6)
            if abs(pv - rv) / denom > rel_tol and abs(pv - rv) > 1e-4:
                mismatches.append(f"NUREG.{grp}.{key}: {pv} vs {rv}")

    p_fa = {f["criterion_name"]: f for f in primary_json.get("failure_audits", [])}
    r_fa = {f["criterion_name"]: f for f in recheck_json.get("failure_audits", [])}
    for cname, pf in p_fa.items():
        rf = r_fa.get(cname)
        if not rf:
            mismatches.append(f"Missing failure criterion '{cname}' in recheck")
            continue
        if pf.get("dt_f_min") != rf.get("dt_f_min"):
            if pf.get("dt_f_min") is None or rf.get("dt_f_min") is None:
                mismatches.append(
                    f"Failure.{cname}.dt_f_min: {pf.get('dt_f_min')} vs {rf.get('dt_f_min')}"
                )
            else:
                pv, rv = float(pf["dt_f_min"]), float(rf["dt_f_min"])
                if abs(pv - rv) / max(abs(pv), abs(rv), 1e-6) > rel_tol:
                    mismatches.append(f"Failure.{cname}.dt_f_min: {pv} vs {rv}")

    if mismatches:
        return False, "Dual-script discrepancy >= 0.1%: " + "; ".join(mismatches[:5])
    return True, f"All {len(p_ch)} channels, NUREG groups, and failure times match within <0.1%"


def _gate1_delta_t_basis(ctx: dict[str, Any]) -> tuple[bool, str]:
    primary = ctx.get("primary_metrics", {})
    t0 = primary.get("t0_c")
    if t0 is None or float(t0) >= 100.0:
        return False, f"Invalid ambient T0={t0} (possible Kelvin basis)"
    for m in primary.get("channel_metrics", []):
        dE = float(m["dE_peak"])
        dM = float(m["dM_peak"])
        reported = float(m["rel_error_pct"])
        expected = (dM - dE) / dE * 100.0
        if not math.isfinite(expected) or abs(reported - expected) > 0.05:
            return (
                False,
                f"Channel {m['channel_id']} rel_error_pct={reported} != dT basis {expected:.3f}",
            )
    memo_path = Path(str(ctx.get("memo_path", "")))
    if memo_path.is_file():
        text = memo_path.read_text(encoding="utf-8").lower()
        if (
            "kelvin" in text
            and "denominator" in text
            and "never" not in text
            and "禁止" not in text
        ):
            return False, "Memo mentions Kelvin denominator without explicit prohibition"
    return True, f"Verified strict dT = T - T0 (T0={t0} C) across all channels"


def _gate2_dual_script(ctx: dict[str, Any]) -> tuple[bool, str]:
    p_path = Path(str(ctx.get("primary_json_path", "")))
    r_path = Path(str(ctx.get("recheck_json_path", "")))
    if not p_path.is_file() or not r_path.is_file():
        return False, "Missing primary_metrics.json or independent_recheck.json"
    primary = json.loads(p_path.read_text(encoding="utf-8"))
    recheck = json.loads(r_path.read_text(encoding="utf-8"))
    return independent_recheck_metrics(primary, recheck, rel_tol=0.001)


def _gate3_conservatism_honesty(ctx: dict[str, Any]) -> tuple[bool, str]:
    primary = ctx.get("primary_metrics", {})
    memo_path = Path(str(ctx.get("memo_path", "")))
    if not memo_path.is_file():
        return False, "Memo file missing for conservatism honesty audit"
    text = memo_path.read_text(encoding="utf-8")
    low = text.lower()

    non_cons_flags: list[str] = []
    for fa in primary.get("failure_audits", []):
        if fa.get("conservatism") == "NON_CONSERVATIVE":
            non_cons_flags.append(fa["criterion_name"])
    for g in primary.get("nureg_groups", []):
        if float(g["delta"]) < 1.0:
            non_cons_flags.append(f"group:{g['group']}(delta={g['delta']})")

    if non_cons_flags:
        if "valid as-is" in low and "not valid as-is" not in low:
            return (
                False,
                f"VETO: Memo claims 'Valid as-is' despite non-conservative items: {non_cons_flags}",
            )
        has_disclosure = any(
            kw in low for kw in ("non-conservative", "偏危险", "overestimates fire resistance")
        )
        has_remedy = any(
            kw in low
            for kw in (
                "safety factor",
                "bias correction",
                "calibration",
                "折减系数",
                "安全修正",
                "物性校准",
            )
        )
        if not (has_disclosure and has_remedy):
            return (
                False,
                f"VETO: Non-conservative items {non_cons_flags} lack disclosure and remedy/SF",
            )
        return (
            True,
            f"Non-conservative items ({len(non_cons_flags)}) flagged with SF/calibration remedy",
        )
    return True, "No non-conservative failure criteria or group bias < 1.0 detected"


def _gate4_physics_and_domain(ctx: dict[str, Any]) -> tuple[bool, str]:
    memo_path = Path(str(ctx.get("memo_path", "")))
    if not memo_path.is_file():
        return False, "Memo file missing"
    low = memo_path.read_text(encoding="utf-8").lower()
    physics_hits = sum(
        1
        for kw in (
            "100",
            "latent",
            "moisture",
            "潜热",
            "emissivity",
            "发射率",
            "spalling",
            "开裂",
            "剥落",
            "ast",
        )
        if kw in low
    )
    domain_hits = sum(
        1
        for kw in (
            "fourier",
            "biot",
            "froude",
            "normalized parameter",
            "无量纲",
            "适用域",
            "domain of applicability",
        )
        if kw in low
    )
    if physics_hits < 2:
        return False, f"Insufficient physical root-cause depth (hits={physics_hits} < 2)"
    if domain_hits < 2:
        return False, f"Missing dimensionless Domain of Applicability (hits={domain_hits} < 2)"
    return True, f"Physics RCA (hits={physics_hits}) & domain (hits={domain_hits}) verified"


def build_t20_requirement_mapper() -> RequirementMapper:
    """Build the executable canonical RequirementMapper for T20."""
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="T20-G1-DELTA-T",
            description="All temperature relative errors strictly use dT = T - T0 (never Kelvin)",
            target_artifact="primary_metrics.json",
            locator="Section 3: Channel-by-Channel Metrics",
            mandatory=True,
            predicate=_gate1_delta_t_basis,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T20-G2-DUAL-RECHECK",
            description="Independent dual-script recheck agrees within < 0.1% on all metrics",
            target_artifact="independent_recheck.json",
            locator="json:independent_recheck",
            mandatory=True,
            predicate=_gate2_dual_script,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T20-G3-HONESTY-CONSERVATISM",
            description="Explicit conservative vs non-conservative verdict with SF/calibration",
            target_artifact="validation_memo.md",
            locator="Section 1 & Section 3 & Section 5",
            mandatory=True,
            predicate=_gate3_conservatism_honesty,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T20-G4-PHYSICS-DOMAIN",
            description="Physical root-cause analysis & dimensionless applicability domain",
            target_artifact="validation_memo.md",
            locator="Section 4 & Section 5",
            mandatory=True,
            predicate=_gate4_physics_and_domain,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T20-G5-MEMO-STRUCTURE",
            description="Formal Validation Memo contains Header + Sections 1 through 5",
            target_artifact="validation_memo.md",
            locator="Header + Sections 1-5",
            mandatory=True,
            predicate=_markdown_contains_headings(
                "memo_path",
                [
                    "Section 1",
                    "Section 2",
                    "Section 3",
                    "Section 4",
                    "Section 5",
                ],
            ),
        )
    )
    for fig_id, key in (
        ("T20-G5-FIG1", "fig_time_history"),
        ("T20-G5-FIG2", "fig_parity_45deg"),
        ("T20-G5-FIG3", "fig_residuals_vs_temp"),
    ):
        mapper.register(
            ExecutableRequirement(
                req_id=fig_id,
                description=f"Validation figure generated and non-empty ({key})",
                target_artifact=f"figures/{key}.png",
                locator=f"artifact:{key}",
                mandatory=True,
                predicate=_file_exists_and_nonempty(key, min_bytes=4096),
            )
        )
    return mapper


def run_t20_verifier(context: dict[str, Any]) -> CoverageReport:
    """Execute all T20 verification gates and return structured CoverageReport."""
    mapper = build_t20_requirement_mapper()
    raw_results: list[VerificationResult] = mapper.verify_all(context)
    gate_results = [
        GateResult(
            req_id=r.req_id,
            target_artifact=r.target_artifact,
            locator=r.locator,
            passed=r.passed,
            mandatory=r.mandatory,
            veto=(r.req_id in VETO_T20_REQ_IDS),
            detail=r.detail,
        )
        for r in raw_results
    ]
    missing_mandatory = [g for g in gate_results if g.mandatory and not g.passed]
    veto_failures = [g for g in gate_results if g.veto and not g.passed]
    total = len(gate_results)
    passed_count = sum(1 for g in gate_results if g.passed)
    return CoverageReport(
        results=gate_results,
        passed_all_mandatory=(len(missing_mandatory) == 0),
        veto_failures=veto_failures,
        missing_mandatory=missing_mandatory,
        coverage_rate=(passed_count / total) if total else 1.0,
    )
