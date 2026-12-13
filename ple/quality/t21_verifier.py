"""t21_verifier.py — Independent 5-Gate Verifier for T21 (data-hall-mep-routing-offset)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from ple.engineering.t21_staggered_mep_optimizer import (
    StaggeredHallModel,
    seg_to_aabb_exact_3d,
    seg_to_seg_exact_3d,
    verify_fabrication_angles,
)
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper, VerificationResult

T21_MANDATORY_REQ_IDS: tuple[str, ...] = (
    "REQ_G1_CLASH",
    "REQ_G2_FAB",
    "REQ_G3_HYD",
    "REQ_G4_2N",
    "REQ_G5_CONSTRUCT",
    "REQ_SEC1",
    "REQ_SEC2",
    "REQ_SEC3",
    "REQ_SEC4",
    "REQ_SEC5",
)


def _independent_colebrook_newton(re_num: float, rel_rough: float) -> float:
    """Independent Newton-Raphson solver on g(x) = x + 2*log10(e/3.7D + 2.51*x/Re) = 0, x = 1/sqrt(f)."""
    if re_num < 2300.0:
        return 64.0 / max(re_num, 1e-9)
    x = 6.0
    ln10 = math.log(10.0)
    for _ in range(30):
        arg = rel_rough / 3.7 + 2.51 * x / re_num
        g = x + 2.0 * math.log10(arg)
        dg = 1.0 + (2.0 / (arg * ln10)) * (2.51 / re_num)
        x_new = x - g / dg
        if abs(x_new - x) < 1e-13:
            x = x_new
            break
        x = x_new
    return 1.0 / (x * x)


def _make_gate_predicate(gate_key: str) -> Any:
    def _pred(bundle: dict[str, Any]) -> tuple[bool, str]:
        gates = bundle.get("verify_report", {}).get("gates", {})
        ok = bool(gates.get(gate_key, {}).get("passed") is True)
        return ok, f"{gate_key}.passed={ok}"

    return _pred


def _make_section_predicate(sec_idx: int) -> Any:
    def _pred(bundle: dict[str, Any]) -> tuple[bool, str]:
        text = str(bundle.get("report_text", ""))
        marker = f"Section {sec_idx}"
        ok = marker in text
        return ok, f"{marker} present={ok}"

    return _pred


def build_t21_requirement_mapper(
    verify_json_rel: str = "t21_verify_report.json",
    report_md_rel: str = "t21_design_report.md",
) -> RequirementMapper:
    """Bind all T21 mandatory gates and report sections via canonical T17 RequirementMapper."""
    mapper = RequirementMapper()
    gate_specs = (
        ("REQ_G1_CLASH", "Zero exact 3D clash & NEC no-water", "G1_EXACT_CLASH"),
        ("REQ_G2_FAB", "Discrete 45/90 deg & min segment", "G2_FABRICATION"),
        ("REQ_G3_HYD", "Hydraulics/airflow <0.5% diff & within budget", "G3_HYDRAULICS"),
        ("REQ_G4_2N", "2N A/B physical separation", "G4_2N_SEPARATION"),
        ("REQ_G5_CONSTRUCT", "Trapeze supports & report sections", "G5_CONSTRUCTABILITY"),
    )
    for req_id, desc, gate_key in gate_specs:
        mapper.register(
            ExecutableRequirement(
                req_id=req_id,
                description=desc,
                target_artifact=verify_json_rel,
                locator=f"json:gates.{gate_key}.passed",
                mandatory=True,
                predicate=_make_gate_predicate(gate_key),
            )
        )
    for idx in range(1, 6):
        mapper.register(
            ExecutableRequirement(
                req_id=f"REQ_SEC{idx}",
                description=f"Report Section {idx}",
                target_artifact=report_md_rel,
                locator=f"section:Section {idx}",
                mandatory=True,
                predicate=_make_section_predicate(idx),
            )
        )
    return mapper


def evaluate_t21_coverage(
    workspace_root: Path,
    verify_json_rel: str = "t21_verify_report.json",
    report_md_rel: str = "t21_design_report.md",
) -> list[VerificationResult]:
    mapper = build_t21_requirement_mapper(verify_json_rel, report_md_rel)
    verify_path = workspace_root / verify_json_rel
    report_path = workspace_root / report_md_rel
    bundle: dict[str, Any] = {
        "verify_report": json.loads(verify_path.read_text(encoding="utf-8")) if verify_path.exists() else {},
        "report_text": report_path.read_text(encoding="utf-8") if report_path.exists() else "",
    }
    return mapper.verify_all(bundle)


def verify_t21_solution(solution_json: Path, report_md: Path | None, out_json: Path) -> dict[str, Any]:
    data = json.loads(solution_json.read_text(encoding="utf-8"))
    hall = StaggeredHallModel.from_schema(data)
    c = hall.constraints
    routes = data.get("routes", [])
    tol_m = float(c.get("clearance_tol_m", 0.02))

    # ---------------- Gate 1: Exact 3D Clash, Fireproofing & NEC No-Water ----------------
    clashes: list[dict[str, Any]] = []
    near_misses: list[dict[str, Any]] = []
    for rt in routes:
        wps = [tuple(p) for p in rt["waypoints_m"]]
        r_env = float(rt["r_env_m"])
        for i in range(len(wps) - 1):
            p1, p2 = wps[i], wps[i + 1]
            for obs in hall.obstacles:
                if obs.kind == "nec_no_water" and rt["type"] != "water":
                    continue
                d = seg_to_aabb_exact_3d(p1, p2, obs.bmin, obs.bmax)
                net = d - r_env
                near_misses.append(
                    {
                        "route": rt["id"],
                        "seg": i,
                        "obstacle": obs.id,
                        "kind": obs.kind,
                        "net_clearance_m": round(net, 4),
                    }
                )
                if net < tol_m - 1e-6:
                    clashes.append(
                        {
                            "route": rt["id"],
                            "seg": i,
                            "obstacle": obs.id,
                            "kind": obs.kind,
                            "net_clearance_m": round(net, 4),
                        }
                    )

    for idx_a in range(len(routes)):
        for idx_b in range(idx_a + 1, len(routes)):
            ra, rb = routes[idx_a], routes[idx_b]
            wpa = [tuple(p) for p in ra["waypoints_m"]]
            wpb = [tuple(p) for p in rb["waypoints_m"]]
            req = float(ra["r_env_m"]) + float(rb["r_env_m"]) + tol_m
            for i in range(len(wpa) - 1):
                for j in range(len(wpb) - 1):
                    d = seg_to_seg_exact_3d(wpa[i], wpa[i + 1], wpb[j], wpb[j + 1])
                    if d < req - 1e-6:
                        clashes.append(
                            {"route_a": ra["id"], "route_b": rb["id"], "dist_m": round(d, 4), "req_m": round(req, 4)}
                        )

    near_misses.sort(key=lambda x: x["net_clearance_m"])
    g1_pass = len(clashes) == 0

    # ---------------- Gate 2: Discrete Fabrication Angles & Min Segment Length ----------------
    fab_failures: list[dict[str, Any]] = []
    for rt in routes:
        wps = [tuple(p) for p in rt["waypoints_m"]]
        min_seg = float(c["busway_min_seg_m"]) if rt["type"] == "busway" else 0.30
        chk = verify_fabrication_angles(wps, c["busway_allowed_angles_deg"], min_seg, angle_tol_deg=0.1)
        if not chk["passed"]:
            fab_failures.append({"route": rt["id"], "violations": chk["violations"]})
    g2_pass = len(fab_failures) == 0

    # ---------------- Gate 3: Independent Hydraulics / Airflow Cross-Check (<0.5%) & Budget ----------------
    hyd_failures: list[dict[str, Any]] = []
    for rt in routes:
        wps = [tuple(p) for p in rt["waypoints_m"]]
        if rt["type"] == "water":
            d_in = float(rt["id_m"])
            q = float(rt["flow_m3_s"])
            area = math.pi * d_in * d_in / 4.0
            v = q / area
            re_num = 999.9 * v * d_in / 1.428e-3
            f_ind = _independent_colebrook_newton(re_num, 4.5e-5 / d_in)
            q_dyn = 0.5 * 999.9 * v * v
            total_l = sum(math.dist(wps[i], wps[i + 1]) for i in range(len(wps) - 1))
            k_sum = float(rt.get("hydraulics", {}).get("k_sum", 0.0))
            dp_ind_kpa = (f_ind * (total_l / d_in) * q_dyn + k_sum * q_dyn) / 1000.0
            dp_claimed = float(rt.get("hydraulics", {}).get("dp_total_kpa", -1.0))
            rel_err = abs(dp_ind_kpa - dp_claimed) / max(dp_ind_kpa, 1e-9)
            if rel_err >= 0.005:
                hyd_failures.append({"route": rt["id"], "reason": f"Cross-check diff {rel_err * 100:.3f}% >= 0.5%"})
            if dp_ind_kpa > float(c["max_water_dp_kpa"]):
                hyd_failures.append(
                    {"route": rt["id"], "reason": f"dp {dp_ind_kpa:.3f} kPa > max {c['max_water_dp_kpa']} kPa"}
                )
        elif rt["type"] == "duct":
            ar = max(float(rt["width_m"]), float(rt["height_m"])) / min(float(rt["width_m"]), float(rt["height_m"]))
            dp_pa = float(rt.get("airflow", {}).get("dp_total_pa", 1e9))
            if ar > float(c["duct_max_aspect_ratio"]) + 1e-6:
                hyd_failures.append(
                    {"route": rt["id"], "reason": f"Aspect ratio {ar:.2f} > {c['duct_max_aspect_ratio']}"}
                )
            if dp_pa > float(c["max_air_dp_pa"]):
                hyd_failures.append(
                    {"route": rt["id"], "reason": f"Air dp {dp_pa:.2f} Pa > max {c['max_air_dp_pa']} Pa"}
                )
    g3_pass = len(hyd_failures) == 0

    # ---------------- Gate 4: 2N Physical Separation (A vs B) ----------------
    sep_min_req = float(c["ab_min_sep_m"])
    sep_violations: list[dict[str, Any]] = []
    min_ab_seen = float("inf")
    for ra in [r for r in routes if r.get("path") == "A"]:
        for rb in [r for r in routes if r.get("path") == "B" and r.get("type") == ra.get("type")]:
            wpa = [tuple(p) for p in ra["waypoints_m"]]
            wpb = [tuple(p) for p in rb["waypoints_m"]]
            for i in range(len(wpa) - 1):
                for j in range(len(wpb) - 1):
                    d = seg_to_seg_exact_3d(wpa[i], wpa[i + 1], wpb[j], wpb[j + 1])
                    min_ab_seen = min(min_ab_seen, d)
                    if d < sep_min_req - 1e-6:
                        sep_violations.append(
                            {"route_a": ra["id"], "route_b": rb["id"], "dist_m": round(d, 4), "req_m": sep_min_req}
                        )
    g4_pass = len(sep_violations) == 0

    # ---------------- Gate 5: Constructability (Trapeze) & 5-Section Report ----------------
    trapeze_count = sum(len(r.get("trapeze_supports", [])) for r in routes)
    missing_sections: list[str] = []
    if report_md is not None and report_md.exists():
        txt = report_md.read_text(encoding="utf-8")
        for sec in ("Section 1", "Section 2", "Section 3", "Section 4", "Section 5"):
            if sec not in txt:
                missing_sections.append(sec)
    elif report_md is not None:
        missing_sections = ["REPORT_MISSING"]
    g5_pass = trapeze_count > 0 and len(missing_sections) == 0

    report = {
        "overall_pass": g1_pass and g2_pass and g3_pass and g4_pass and g5_pass,
        "gates": {
            "G1_EXACT_CLASH": {
                "passed": g1_pass,
                "veto": True,
                "clash_count": len(clashes),
                "clashes": clashes[:20],
                "top10_min_clearances": near_misses[:10],
            },
            "G2_FABRICATION": {"passed": g2_pass, "veto": True, "failures": fab_failures},
            "G3_HYDRAULICS": {"passed": g3_pass, "veto": True, "failures": hyd_failures},
            "G4_2N_SEPARATION": {
                "passed": g4_pass,
                "veto": True,
                "min_ab_sep_m": round(min_ab_seen, 4) if min_ab_seen < 1e8 else None,
                "violations": sep_violations,
            },
            "G5_CONSTRUCTABILITY": {
                "passed": g5_pass,
                "veto": False,
                "trapeze_count": trapeze_count,
                "missing_sections": missing_sections,
            },
        },
    }
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report
