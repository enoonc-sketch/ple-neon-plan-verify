from __future__ import annotations

import ast
import inspect
import math
from dataclasses import dataclass
from typing import Any

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)
from ple.solvers import t14_clay_settlement_verifier as solver
from ple.solvers.t14_clay_settlement_verifier import (
    SettlementConfig,
    SettlementResult,
    boussinesq_center_I,
    boussinesq_rect_corner_I,
    effective_vertical_stress_kpa,
    resolve_q_net,
)


@dataclass(frozen=True)
class GateOutcome:
    gate_id: str
    veto: bool
    passed: bool
    detail: str


def check_v1_no_natural_log(module_source: str) -> GateOutcome:
    """V1 [VETO]: AST scan forbidding bare math.log / np.log calls (must use log10)."""
    tree = ast.parse(module_source)
    violations: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "log"
        ):
            violations.append(node.lineno)
    ok = len(violations) == 0
    return GateOutcome(
        gate_id="V1_LOG10_ONLY",
        veto=True,
        passed=ok,
        detail=(
            "Zero bare .log() calls found; log10 enforced."
            if ok
            else f"Forbidden .log() at lines {violations}"
        ),
    )


def check_v2_boussinesq_shallow_and_monotonic() -> GateOutcome:
    """V2 [VETO]: Verify shallow limit 4*I(100,100) == 1.0 (arctan+pi) & monotonic decay."""
    lim_val = 4.0 * boussinesq_rect_corner_I(100.0, 100.0)
    lim_ok = abs(lim_val - 1.0) < 1e-4

    depths = [0.05, 0.25, 0.5, 0.9, 1.0, 1.5, 3.0, 6.0, 12.0]
    vals = [boussinesq_center_I(3.0, 3.0, z) for z in depths]
    positive_ok = all(0.0 < v <= 1.0 for v in vals)
    mono_ok = all(vals[i] > vals[i + 1] for i in range(len(vals) - 1))
    ok = lim_ok and positive_ok and mono_ok
    return GateOutcome(
        gate_id="V2_BOUSSINESQ_BRANCH",
        veto=True,
        passed=ok,
        detail=f"4*I(100,100)={lim_val:.6f}, positive={positive_ok}, monotonic={mono_ok}",
    )


def check_v3_net_pressure_unloading(cfg: SettlementConfig, res: SettlementResult) -> GateOutcome:
    """V3 [VETO]: Verify excavation unloading subtracted (q_net = q_gross - sigma_v0_base)."""
    expected_sigma_base = effective_vertical_stress_kpa(
        cfg.footing.Df_m, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
    )
    if cfg.footing.q_net_kpa is None:
        expected_q_net = res.q_gross_kpa - expected_sigma_base + cfg.footing.surcharge_kpa
        ok = abs(res.q_net_kpa - expected_q_net) < 1e-2 and res.q_net_kpa < res.q_gross_kpa
    else:
        ok = abs(res.q_net_kpa - cfg.footing.q_net_kpa) < 1e-2
    return GateOutcome(
        gate_id="V3_QNET_UNLOADING",
        veto=True,
        passed=ok,
        detail=(
            f"q_gross={res.q_gross_kpa}, "
            f"sigma_v0_base={expected_sigma_base:.2f}, q_net={res.q_net_kpa}"
        ),
    )


def check_v4_buoyant_unit_weight(cfg: SettlementConfig) -> GateOutcome:
    """V4 [VETO]: Verify submerged layers use gamma' = gamma_sat - gamma_w < gamma_sat."""
    for layer in cfg.layers:
        if layer.z_bot_m > cfg.gwt_depth_m:
            z1 = max(layer.z_top_m, cfg.gwt_depth_m) + 0.1
            z2 = min(layer.z_bot_m, z1 + 0.5)
            if z2 > z1:
                s1 = effective_vertical_stress_kpa(
                    z1, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
                )
                s2 = effective_vertical_stress_kpa(
                    z2, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
                )
                grad = (s2 - s1) / (z2 - z1)
                expected = layer.gamma_sat_kpa_m - cfg.gamma_w_kpa_m
                if abs(grad - expected) > 1e-3 or grad >= layer.gamma_sat_kpa_m:
                    return GateOutcome(
                        "V4_BUOYANT_WEIGHT",
                        True,
                        False,
                        f"Bad submerged gradient {grad:.3f} vs {expected:.3f}",
                    )
    return GateOutcome(
        "V4_BUOYANT_WEIGHT",
        True,
        True,
        "Submerged effective stress gradient matches gamma_sat - gamma_w.",
    )


def check_v5_cc_vs_modified_ratio(cfg: SettlementConfig) -> GateOutcome:
    """V5 [VETO]: Verify compressible layers declare is_modified_ratio & e0 when needed."""
    for layer in cfg.layers:
        if not layer.compressible:
            continue
        if not isinstance(layer.is_modified_ratio, bool):
            return GateOutcome(
                "V5_CC_MODIFIED_FLAG",
                True,
                False,
                f"Layer '{layer.name}' missing bool is_modified_ratio",
            )
        if not layer.is_modified_ratio and (layer.e0 is None or layer.e0 <= 0.0):
            return GateOutcome(
                "V5_CC_MODIFIED_FLAG",
                True,
                False,
                f"Layer '{layer.name}' missing valid e0 for raw Cc",
            )
    return GateOutcome(
        "V5_CC_MODIFIED_FLAG",
        True,
        True,
        "All compressible layers explicitly classify Cc vs Cc_eps.",
    )


def check_v6_sublayer_regimes_and_thickness(
    cfg: SettlementConfig, res: SettlementResult
) -> GateOutcome:
    """V6 [VETO]: Verify sublayer dz <= min(B/2, 1.0m) and NC/OC1/OC2 classification."""
    max_dz_allowed = min(cfg.footing.B_m / 2.0, 1.0) + 1e-9
    for row in res.sublayers:
        if row.thickness_m > max_dz_allowed:
            return GateOutcome(
                "V6_REGIME_AND_DZ",
                True,
                False,
                f"Sublayer #{row.index} dz={row.thickness_m:.3f}m > {max_dz_allowed:.2f}m",
            )
        if row.sigma_v0_eff_kpa >= row.sigma_p_kpa - 1e-9:
            expected = "NC"
        elif row.sigma_vf_eff_kpa <= row.sigma_p_kpa + 1e-9:
            expected = "OC1"
        else:
            expected = "OC2"
        if row.regime != expected:
            return GateOutcome(
                "V6_REGIME_AND_DZ",
                True,
                False,
                f"Sublayer #{row.index} regime={row.regime}, expected={expected}",
            )
    return GateOutcome(
        "V6_REGIME_AND_DZ",
        True,
        True,
        f"{len(res.sublayers)} sublayers verified for dz & NC/OC1/OC2.",
    )


def check_v7_mesh_convergence(res: SettlementResult) -> GateOutcome:
    """V7: Mesh refinement 0.5m vs 0.1m relative error < 0.2%."""
    diff = float(res.convergence.get("rel_diff_0.5_vs_0.1_pct", 999.0))
    ok = diff < 0.2
    return GateOutcome(
        "V7_MESH_CONVERGENCE",
        False,
        ok,
        f"rel_diff(0.5m vs 0.1m)={diff:.4f}% (limit < 0.2%)",
    )


def check_v8_independent_dual_script(
    cfg: SettlementConfig, res: SettlementResult
) -> GateOutcome:
    """V8: Independent Simpson-style fine-grid re-integration cross-check (< 0.1% diff)."""
    _, _, q_net = resolve_q_net(cfg)
    f = cfg.footing
    sc_indep_mm = 0.0
    dz_fine = 0.01  # independent ultra-fine quadrature
    for layer in sorted(cfg.layers, key=lambda item: item.z_top_m):
        if not layer.compressible:
            continue
        za = max(layer.z_top_m, f.Df_m)
        zb = layer.z_bot_m
        if zb <= za:
            continue
        if layer.cc is None or layer.cr is None:
            raise ValueError(f"Layer '{layer.name}' missing cc/cr")
        if layer.is_modified_ratio:
            cc_eff = layer.cc
            cr_eff = layer.cr
        else:
            if layer.e0 is None:
                raise ValueError(f"Layer '{layer.name}' missing e0")
            cc_eff = layer.cc / (1.0 + layer.e0)
            cr_eff = layer.cr / (1.0 + layer.e0)
        n_steps = max(10, int(math.ceil((zb - za) / dz_fine)))
        h = (zb - za) / n_steps
        for i in range(n_steps):
            zm = za + (i + 0.5) * h
            sv0 = effective_vertical_stress_kpa(
                zm, cfg.layers, cfg.gwt_depth_m, cfg.gamma_w_kpa_m
            )
            if layer.ocr_mode == "constant_sigma_p":
                if layer.sigma_p_kpa is None:
                    raise ValueError(f"Layer '{layer.name}' missing sigma_p_kpa")
                sp = layer.sigma_p_kpa
            elif layer.ocr_mode == "constant_ocr":
                if layer.ocr is None:
                    raise ValueError(f"Layer '{layer.name}' missing ocr")
                sp = layer.ocr * sv0
            else:
                if layer.pop_kpa is None:
                    raise ValueError(f"Layer '{layer.name}' missing pop_kpa")
                sp = sv0 + layer.pop_kpa
            d_sig = (
                q_net * boussinesq_center_I(f.B_m, f.L_m, zm - f.Df_m)
                if cfg.stress_method == "Boussinesq_center"
                else q_net * f.B_m * f.L_m / ((f.B_m + zm - f.Df_m) * (f.L_m + zm - f.Df_m))
            )
            svf = sv0 + d_sig
            if sv0 >= sp:
                sc_indep_mm += cc_eff * h * math.log10(svf / sv0) * 1000.0
            elif svf <= sp:
                sc_indep_mm += cr_eff * h * math.log10(svf / sv0) * 1000.0
            else:
                sc_indep_mm += (
                    (cr_eff * math.log10(sp / sv0) + cc_eff * math.log10(svf / sp)) * h * 1000.0
                )

    rel_pct = abs(res.sc_1d_flex_mm - sc_indep_mm) / max(sc_indep_mm, 1e-9) * 100.0
    ok = rel_pct < 0.1
    return GateOutcome(
        gate_id="V8_DUAL_SCRIPT_XCHECK",
        veto=False,
        passed=ok,
        detail=(
            f"primary={res.sc_1d_flex_mm:.3f}mm, indep={sc_indep_mm:.3f}mm, "
            f"diff={rel_pct:.4f}% (<0.1%)"
        ),
    )


def _check_report_sections(report_md: str, res: SettlementResult) -> tuple[bool, str]:
    required = ["Section 1", "Section 2", "Section 3", "Section 4"]
    if res.verdict == "FAIL":
        required.append("Section 5")
    missing = [s for s in required if s not in report_md]
    if missing:
        return False, f"Missing report sections: {missing}"
    if res.verdict not in report_md:
        return False, f"Explicit verdict '{res.verdict}' not stated in report"
    return True, f"All required sections {required} and verdict '{res.verdict}' present."


def build_t14_requirement_mapper() -> RequirementMapper:
    """Bind T14 §9-§10 requirements to canonical RequirementMapper executable checks."""
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="T14-R1-VETO-GATES",
            description="All V1-V6 veto gates must pass",
            target_artifact="calc_json",
            locator="gates:V1-V6",
            mandatory=True,
            predicate=lambda ctx: (
                all(g.passed for g in ctx["gates"] if g.veto),
                ", ".join(
                    f"{g.gate_id}={'OK' if g.passed else 'FAIL'}"
                    for g in ctx["gates"]
                    if g.veto
                ),
            ),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T14-R2-CONVERGENCE-AND-XCHECK",
            description="Mesh convergence < 0.2% and dual-script check < 0.1%",
            target_artifact="calc_json",
            locator="gates:V7-V8",
            mandatory=True,
            predicate=lambda ctx: (
                all(
                    g.passed
                    for g in ctx["gates"]
                    if g.gate_id in ("V7_MESH_CONVERGENCE", "V8_DUAL_SCRIPT_XCHECK")
                ),
                ", ".join(
                    f"{g.gate_id}:{g.detail}"
                    for g in ctx["gates"]
                    if g.gate_id in ("V7_MESH_CONVERGENCE", "V8_DUAL_SCRIPT_XCHECK")
                ),
            ),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T14-R3-REPORT-SECTIONS",
            description="Report contains required Sections 1-4 (and Section 5 if FAIL)",
            target_artifact="report_md",
            locator="sections:1-5",
            mandatory=True,
            predicate=lambda ctx: _check_report_sections(ctx["report_md"], ctx["result"]),
        )
    )
    return mapper


def run_all_t14_gates(
    cfg: SettlementConfig, res: SettlementResult, report_md: str
) -> dict[str, Any]:
    src = inspect.getsource(solver)
    gates = [
        check_v1_no_natural_log(src),
        check_v2_boussinesq_shallow_and_monotonic(),
        check_v3_net_pressure_unloading(cfg, res),
        check_v4_buoyant_unit_weight(cfg),
        check_v5_cc_vs_modified_ratio(cfg),
        check_v6_sublayer_regimes_and_thickness(cfg, res),
        check_v7_mesh_convergence(res),
        check_v8_independent_dual_script(cfg, res),
    ]
    mapper = build_t14_requirement_mapper()
    verification_results: list[VerificationResult] = mapper.verify_all(
        {"gates": gates, "result": res, "report_md": report_md}
    )
    failures = mapper.mandatory_failures(verification_results)
    return {
        "gates": gates,
        "verification_results": verification_results,
        "mandatory_failures": failures,
        "all_passed": all(g.passed for g in gates) and len(failures) == 0,
    }
