from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ple.engineering.t07_pto_audit_engine import (
    DecisionOutcome,
    ForensicHit,
    GateItem,
    ModuleSpec,
    Panel120Result,
    Panel120Spec,
    PunchItem,
    RapidShutdownTest,
    ReleaseDecision,
    StringAuditResult,
    StringTestRecord,
    audit_strings,
    check_nec_690_7_max_voltage,
    check_nec_690_12_rapid_shutdown,
    check_nec_705_12_120_rule,
    evaluate_hard_gates,
    scan_forensic_hidden_blockers,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.protocol.p01_p08_guards import encode_guarded_frame
from ple.quality.t07_verifier import VerificationGateResult, verify_t07_package

_T07_FORENSIC_KEYWORDS: tuple[str, ...] = (
    "partial",
    "conditional",
    "corrections required",
    "pending",
    "retest",
    "firmware",
    "n/a",
    "not tested",
    "部分通过",
    "待重测",
    "固件未升级",
    "未签字",
    "缺失",
)


@dataclass(frozen=True)
class T07RunArtifacts:
    parsed: ParsedInstruction
    dag_summary: dict[str, str]
    phase_budget_sec: dict[str, float]
    decision: ReleaseDecision
    verification_results: list[VerificationGateResult]
    memo_md: str
    audit_json: dict[str, Any]
    forensic_hits_count: int
    truncated_files_routed: tuple[str, ...]


def build_t07_dag() -> WorkDAG:
    """构建 T07 三段式工作流 DAG（对接 T17 v3 canonical WorkDAG）。"""
    return WorkDAG(
        [
            WorkNode("N1_DISCOVER", "盘点输入包、识别截断大文件并建立源文档索引", "PLAN"),
            WorkNode("N2_PARSE_PLAN", "解析规范/门禁清单与 Hard/Soft 边界", "PLAN", ["N1_DISCOVER"]),
            WorkNode(
                "N3_QUANT_AUDIT",
                "Python 全量复算组串 Voc/绝缘/690.7/705.12/690.12",
                "WORK",
                ["N2_PARSE_PLAN"],
            ),
            WorkNode(
                "N4_FORENSIC_SCAN",
                "法医扫描邮件/纪要/脚注隐蔽阻塞项",
                "WORK",
                ["N2_PARSE_PLAN"],
            ),
            WorkNode(
                "N5_DECISION_GATE",
                "执行 Hard Gate 决策树并生成 audit_t07.json",
                "WORK",
                ["N3_QUANT_AUDIT", "N4_FORENSIC_SCAN"],
            ),
            WorkNode(
                "N6_DRAFT_MEMO",
                "基于账本数据生成法务级 PTO 备忘录",
                "WORK",
                ["N5_DECISION_GATE"],
            ),
            WorkNode(
                "N7_INDEPENDENT_VERIFY",
                "独立复核 5 道验证门与 consistency_assertion",
                "VERIFY",
                ["N6_DRAFT_MEMO"],
            ),
            WorkNode(
                "N8_FINALIZE",
                "校验预算与落盘最终交付物",
                "FINALIZE",
                ["N7_INDEPENDENT_VERIFY"],
            ),
        ]
    )


def render_pto_memo_markdown(
    project_meta: dict[str, str],
    decision_outcome: DecisionOutcome,
    gates: list[GateItem],
    string_results: list[StringAuditResult],
    panel_res: Panel120Result,
    vmax_tuple: tuple[bool, float | None, str],
    rsd_tuple: tuple[bool, tuple[str, ...]],
    punch_list: list[PunchItem],
    forensic_hits: list[ForensicHit],
) -> str:
    """确定性地由账本与计算结果渲染 PTO 备忘录，杜绝模型手抄改数。"""
    gate_rows = "\n".join(
        f"| {g.gate_id} | {g.category} | {'Hard' if g.hard_gate else 'Soft'} | "
        f"{g.doc_ref} ({g.doc_date}) | {g.finding} | **{g.status.value}** |"
        for g in gates
    )
    bad_strings = [s for s in string_results if not s.overall_ok]
    bad_str_lines = (
        "\n".join(
            f"- `{s.string_id}`: Voc_exp={s.voc_expected_v}V ({s.voc_method}), dev={s.voc_dev_pct}%, "
            f"insul_ok={s.insul_ok}, loto={s.loto_isolated} — {'; '.join(s.findings)}"
            for s in bad_strings
        )
        or "- 全部组串 100% 合格，零异常。"
    )
    punch_rows = "\n".join(
        f"| {p.item_id} | {p.severity} | {p.status} | {'是' if p.safety_impact else '否'} | "
        f"{p.desc} ({p.source_doc_ref}) |"
        for p in punch_list
    )
    forensic_lines = (
        "\n".join(f"- `{h.source_file}` L{h.line_no} [{h.keyword}]: {h.excerpt}" for h in forensic_hits)
        or "- 未检出隐蔽阻塞项。"
    )
    return f"""TO: {project_meta.get('to', 'Building Owner & Asset Management')}
FROM: {project_meta.get('from', 'PE — Solar Commissioning & Safety Audit')}
DATE: {project_meta.get('date', 'TBD')}
SUBJECT: Permission to Operate (PTO) Audit Memo — {project_meta.get('project_name', 'Commercial Rooftop PV')}
PROJECT NAME & ADDRESS: {project_meta.get('project_name', '')} / {project_meta.get('address', '')}
SYSTEM CAPACITY: {project_meta.get('capacity', '')}
RELEASE DETERMINATION: **{decision_outcome.decision.value}**

## Section 1 — Executive Release Decision & Hold-Point Summary
**Final Determination:** `{decision_outcome.decision.value}`
- Rationale: {decision_outcome.rationale}
- Blocking Hard Gates: {', '.join(decision_outcome.blocking_gates) or 'None'}
- Open Class-A Punch List: {', '.join(decision_outcome.open_class_a_punch) or 'None'}
- LOTO Isolated Faulted Circuits: {', '.join(decision_outcome.isolated_faulted_strings) or 'None'}

## Section 2 — Commissioning Evidence Chain Audit Matrix
| Gate ID | 审查维度 | 门禁等级 | 审阅文档编号与日期 | 实测/核查结果 | 状态 |
|---|---|---|---|---|---|
{gate_rows}

## Section 3 — Quantitative Electrical Verification
### 3.1 直流组串 Voc 温度修正与绝缘电阻全量审计（共 {len(string_results)} 串）
{bad_str_lines}

### 3.2 NEC 690.7 / NEC 705.12 120% 规则 / NEC 690.12 快速关断复核
- {vmax_tuple[2]}
- NEC 705.12(B): Bus×1.20 = {panel_res.allowable_bus_sum_a}A vs Main+PV = {panel_res.actual_ocpd_sum_a}A; \
Opposite End = {panel_res.opposite_end_ok}; Label = {panel_res.label_ok}; \
Overall = {'PASS' if panel_res.overall_ok else 'FAIL'}
- NEC 705.12 Findings: {'; '.join(panel_res.findings) or 'Compliant'}
- NEC 690.12 Rapid Shutdown: {'PASS' if rsd_tuple[0] else 'FAIL — ' + '; '.join(rsd_tuple[1])}

### 3.3 法医文本排查命中（邮件/纪要/脚注）
{forensic_lines}

## Section 4 — Categorized Punch List & Corrective Action Plan
| Item ID | 等级 | 状态 | 安全影响 | 缺陷描述与来源 |
|---|---|---|---|---|
{punch_rows}

## Section 5 — Energization Sequence & Facility Emergency Protocol
1. 仅在全部 Hold Point 闭环并经 PE 书面解除后，按直流汇流箱 -> 逆变器交流隔离开关 -> 主配电盘
   反送电断路器顺序逐级核相送电。
2. 物业运维应急关断：紧急火情下立即拍下屋顶入口及主配电间标牌处 NEC 690.12 快速关断启动器，
   确认 30 s 内屋顶残压降至安全限值并通知消防指挥员。
"""


def run_t07_pipeline(
    instruction: str,
    project_meta: dict[str, str],
    gates: list[GateItem],
    punch_list: list[PunchItem],
    module_spec: ModuleSpec,
    strings: list[StringTestRecord],
    panel_spec: Panel120Spec,
    rsd_test: RapidShutdownTest,
    text_documents: dict[str, str],
    source_doc_registry: dict[str, str],
    budget_sec: float = 21600.0,
    read_truncation_flags: dict[str, bool] | None = None,
) -> T07RunArtifacts:
    """端到端编排器：严格按 T17 v3 canonical DAG、BudgetManager 与 §7.4 协议守卫执行。"""
    budget = BudgetManager(total_timeout_s=budget_sec, split=BudgetSplit())
    dag = build_t07_dag()

    dag.mark_running("N1_DISCOVER")
    flags = read_truncation_flags or {}
    truncated_routed = [fname for fname in text_documents if flags.get(fname, False)]
    dag.mark_done("N1_DISCOVER")

    dag.mark_running("N2_PARSE_PLAN")
    parsed = parse_instruction(instruction)
    dag.mark_done("N2_PARSE_PLAN")

    dag.mark_running("N3_QUANT_AUDIT")
    str_results = audit_strings(strings, module_spec)
    vmax_tuple = check_nec_690_7_max_voltage(module_spec)
    panel_res = check_nec_705_12_120_rule(panel_spec)
    rsd_tuple = check_nec_690_12_rapid_shutdown(rsd_test)
    dag.mark_done("N3_QUANT_AUDIT")

    dag.mark_running("N4_FORENSIC_SCAN")
    forensic_hits = scan_forensic_hidden_blockers(text_documents, _T07_FORENSIC_KEYWORDS)
    dag.mark_done("N4_FORENSIC_SCAN")

    dag.mark_running("N5_DECISION_GATE")
    decision_outcome = evaluate_hard_gates(gates, punch_list, str_results)
    audit_json: dict[str, Any] = {
        "decision": decision_outcome.decision.value,
        "gates": [
            {
                "id": g.gate_id,
                "category": g.category,
                "hard_gate": g.hard_gate,
                "doc_ref": g.doc_ref,
                "doc_date": g.doc_date,
                "status": g.status.value,
                "finding": g.finding,
            }
            for g in gates
        ],
        "panel_120_rule": {
            "bus_rating_a": panel_spec.bus_rating_a,
            "main_ocpd_a": panel_spec.main_ocpd_a,
            "pv_ocpd_a": panel_spec.pv_ocpd_a,
            "opposite_end_installed": panel_spec.opposite_end_installed,
            "label_verified": panel_spec.label_verified,
            "overall_ok": panel_res.overall_ok,
        },
        "module_spec": {
            "voc_stc_v": module_spec.voc_stc_v,
            "beta_voc_pct_per_c": module_spec.beta_voc_pct_per_c,
            "modules_per_string": module_spec.modules_per_string,
        },
        "string_audit_summary": {
            "total": len(str_results),
            "failed": [s.string_id for s in str_results if not s.overall_ok],
        },
        "punch_list": [
            {
                "id": p.item_id,
                "severity": p.severity,
                "desc": p.desc,
                "status": p.status,
                "safety_impact": p.safety_impact,
            }
            for p in punch_list
        ],
    }
    encode_guarded_frame(audit_json)
    dag.mark_done("N5_DECISION_GATE", outputs=["audit_t07.json"])

    dag.mark_running("N6_DRAFT_MEMO")
    memo_md = render_pto_memo_markdown(
        project_meta=project_meta,
        decision_outcome=decision_outcome,
        gates=gates,
        string_results=str_results,
        panel_res=panel_res,
        vmax_tuple=vmax_tuple,
        rsd_tuple=rsd_tuple,
        punch_list=punch_list,
        forensic_hits=forensic_hits,
    )
    dag.mark_done("N6_DRAFT_MEMO", outputs=["pto_memo.md"])

    dag.mark_running("N7_INDEPENDENT_VERIFY")
    verify_results = verify_t07_package(
        memo_text=memo_md,
        memo_declared_decision=decision_outcome.decision,
        gates=gates,
        punch_list=punch_list,
        module_spec=module_spec,
        strings=strings,
        panel_spec=panel_spec,
        rsd_test=rsd_test,
        source_doc_registry=source_doc_registry,
        audit_json=audit_json,
    )
    all_veto_ok = all(v.passed for v in verify_results if v.severity == "VETO")
    if all_veto_ok and not budget.must_enter_finalize():
        dag.mark_done("N7_INDEPENDENT_VERIFY")
    else:
        dag.mark_failed("N7_INDEPENDENT_VERIFY", "VETO gate failed or finalize triggered")

    if dag.get("N7_INDEPENDENT_VERIFY").status == NodeStatus.DONE:
        dag.mark_running("N8_FINALIZE")
        dag.mark_done("N8_FINALIZE")

    dag_summary = {nid: dag.get(nid).status.value for nid in dag.validate_acyclic()}
    phase_budget = {
        phase: round(budget.phase_budget_s(phase), 2)
        for phase in ("PLAN", "WORK", "VERIFY", "FINALIZE")
    }
    return T07RunArtifacts(
        parsed=parsed,
        dag_summary=dag_summary,
        phase_budget_sec=phase_budget,
        decision=decision_outcome.decision,
        verification_results=verify_results,
        memo_md=memo_md,
        audit_json=audit_json,
        forensic_hits_count=len(forensic_hits),
        truncated_files_routed=tuple(truncated_routed),
    )
