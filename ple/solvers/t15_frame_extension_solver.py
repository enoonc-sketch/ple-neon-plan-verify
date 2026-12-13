from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ple.engineering.t15_construction_loads_checker import (
    check_crash_deck_impact,
    check_critical_lift,
    check_existing_roof_capacity,
    design_spreader_beam,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.t15_verifier import VerificationReport, run_t15_verification


@dataclass(frozen=True)
class SolverRunResult:
    task_id: str
    model_id: str
    parsed: ParsedInstruction
    dag_summary: dict[str, str]
    calc_summary: dict[str, Any]
    verification: VerificationReport
    repair_rounds: int
    final_status: str  # PASS / PARTIAL_BUDGET_EXIT / FAILED


def build_t15_work_dag() -> WorkDAG:
    """按 T15 五步三段式流程构建显式 DAG（接入 T17 v3 Canonical WorkDAG 接口）。"""
    nodes = [
        WorkNode("N1_DISCOVER", "解析既有图/加建图/运营约束并生成 method_pkg_t15.json", "PLAN"),
        WorkNode("N2_RISK_PHASING", "建立五维风险登记册与屋面流水段/开孔上限切分", "PLAN", ["N1_DISCOVER"]),
        WorkNode(
            "N3_LOAD_CALCS",
            "Python 施工荷载/垫梁/Crash Deck/关键吊装双算",
            "WORK",
            ["N2_RISK_PHASING"],
        ),
        WorkNode(
            "N4_METHOD_PKG",
            "编制 6 章节施工方法包、8 阶段流程、Hold Points 与五防专项",
            "WORK",
            ["N3_LOAD_CALCS"],
        ),
        WorkNode(
            "N5_VERIFY_AUDIT",
            "独立脚本复核 + 五道门禁与对抗审图",
            "VERIFY",
            ["N4_METHOD_PKG"],
            max_retries=0,
        ),
        WorkNode("N6_FINALIZE", "诚实终稿打包与交付物校验汇总", "FINALIZE", ["N5_VERIFY_AUDIT"]),
    ]
    return WorkDAG(nodes)


class T15FrameExtensionSolver:
    """面向 google-cloud/gemini-4-neon 的 T15 分阶段求解器（接入 T17 v3 Canonical 四模块）。"""

    def __init__(
        self,
        model_id: str = "google-cloud/gemini-4-neon",
        total_budget_s: float = 6 * 3600.0,
        max_repair_rounds: int = 2,
    ) -> None:
        self.model_id = model_id
        self.max_repair_rounds = max_repair_rounds
        self.budget = BudgetManager(total_timeout_s=total_budget_s, split=BudgetSplit())

    def run(
        self,
        instruction_text: str,
        pkg_input: dict[str, Any],
        calc_inputs: dict[str, Any],
        draft_generator: Callable[[dict[str, Any], dict[str, Any], tuple[str, ...]], dict[str, Any]],
    ) -> SolverRunResult:
        parsed = parse_instruction(instruction_text)
        dag = build_t15_work_dag()

        dag.mark_running("N1_DISCOVER")
        dag.mark_done("N1_DISCOVER", ["method_pkg_t15.json"])
        dag.mark_running("N2_RISK_PHASING")
        dag.mark_done("N2_RISK_PHASING", ["risk_register.json"])

        dag.mark_running("N3_LOAD_CALCS")
        calc_summary: dict[str, Any] = {
            "roof": check_existing_roof_capacity(**calc_inputs["roof"]),
            "spreader": design_spreader_beam(**calc_inputs["spreader"]),
            "crash_deck_impact": check_crash_deck_impact(**calc_inputs["crash_deck_impact"]),
            "critical_lift": check_critical_lift(**calc_inputs["critical_lift"]),
        }
        dag.mark_done("N3_LOAD_CALCS", ["calc_results.json"])

        repair_rounds = 0
        repair_hints: tuple[str, ...] = ()
        verification: VerificationReport | None = None
        current_draft_node = "N4_METHOD_PKG"

        while True:
            if self.budget.must_enter_finalize():
                break

            dag.mark_running(current_draft_node)
            deliverable_bundle = draft_generator(pkg_input, calc_summary, repair_hints)
            dag.mark_done(current_draft_node, ["method_package.md", "controls.json", "schedule.json"])

            dag.mark_running("N5_VERIFY_AUDIT")
            verification = run_t15_verification(pkg_input, calc_inputs, deliverable_bundle)
            if verification.overall_passed:
                dag.mark_done("N5_VERIFY_AUDIT", ["verification_report.json"])
                break

            dag.mark_failed("N5_VERIFY_AUDIT", "; ".join(verification.repair_hints))
            if not self.budget.can_start_verify() or repair_rounds >= self.max_repair_rounds:
                break

            repair_rounds += 1
            repair_hints = verification.repair_hints
            repair_node_id = f"N4_REPAIR_{repair_rounds}"
            dag.inject_repair(
                WorkNode(
                    node_id=repair_node_id,
                    title=f"第 {repair_rounds} 轮门禁缺陷修复",
                    phase="REPAIR",
                    depends_on=[current_draft_node],
                ),
                target_verify_node_id="N5_VERIFY_AUDIT",
            )
            current_draft_node = repair_node_id

        assert verification is not None
        if verification.overall_passed and not self.budget.must_enter_finalize():
            dag.mark_running("N6_FINALIZE")
            dag.mark_done("N6_FINALIZE", ["final_handoff.md"])
            final_status = "PASS"
        elif self.budget.must_enter_finalize():
            final_status = "PARTIAL_BUDGET_EXIT"
        else:
            final_status = "FAILED"

        dag_summary = {nid: dag.get(nid).status.value for nid in dag.validate_acyclic()}
        return SolverRunResult(
            task_id="frame-extension-method",
            model_id=self.model_id,
            parsed=parsed,
            dag_summary=dag_summary,
            calc_summary=calc_summary,
            verification=verification,
            repair_rounds=repair_rounds,
            final_status=final_status,
        )
