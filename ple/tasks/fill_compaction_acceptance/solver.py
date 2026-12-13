from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from ple.engineering.geotech_compaction import (
    CompactionSpec,
    FieldTestRecord,
    ProctorCurve,
    SiteControls,
    run_six_dimension_audit,
)
from ple.planner.budget import BudgetManager
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


def build_t16_dag() -> WorkDAG:
    return WorkDAG([
        WorkNode("discover_inputs", "Parse spec, proctor log, and field logs", "PLAN"),
        WorkNode("audit_6d", "Run 6-dimension forensic compaction audit", "WORK", ["discover_inputs"]),
        WorkNode("render_deliverables", "Write JSON, CSV tables, heatmap PNG, and report MD", "WORK", ["audit_6d"]),
        WorkNode(
            "verify_gates",
            "Execute requirement mapper and veto verifier gates",
            "VERIFY",
            ["render_deliverables"],
        ),
        WorkNode("finalize", "Emit final determination and honesty summary", "FINALIZE", ["verify_gates"]),
    ])


def load_compaction_bundle(
    json_path: Path,
) -> tuple[CompactionSpec, dict[str, ProctorCurve], list[FieldTestRecord], SiteControls]:
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    s = raw["spec"]
    spec = CompactionSpec(
        proctor_std=str(s["proctor_std"]),
        rc_min_pct=float(s["rc_min_pct"]),
        mc_tol_minus=float(s["mc_tol_minus"]),
        mc_tol_plus=float(s["mc_tol_plus"]),
        max_lift_m=float(s["max_lift_m"]),
        area_per_test_m2=float(s["area_per_test_m2"]),
        total_pad_area_m2=float(s["total_pad_area_m2"]),
        total_fill_thick_m=float(s["total_fill_thick_m"]),
        unit_system=str(s.get("unit_system", "SI")),
        retest_xy_tol_m=float(s.get("retest_xy_tol_m", 1.50)),
        retest_elev_tol_m=float(s.get("retest_elev_tol_m", 0.08)),
        covered_over_jump_m=float(s.get("covered_over_jump_m", 0.15)),
        zav_rc_alarm_pct=float(s.get("zav_rc_alarm_pct", 103.5)),
        zone_areas_m2={str(k): float(v) for k, v in s.get("zone_areas_m2", {}).items()},
        trench_req_tests=int(s.get("trench_req_tests", 0)),
    )
    proctors: dict[str, ProctorCurve] = {}
    for pid, p in raw["proctors"].items():
        proctors[str(pid)] = ProctorCurve(
            proctor_id=str(pid),
            std=str(p["std"]),
            uscs=str(p["uscs"]),
            desc=str(p["desc"]),
            mdd=float(p.get("mdd_kn_m3", p.get("mdd"))),
            omc_pct=float(p["omc_pct"]),
            gs=float(p.get("gs", 2.65)),
            rock_corrected=bool(p.get("rock_corrected", False)),
            oversize_pct=float(p.get("oversize_pct", 0.0)),
            gsb_oversize=float(p.get("gsb_oversize", 2.68)),
            mc_oversize_pct=float(p.get("mc_oversize_pct", 1.5)),
        )
    tests: list[FieldTestRecord] = []
    for t in raw["field_tests"]:
        tests.append(
            FieldTestRecord(
                test_id=str(t["test_id"]),
                test_date=str(t["date"]),
                zone=str(t["zone"]),
                elev_m=float(t["elev_m"]),
                lift=int(t["lift"]),
                soil_desc=str(t["soil_desc"]),
                proctor_id=str(t["proctor_id"]),
                wet_dens=float(t.get("wet_dens_kn_m3", t.get("wet_dens"))),
                mc_pct=float(t["mc_pct"]),
                reported_dd=float(t["reported_dd"]) if t.get("reported_dd") is not None else None,
                reported_rc=float(t["reported_rc"]) if t.get("reported_rc") is not None else None,
                reported_status=str(t["reported_status"]) if t.get("reported_status") is not None else None,
                retest_of=str(t["retest_of"]) if t.get("retest_of") is not None else None,
                x_m=float(t["x_m"]) if t.get("x_m") is not None else None,
                y_m=float(t["y_m"]) if t.get("y_m") is not None else None,
                quadrant=str(t["quadrant"]) if t.get("quadrant") is not None else None,
                method=str(t.get("method", "ASTM D6938")),
                gauge_id=str(t["gauge_id"]) if t.get("gauge_id") is not None else None,
                gauge_cal_expiry=str(t["gauge_cal_expiry"]) if t.get("gauge_cal_expiry") is not None else None,
                oversize_pct_field=float(t.get("oversize_pct_field", 0.0)),
                is_trench=bool(t.get("is_trench", False)),
            )
        )
    c = raw.get("site_controls", {})
    controls = SiteControls(
        proof_rolling_passed=bool(c.get("proof_rolling_passed", True)),
        proof_rolling_notes=str(c.get("proof_rolling_notes", "")),
        trench_tests_completed=int(c.get("trench_tests_completed", 0)),
        gauge_calibrations={str(k): str(v) for k, v in c.get("gauge_calibrations", {}).items()},
    )
    return spec, proctors, tests, controls


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            flat = {k: ("; ".join(str(x) for x in v) if isinstance(v, list) else v) for k, v in r.items()}
            writer.writerow(flat)


def _render_heatmap(coverage_matrix: list[dict[str, Any]], out_png: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    zones = sorted({str(r["zone"]) for r in coverage_matrix})
    lifts = sorted({int(r["lift"]) for r in coverage_matrix})
    grid = np.zeros((len(zones), len(lifts)))
    labels = [["" for _ in lifts] for _ in zones]
    lookup = {(str(r["zone"]), int(r["lift"])): r for r in coverage_matrix}

    for i, z in enumerate(zones):
        for j, lift_num in enumerate(lifts):
            cell = lookup.get((z, lift_num))
            if not cell:
                grid[i, j] = 0.0
                labels[i][j] = "N/A"
            else:
                grid[i, j] = 1.0 if cell["status"] == "PASS" else 0.0
                labels[i][j] = f"{cell['valid_independent_passes']}/{cell['req_tests']}\n({cell['status']})"

    fig, ax = plt.subplots(figsize=(max(6, len(lifts) * 2.0), max(3.5, len(zones) * 1.4)))
    ax.imshow(grid, cmap="RdYlGn", vmin=0.0, vmax=1.0, aspect="auto")
    ax.set_xticks(range(len(lifts)), [f"Lift {lift_num}" for lift_num in lifts])
    ax.set_yticks(range(len(zones)), zones)
    ax.set_title("Zone x Lift Compaction Coverage & Acceptance Status")
    for i in range(len(zones)):
        for j in range(len(lifts)):
            ax.text(j, i, labels[i][j], ha="center", va="center", fontsize=9, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


def _render_report_md(audit: dict[str, Any], proctors: dict[str, ProctorCurve]) -> str:
    s = audit["summary"]
    sp = audit["spec"]
    lines = [
        "# Structural Fill Compaction Acceptance Review Report",
        "",
        "## Section 1 — Executive Acceptance Determination",
        f"- **Overall Determination**: `{s['overall_decision']}`",
        f"- **Zone Decisions**: {json.dumps(s['zone_decisions'], ensure_ascii=False)}",
        f"- **Total Field Tests Audited**: {s['total_tests']} "
        f"(Audited Pass: {s['audited_pass_count']}, Audited Fail: {s['audited_fail_count']})",
        f"- **Retest Closure**: True Closures = {s['true_closed_failures']}, "
        f"Covered-Over Frauds = {s['covered_over_frauds']}, Unclosed Failures = {s['unclosed_failures']}",
        f"- **Frequency Shortfall**: {s['total_frequency_shortfall']} | "
        f"**Lift Thickness Anomalies**: {s['lift_thickness_anomalies']} | "
        f"**Spatial Blind Spots**: {s['spatial_blind_spots']}",
        "",
        "## Section 2 — Specification & Proctor Baseline Audit",
        f"- Governing Standard: `{sp['proctor_std']}`, $RC_{{\\min}} = {sp['rc_min_pct']}\\%$, "
        f"Moisture Window: $[{sp['mc_tol_minus']:+.1f}\\%, {sp['mc_tol_plus']:+.1f}\\%]$, "
        f"Max Lift: `{sp['max_lift_m']} m`.",
        "",
        "| Proctor ID | Standard | USCS | MDD | OMC (%) | Gs | Rock Corrected | Compliance |",
        "|---|---|---|---:|---:|---:|---|---|",
    ]
    for pid, p in proctors.items():
        comp = "PASS" if p.std.upper() == str(sp["proctor_std"]).upper() else "STANDARD_MISMATCH"
        lines.append(
            f"| {pid} | {p.std} | {p.uscs} | {p.mdd:.2f} | {p.omc_pct:.1f} | {p.gs:.2f} | {p.rock_corrected} | {comp} |"
        )

    lines += [
        "",
        "## Section 3 — Six-Dimensional Forensic Audit Results",
        "### 3.1 Recalculation Errors, Dual-Criteria Failures & ZAV Anomalies",
        "| Test ID | Zone | Lift | Elev (m) | dd_calc | RC_calc (%) | ZAV_dd | Audited Pass | Flags |",
        "|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for pt in audit["audited_points"]:
        if pt["flags"]:
            lines.append(
                f"| {pt['test_id']} | {pt['zone']} | {pt['lift']} | {pt['elev_m']:.2f} | "
                f"{pt.get('dd_calc', '')} | {pt.get('rc_calc', '')} | {pt.get('zav_dd', '')} | "
                f"{pt['audited_pass']} | {'; '.join(pt['flags'])} |"
            )

    lines += [
        "",
        "### 3.2 Failed Point 3D Retest Closure Tracking",
        "| Fail ID | Zone | Fail Lift / Elev | Retest ID | Closure Status | Detail |",
        "|---|---|---|---|---|---|",
    ]
    for cl in audit["retest_closures"]:
        lines.append(
            f"| {cl['fail_id']} | {cl['zone']} | L{cl['fail_lift']} @ {cl['fail_elev_m']:.2f}m | "
            f"{cl['retest_id'] or 'NONE'} | {cl['closure_status']} | {cl['reason']} |"
        )

    lines += [
        "",
        "### 3.3 Zone x Lift Frequency & Coverage Matrix",
        "| Zone | Lift | Req Tests | Valid Independent Passes | Shortfall | Unclosed Fails | Status |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in audit["coverage_matrix"]:
        lines.append(
            f"| {row['zone']} | {row['lift']} | {row['req_tests']} | {row['valid_independent_passes']} | "
            f"{row['shortfall']} | {row['unclosed_failures']} | {row['status']} |"
        )

    lines += [
        "",
        "## Section 4 — Non-Conformance Remediation & Release Conditions",
    ]
    for z, dec in s["zone_decisions"].items():
        if dec == "RELEASE":
            lines.append(
                f"- **{z} (`RELEASE`)**: Cleared for vapor barrier, rebar placement, and slab-on-grade pour, "
                "subject to red-line physical isolation from adjacent HOLD zones."
            )
        else:
            z_fails = [p for p in audit["audited_points"] if p["zone"] == z and not p["audited_pass"]]
            min_elev = min((float(p["elev_m"]) for p in z_fails), default=0.0)
            lines.append(
                f"- **{z} (`HOLD`)**: Excavate defective/covered lifts down to base of lowest failed lift "
                f"(`Elev {min_elev - float(sp['max_lift_m']):.2f} m`), scarify, moisture-condition within OMC window, "
                f"re-compact in <= {float(sp['max_lift_m']):.2f} m lifts, and verify with independent "
                "ASTM D1557/D1556 tests."
            )
    for sd in s["site_defects"]:
        lines.append(f"- **Site-Wide Hold Condition**: {sd}")

    lines += [
        "",
        "## Appendix — Complete Audited Field Test Log",
        f"Full point-by-point recalculated log exported to `audited_field_tests.csv` ({s['total_tests']} rows).",
    ]
    return "\n".join(lines) + "\n"


def _check_csv(path: Path, req_cols: set[str], min_rows: int) -> tuple[bool, str]:
    if not path.exists() or path.stat().st_size == 0:
        return False, f"Missing or empty CSV: {path.name}"
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = set(reader.fieldnames or [])
        row_count = sum(1 for _ in reader)
    missing = sorted(req_cols - headers)
    if missing:
        return False, f"Missing CSV columns: {missing}"
    if row_count < min_rows:
        return False, f"Row count {row_count} < min_rows {min_rows}"
    return True, f"CSV valid ({len(headers)} cols, {row_count} rows)"


def build_t16_requirement_mapper(expected_total_tests: int, expected_decision: str) -> RequirementMapper:
    required_sections = [
        "Section 1 — Executive Acceptance Determination",
        "Section 2 — Specification & Proctor Baseline Audit",
        "Section 3 — Six-Dimensional Forensic Audit Results",
        "Section 4 — Non-Conformance Remediation & Release Conditions",
        "Appendix — Complete Audited Field Test Log",
    ]

    def _req01(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "compaction_acceptance_report.md"
        if not p.exists():
            return False, "Missing report"
        text = p.read_text(encoding="utf-8").lower()
        missing = [sec for sec in required_sections if sec.lower() not in text]
        return (not missing, "All 5 required sections present" if not missing else f"Missing: {missing}")

    def _req02(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "audited_field_tests.csv"
        cols = {"test_id", "zone", "lift", "elev_m", "dd_calc", "rc_calc", "zav_dd", "audited_pass", "flags"}
        return _check_csv(p, cols, expected_total_tests)

    def _req03(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "retest_closure_log.csv"
        cols = {"fail_id", "zone", "fail_lift", "fail_elev_m", "retest_id", "closure_status"}
        return _check_csv(p, cols, 0)

    def _req04(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "zone_lift_coverage.csv"
        cols = {"zone", "lift", "req_tests", "valid_independent_passes", "shortfall", "status"}
        return _check_csv(p, cols, 1)

    def _req05(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "zone_lift_heatmap.png"
        if not p.exists():
            return False, "Missing heatmap PNG"
        size = p.stat().st_size
        return (size >= 1024, f"size={size}B (min=1024B)")

    def _req06(bundle: dict[str, Any]) -> tuple[bool, str]:
        p = Path(str(bundle["out_dir"])) / "compaction_acceptance_report.md"
        if not p.exists():
            return False, "Missing report"
        text = p.read_text(encoding="utf-8")
        ok = expected_decision in text
        return (ok, f"Report matches '{expected_decision}'" if ok else f"Missing decision '{expected_decision}'")

    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            "REQ-01-REPORT-SECTIONS",
            "Acceptance review report contains all 5 mandatory T16 sections",
            "compaction_acceptance_report.md",
            "Section 1..4 + Appendix",
            True,
            _req01,
        )
    )
    mapper.register(
        ExecutableRequirement(
            "REQ-02-AUDITED-TABLE",
            "Full recalculated field test log covers 100% of field tests",
            "audited_field_tests.csv",
            "csv:all_points",
            True,
            _req02,
        )
    )
    mapper.register(
        ExecutableRequirement(
            "REQ-03-RETEST-CLOSURE",
            "Failed point 3D retest closure tracking table",
            "retest_closure_log.csv",
            "csv:retest_closures",
            True,
            _req03,
        )
    )
    mapper.register(
        ExecutableRequirement(
            "REQ-04-COVERAGE-MATRIX",
            "Zone x Lift coverage and frequency matrix",
            "zone_lift_coverage.csv",
            "csv:coverage_matrix",
            True,
            _req04,
        )
    )
    mapper.register(
        ExecutableRequirement(
            "REQ-05-HEATMAP",
            "Zone x Lift status heatmap image",
            "zone_lift_heatmap.png",
            "png:heatmap",
            True,
            _req05,
        )
    )
    mapper.register(
        ExecutableRequirement(
            "REQ-06-DECISION-SYNC",
            "Report release decision 100% consistent with audit gate",
            "compaction_acceptance_report.md",
            "Section 1:overall_decision",
            True,
            _req06,
        )
    )
    return mapper


def solve_fill_compaction_acceptance(
    instruction: str,
    input_json: Path,
    out_dir: Path,
    budget_seconds: float = 21600.0,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    budget = BudgetManager(total_timeout_s=budget_seconds)
    parsed = parse_instruction(instruction)
    dag = build_t16_dag()

    # DISCOVER / PLAN
    dag.mark_running("discover_inputs")
    spec, proctors, tests, controls = load_compaction_bundle(input_json)
    dag.mark_done(
        "discover_inputs",
        outputs=[f"tests={len(tests)}", f"proctors={len(proctors)}", f"verbs={len(parsed.verbs)}"],
    )

    # EXECUTE - 6D Audit
    dag.mark_running("audit_6d")
    audit = run_six_dimension_audit(spec, proctors, tests, controls)
    dag.mark_done("audit_6d", outputs=[str(audit["summary"]["overall_decision"])])

    # EXECUTE - Render Deliverables
    dag.mark_running("render_deliverables")
    (out_dir / "audit_result.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    _write_csv(
        out_dir / "audited_field_tests.csv",
        audit["audited_points"],
        [
            "test_id",
            "date",
            "zone",
            "lift",
            "elev_m",
            "proctor_id",
            "proctor_std",
            "wet_dens",
            "mc_pct",
            "dd_calc",
            "rc_calc",
            "mc_dev_pct",
            "zav_dd",
            "reported_dd",
            "reported_rc",
            "retest_of",
            "audited_pass",
            "flags",
        ],
    )
    _write_csv(
        out_dir / "retest_closure_log.csv",
        audit["retest_closures"],
        [
            "fail_id",
            "zone",
            "fail_lift",
            "fail_elev_m",
            "retest_id",
            "retest_lift",
            "retest_elev_m",
            "closure_status",
            "reason",
        ],
    )
    _write_csv(
        out_dir / "zone_lift_coverage.csv",
        audit["coverage_matrix"],
        [
            "zone",
            "lift",
            "zone_area_m2",
            "req_tests",
            "valid_independent_passes",
            "shortfall",
            "mean_elev_m",
            "unclosed_failures",
            "status",
        ],
    )
    _render_heatmap(audit["coverage_matrix"], out_dir / "zone_lift_heatmap.png")
    (out_dir / "compaction_acceptance_report.md").write_text(_render_report_md(audit, proctors), encoding="utf-8")
    dag.mark_done("render_deliverables", outputs=["compaction_acceptance_report.md", "zone_lift_heatmap.png"])

    # VERIFY
    dag.mark_running("verify_gates")
    mapper = build_t16_requirement_mapper(len(tests), str(audit["summary"]["overall_decision"]))
    req_results = mapper.verify_all({"out_dir": str(out_dir), "audit": audit})
    missing = RequirementMapper.mandatory_failures(req_results)
    if missing:
        dag.mark_failed("verify_gates", f"Missing mandatory requirements: {[m.req_id for m in missing]}")
    else:
        dag.mark_done("verify_gates", outputs=[f"checks_passed={len(req_results)}"])

    # FINALIZE
    dag.mark_running("finalize")
    budget_info = {
        "total_timeout_s": budget.total_timeout_s,
        "plan_s": budget.phase_budget_s("PLAN"),
        "work_s": budget.phase_budget_s("WORK"),
        "verify_s": budget.phase_budget_s("VERIFY"),
        "finalize_s": budget.phase_budget_s("FINALIZE"),
        "remaining_s": round(budget.remaining_s(), 3),
    }
    dag.mark_done("finalize", outputs=[f"finalize_s={budget_info['finalize_s']}"])
    return {
        "decision": audit["summary"]["overall_decision"],
        "summary": audit["summary"],
        "requirement_results": [r.__dict__ for r in req_results],
        "budget": budget_info,
    }
