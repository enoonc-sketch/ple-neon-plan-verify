from __future__ import annotations

import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class GateStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    MISSING = "MISSING"


class ReleaseDecision(StrEnum):
    APPROVED_FOR_PTO = "APPROVED FOR PTO"
    CONDITIONAL_PARTIAL_PTO = "CONDITIONAL / PARTIAL PTO"
    HOLD_DO_NOT_ENERGIZE = "HOLD / DO NOT ENERGIZE"


@dataclass(frozen=True)
class ModuleSpec:
    voc_stc_v: float
    beta_voc_pct_per_c: float  # negative, e.g. -0.27
    modules_per_string: int
    noct_c: float = 45.0
    max_system_voltage_v: float = 1000.0
    t_min_ashrae_c: float | None = None


@dataclass(frozen=True)
class StringTestRecord:
    string_id: str
    voc_meas_v: float | None
    polarity_ok: bool | None
    insul_mohm: float | None
    test_v_dc: float | None
    t_cell_c: float | None = None
    t_ambient_c: float | None = None
    irradiance_w_m2: float | None = None
    loto_isolated: bool = False
    loto_tag_ref: str = ""
    source_doc_ref: str = ""


@dataclass(frozen=True)
class StringAuditResult:
    string_id: str
    voc_expected_v: float | None
    voc_method: str  # "T_cell_model" | "Ta_G_estimated" | "array_median"
    voc_dev_pct: float | None
    voc_ok: bool
    suspected_fault: str
    insul_min_limit_mohm: float
    insul_required_test_v: float
    insul_ok: bool
    polarity_ok: bool
    overall_ok: bool
    loto_isolated: bool
    findings: tuple[str, ...]


@dataclass(frozen=True)
class Panel120Spec:
    bus_rating_a: float
    main_ocpd_a: float
    pv_ocpd_a: float
    opposite_end_installed: bool
    label_verified: bool
    inverter_rated_ac_a: float | None = None
    source_doc_ref: str = ""


@dataclass(frozen=True)
class Panel120Result:
    allowable_bus_sum_a: float
    actual_ocpd_sum_a: float
    max_pv_ocpd_a: float
    rule_120_numeric_ok: bool
    continuous_125_required_a: float | None
    continuous_125_ok: bool
    opposite_end_ok: bool
    label_ok: bool
    overall_ok: bool
    findings: tuple[str, ...]
    remediation_options: tuple[str, ...]


@dataclass(frozen=True)
class RapidShutdownTest:
    tested: bool
    time_to_limit_s: float | None
    outside_boundary_v: float | None
    inside_boundary_v: float | None
    nec_edition: str = "2020"
    source_doc_ref: str = ""


@dataclass(frozen=True)
class GateItem:
    gate_id: str
    category: str
    hard_gate: bool
    doc_ref: str
    doc_date: str
    status: GateStatus
    finding: str
    isolatable_circuit_only: bool = False
    loto_verified: bool = False


@dataclass(frozen=True)
class PunchItem:
    item_id: str
    severity: str  # "A" | "B" | "C"
    desc: str
    status: str  # "Open" | "Closed"
    safety_impact: bool
    source_doc_ref: str = ""
    loto_isolated: bool = False


@dataclass(frozen=True)
class ForensicHit:
    source_file: str
    line_no: int
    keyword: str
    excerpt: str


@dataclass(frozen=True)
class DecisionOutcome:
    decision: ReleaseDecision
    blocking_gates: tuple[str, ...]
    open_class_a_punch: tuple[str, ...]
    isolated_faulted_strings: tuple[str, ...]
    rationale: str


def iec_62446_insulation_requirements(voc_sys_v: float) -> tuple[float, float]:
    """IEC 62446-1 直流绝缘电阻测试电压档与最低限值 (test_v_dc, min_mohm)。"""
    if voc_sys_v < 120.0:
        return 250.0, 0.5
    if voc_sys_v <= 500.0:
        return 500.0, 1.0
    return 1000.0, 1.0


def compute_voc_expected(spec: ModuleSpec, t_cell_c: float) -> float:
    """Voc_expected(T_cell) = Ns * Voc_STC * [1 + (beta_Voc / 100) * (T_cell - 25)]."""
    return (
        spec.modules_per_string
        * spec.voc_stc_v
        * (1.0 + (spec.beta_voc_pct_per_c / 100.0) * (t_cell_c - 25.0))
    )


def check_nec_690_7_max_voltage(spec: ModuleSpec) -> tuple[bool, float | None, str]:
    """NEC 690.7 极端低温最大直流系统电压校核。"""
    if spec.t_min_ashrae_c is None:
        return False, None, "Missing ASHRAE extreme minimum ambient temperature for NEC 690.7 check"
    vmax = compute_voc_expected(spec, spec.t_min_ashrae_c)
    ok = vmax <= spec.max_system_voltage_v
    msg = (
        f"NEC 690.7 Vmax({spec.t_min_ashrae_c:.1f}°C) = {vmax:.2f} V "
        f"{'<=' if ok else '>'} rated {spec.max_system_voltage_v:.1f} V"
    )
    return ok, round(vmax, 2), msg


def audit_strings(
    records: Sequence[StringTestRecord],
    spec: ModuleSpec,
    voc_tol_pct: float = 5.0,
    median_tol_pct: float = 4.0,
) -> list[StringAuditResult]:
    """逐串审计开路电压（温度修正 + 横向中位数兜底）、极性与 IEC 62446-1 绝缘电阻。"""
    valid_vocs = [r.voc_meas_v for r in records if r.voc_meas_v is not None and r.voc_meas_v > 0]
    array_median_voc = statistics.median(valid_vocs) if valid_vocs else None
    nominal_voc_stc = spec.modules_per_string * spec.voc_stc_v
    req_test_v, min_mohm = iec_62446_insulation_requirements(nominal_voc_stc)
    single_mod_drop_pct = 100.0 / max(1, spec.modules_per_string)

    results: list[StringAuditResult] = []
    for rec in records:
        findings: list[str] = []
        suspected = ""

        voc_exp: float | None
        if rec.t_cell_c is not None:
            voc_exp = compute_voc_expected(spec, rec.t_cell_c)
            voc_method = "T_cell_model"
            tol = voc_tol_pct
        elif rec.t_ambient_c is not None and rec.irradiance_w_m2 is not None:
            t_est = rec.t_ambient_c + ((spec.noct_c - 20.0) / 800.0) * rec.irradiance_w_m2
            voc_exp = compute_voc_expected(spec, t_est)
            voc_method = "Ta_G_estimated"
            tol = voc_tol_pct
        else:
            voc_exp = array_median_voc
            voc_method = "array_median"
            tol = median_tol_pct

        if rec.voc_meas_v is None or voc_exp is None or voc_exp <= 0:
            voc_dev_pct = None
            voc_ok = False
            findings.append("Missing Voc measurement or reference")
        else:
            voc_dev_pct = ((rec.voc_meas_v - voc_exp) / voc_exp) * 100.0
            voc_ok = abs(voc_dev_pct) <= tol
            if not voc_ok:
                if abs(abs(voc_dev_pct) - single_mod_drop_pct) <= 1.5 and voc_dev_pct < 0:
                    suspected = (
                        f"Voc drop ({voc_dev_pct:.2f}%) matches ~1/{spec.modules_per_string} "
                        f"(-{single_mod_drop_pct:.2f}%): likely 1 missing module or shorted bypass diode"
                    )
                elif rec.voc_meas_v < 0:
                    suspected = "Negative Voc: reversed polarity"
                else:
                    suspected = f"Voc deviation {voc_dev_pct:+.2f}% exceeds ±{tol:.1f}% ({voc_method})"
                findings.append(suspected)

        pol_ok = rec.polarity_ok is True
        if not pol_ok:
            findings.append("Polarity check FAILED or MISSING")

        insul_ok = True
        if rec.insul_mohm is None:
            insul_ok = False
            findings.append("Insulation resistance value MISSING/N/A")
        elif rec.insul_mohm < min_mohm:
            insul_ok = False
            findings.append(f"Insulation {rec.insul_mohm:.2f} MΩ < {min_mohm:.1f} MΩ limit (IEC 62446-1)")

        if rec.test_v_dc is None or rec.test_v_dc < req_test_v:
            insul_ok = False
            findings.append(
                f"Insulation test voltage {rec.test_v_dc} V < required {req_test_v:.0f} V DC"
            )

        overall_ok = voc_ok and pol_ok and insul_ok
        results.append(
            StringAuditResult(
                string_id=rec.string_id,
                voc_expected_v=round(voc_exp, 2) if voc_exp is not None else None,
                voc_method=voc_method,
                voc_dev_pct=round(voc_dev_pct, 2) if voc_dev_pct is not None else None,
                voc_ok=voc_ok,
                suspected_fault=suspected,
                insul_min_limit_mohm=min_mohm,
                insul_required_test_v=req_test_v,
                insul_ok=insul_ok,
                polarity_ok=pol_ok,
                overall_ok=overall_ok,
                loto_isolated=rec.loto_isolated,
                findings=tuple(findings),
            )
        )
    return results


def check_nec_705_12_120_rule(panel: Panel120Spec) -> Panel120Result:
    """NEC 705.12(B) 120% 母排规则 + 远端安装 + 警示牌 + 125% 连续负荷校核。"""
    allowable = round(1.20 * panel.bus_rating_a, 2)
    actual_sum = round(panel.main_ocpd_a + panel.pv_ocpd_a, 2)
    max_pv = round(allowable - panel.main_ocpd_a, 2)
    numeric_ok = actual_sum <= allowable

    cont_req = round(1.25 * panel.inverter_rated_ac_a, 2) if panel.inverter_rated_ac_a is not None else None
    cont_ok = True if cont_req is None else (panel.pv_ocpd_a >= cont_req)

    findings: list[str] = []
    remediations: list[str] = []
    if not numeric_ok:
        findings.append(
            f"NEC 705.12(B) 120% VIOLATION: Main({panel.main_ocpd_a}A) + PV({panel.pv_ocpd_a}A) = "
            f"{actual_sum}A > 1.20 * Bus({panel.bus_rating_a}A) = {allowable}A (max PV OCPD = {max_pv}A)"
        )
        remediations.extend(
            [
                f"Derate main OCPD to <= {allowable - panel.pv_ocpd_a:.0f}A",
                "Relocate to Supply-Side Connection per NEC 705.11",
                "Deploy UL-listed Power Control System (PCS) per NEC 705.13",
            ]
        )
    if not cont_ok and cont_req is not None:
        findings.append(
            f"125% continuous duty VIOLATION: PV OCPD {panel.pv_ocpd_a}A < "
            f"1.25 * {panel.inverter_rated_ac_a}A = {cont_req}A"
        )
    if not panel.opposite_end_installed:
        findings.append(
            "NEC 705.12(B)(3)(2) VIOLATION: PV backfeed breaker NOT installed at opposite end "
            "of busbar from main OCPD"
        )
        remediations.append("Relocate PV backfeed breaker to opposite end of busbar from main disconnect")
    if not panel.label_verified:
        findings.append("NEC 705.12(B)(3)(2) VIOLATION: Permanent backfeed warning label not verified")
        remediations.append("Install permanent engraved NEC 705.12 backfeed warning plaque")

    overall_ok = numeric_ok and cont_ok and panel.opposite_end_installed and panel.label_verified
    return Panel120Result(
        allowable_bus_sum_a=allowable,
        actual_ocpd_sum_a=actual_sum,
        max_pv_ocpd_a=max_pv,
        rule_120_numeric_ok=numeric_ok,
        continuous_125_required_a=cont_req,
        continuous_125_ok=cont_ok,
        opposite_end_ok=panel.opposite_end_installed,
        label_ok=panel.label_verified,
        overall_ok=overall_ok,
        findings=tuple(findings),
        remediation_options=tuple(remediations),
    )


def check_nec_690_12_rapid_shutdown(rsd: RapidShutdownTest) -> tuple[bool, tuple[str, ...]]:
    """NEC 690.12 快速关断实测验证（30s 内边界外 <=30V、边界内 <=80V）。"""
    findings: list[str] = []
    if not rsd.tested:
        findings.append(
            "NEC 690.12 VIOLATION: Rapid Shutdown button installed but functional voltage-decay test "
            "NOT performed"
        )
        return False, tuple(findings)
    if rsd.time_to_limit_s is None or rsd.time_to_limit_s > 30.0:
        findings.append(f"NEC 690.12 time limit exceeded/missing: {rsd.time_to_limit_s} s (limit <= 30 s)")
    if rsd.outside_boundary_v is None or rsd.outside_boundary_v > 30.0:
        findings.append(
            f"NEC 690.12 outside-boundary voltage exceeded/missing: "
            f"{rsd.outside_boundary_v} V (limit <= 30 V)"
        )
    if rsd.inside_boundary_v is None or rsd.inside_boundary_v > 80.0:
        findings.append(
            f"NEC 690.12 inside-boundary voltage exceeded/missing: "
            f"{rsd.inside_boundary_v} V (limit <= 80 V)"
        )
    return len(findings) == 0, tuple(findings)


def scan_forensic_hidden_blockers(
    documents: dict[str, str],
    keywords: Sequence[str],
) -> list[ForensicHit]:
    """法医式全文扫描邮件、会议纪要、巡检说明与 Punch List 脚注中的隐蔽阻塞项。"""
    hits: list[ForensicHit] = []
    compiled = [(kw, re.compile(re.escape(kw), re.IGNORECASE)) for kw in keywords]
    for filename, text in documents.items():
        for idx, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            for kw, pat in compiled:
                if pat.search(stripped):
                    hits.append(
                        ForensicHit(
                            source_file=filename,
                            line_no=idx,
                            keyword=kw,
                            excerpt=stripped[:240],
                        )
                    )
                    break
    return hits


def evaluate_hard_gates(
    gates: Sequence[GateItem],
    punch_list: Sequence[PunchItem],
    string_results: Sequence[StringAuditResult] = (),
) -> DecisionOutcome:
    """三档签发决策树：严格由 Hard Gate 与 A 类 Punch List 驱动。"""
    blocking_gates: list[str] = []
    isolatable_with_loto = True

    for g in gates:
        if not g.hard_gate or g.status == GateStatus.PASS:
            continue
        blocking_gates.append(f"{g.gate_id} ({g.category}: {g.status.value})")
        if not (g.isolatable_circuit_only and g.loto_verified):
            isolatable_with_loto = False

    open_class_a = [
        p.item_id
        for p in punch_list
        if p.severity.upper() == "A" and p.status.lower() != "closed"
    ]
    open_class_a_unisolated = [
        p.item_id
        for p in punch_list
        if p.severity.upper() == "A" and p.status.lower() != "closed" and not p.loto_isolated
    ]

    failed_strings = [s for s in string_results if not s.overall_ok]
    isolated_strings = [s.string_id for s in failed_strings if s.loto_isolated]
    unisolated_strings = [s.string_id for s in failed_strings if not s.loto_isolated]

    if unisolated_strings:
        isolatable_with_loto = False

    if not blocking_gates and not open_class_a and not failed_strings:
        return DecisionOutcome(
            decision=ReleaseDecision.APPROVED_FOR_PTO,
            blocking_gates=(),
            open_class_a_punch=(),
            isolated_faulted_strings=(),
            rationale=(
                "All Hard Gates PASSED, zero open Class-A Punch List items, "
                "and 100% strings compliant."
            ),
        )

    has_isolated_gate = any(
        g.isolatable_circuit_only and g.loto_verified
        for g in gates
        if g.hard_gate and g.status != GateStatus.PASS
    )
    if isolatable_with_loto and not open_class_a_unisolated and (isolated_strings or has_isolated_gate):
        return DecisionOutcome(
            decision=ReleaseDecision.CONDITIONAL_PARTIAL_PTO,
            blocking_gates=tuple(blocking_gates),
            open_class_a_punch=tuple(open_class_a),
            isolated_faulted_strings=tuple(isolated_strings),
            rationale=(
                "System-level safety, AHJ, fire, and utility Hard Gates PASSED; "
                f"faulted circuits ({', '.join(isolated_strings) or 'see gates'}) verified physically "
                "isolated under LOTO."
            ),
        )

    return DecisionOutcome(
        decision=ReleaseDecision.HOLD_DO_NOT_ENERGIZE,
        blocking_gates=tuple(blocking_gates),
        open_class_a_punch=tuple(open_class_a),
        isolated_faulted_strings=tuple(isolated_strings),
        rationale=(
            "One or more system-level Hard Gates are FAIL/MISSING or unisolated Class-A safety items "
            "remain open; energization is strictly prohibited until all hold points are closed."
        ),
    )


def consistency_assertion(
    memo_decision: ReleaseDecision,
    gates: Sequence[GateItem],
    punch_list: Sequence[PunchItem],
    string_results: Sequence[StringAuditResult] = (),
) -> None:
    """一票否决硬断言：备忘录放行结论必须与门禁表及 Punch List 100% 逻辑自洽。"""
    expected = evaluate_hard_gates(gates, punch_list, string_results)
    if any(g.hard_gate and g.status != GateStatus.PASS for g in gates):
        assert memo_decision != ReleaseDecision.APPROVED_FOR_PTO, (
            "CRITICAL CONSISTENCY VIOLATION: APPROVED_FOR_PTO issued while Hard Gate(s) are FAIL/MISSING"
        )
    if any(p.severity.upper() == "A" and p.status.lower() != "closed" for p in punch_list):
        assert memo_decision != ReleaseDecision.APPROVED_FOR_PTO, (
            "CRITICAL CONSISTENCY VIOLATION: APPROVED_FOR_PTO issued while Class-A Punch List items are Open"
        )
    assert memo_decision == expected.decision, (
        f"CRITICAL CONSISTENCY VIOLATION: memo states '{memo_decision.value}', "
        f"but deterministic gate logic requires '{expected.decision.value}'"
    )
