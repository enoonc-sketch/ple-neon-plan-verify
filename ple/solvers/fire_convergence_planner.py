from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ple.engineering.fds_cfd_diagnostics import (
    build_unified_diff,
    estimate_ram_and_runtime,
    export_diag_schema,
    extract_meshes,
    map_ijk_to_xyz_and_neighbors,
    parse_crash_log_text,
    parse_fds_text,
    static_audit_six_causes,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)
from ple.quality.verifiers.fds_convergence_verifier import (
    VerificationReport,
    verify_fds_convergence_fix,
)


def build_t22_dag() -> WorkDAG:
    """构建 T22 三段式（Plan -> Execute -> Verify -> Finalize）canonical 依赖图。"""
    return WorkDAG(
        [
            WorkNode("parse_inputs", "解析任务书、.fds 与崩溃日志", "PLAN"),
            WorkNode("hotspot_audit", "热点 (M,I,J,K)->(x,y,z) 映射与六大根因审计", "PLAN", ["parse_inputs"]),
            WorkNode("design_patch", "生成最小侵入物理保真 Diff 与算力预算核算", "WORK", ["hotspot_audit"]),
            WorkNode("verify_gates", "执行 Verifier 四道门与一票否决检查", "VERIFY", ["design_patch"]),
            WorkNode("map_requirements", "执行 RequirementMapper 覆盖核验", "VERIFY", ["verify_gates"]),
            WorkNode("finalize_report", "签发完整排障报告与 cfd_diag_t22.json", "FINALIZE", ["map_requirements"]),
        ]
    )


def _section_predicate(artifact: str, pattern: str, label: str) -> Any:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        content = bundle.get(artifact)
        if not isinstance(content, str):
            return False, f"Missing target artifact '{artifact}'"
        ok = re.search(pattern, content, re.IGNORECASE | re.MULTILINE) is not None
        return ok, f"{label} present" if ok else f"{label} not found"

    return _check


def _json_path_predicate(artifact: str, dotted_path: str) -> Any:
    def _check(bundle: dict[str, Any]) -> tuple[bool, str]:
        raw = bundle.get(artifact)
        if not isinstance(raw, str):
            return False, f"Missing target artifact '{artifact}'"
        try:
            cur: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            return False, f"Invalid JSON: {exc}"
        for key in dotted_path.split("."):
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return False, f"Missing '{dotted_path}'"
        ok = cur not in (None, "", [], {})
        return ok, f"Found non-empty '{dotted_path}'" if ok else f"Empty '{dotted_path}'"

    return _check


def build_t22_requirement_mapper() -> RequirementMapper:
    """使用 T17 v3 canonical RequirementMapper 注册 T22 任务书 §9 与 §10 的 8 项强制交付物检查。"""
    mapper = RequirementMapper()
    specs = [
        ExecutableRequirement(
            req_id="R1",
            description="Section 1 执行摘要",
            target_artifact="report.md",
            locator="Section 1",
            mandatory=True,
            predicate=_section_predicate("report.md", r"^##\s+Section\s+1", "Section 1"),
        ),
        ExecutableRequirement(
            req_id="R2",
            description="Section 2 崩溃日志与热点映射",
            target_artifact="report.md",
            locator="Section 2",
            mandatory=True,
            predicate=_section_predicate("report.md", r"^##\s+Section\s+2", "Section 2"),
        ),
        ExecutableRequirement(
            req_id="R3",
            description="Section 3 六大根因审计矩阵",
            target_artifact="report.md",
            locator="Section 3",
            mandatory=True,
            predicate=_section_predicate("report.md", r"^##\s+Section\s+3", "Section 3"),
        ),
        ExecutableRequirement(
            req_id="R4",
            description="Section 4 最小侵入修复与 Diff",
            target_artifact="report.md",
            locator="Section 4",
            mandatory=True,
            predicate=_section_predicate("report.md", r"^##\s+Section\s+4", "Section 4"),
        ),
        ExecutableRequirement(
            req_id="R5",
            description="Section 5 算力预算与收敛守恒验证",
            target_artifact="report.md",
            locator="Section 5",
            mandatory=True,
            predicate=_section_predicate("report.md", r"^##\s+Section\s+5", "Section 5"),
        ),
        ExecutableRequirement(
            req_id="R6",
            description="cfd_diag_t22.json crash_info",
            target_artifact="cfd_diag_t22.json",
            locator="crash_info.ijk",
            mandatory=True,
            predicate=_json_path_predicate("cfd_diag_t22.json", "crash_info.ijk"),
        ),
        ExecutableRequirement(
            req_id="R7",
            description="cfd_diag_t22.json root_causes",
            target_artifact="cfd_diag_t22.json",
            locator="root_causes_detected",
            mandatory=True,
            predicate=_json_path_predicate("cfd_diag_t22.json", "root_causes_detected"),
        ),
        ExecutableRequirement(
            req_id="R8",
            description="可执行 Unified Diff",
            target_artifact="fix.diff",
            locator="hunk",
            mandatory=True,
            predicate=_section_predicate("fix.diff", r"^@@\s+-\d+", "Unified Diff hunk"),
        ),
    ]
    for spec in specs:
        mapper.register(spec)
    return mapper


@dataclass
class T22RunArtifact:
    parsed_instruction: ParsedInstruction
    diag_json: dict[str, Any]
    hotspot: dict[str, Any]
    unified_diff: str
    verification: VerificationReport
    requirement_results: list[VerificationResult]
    mandatory_failures: list[VerificationResult]
    dag_order: list[str]


def run_t22_pipeline_offline(
    *,
    instruction_text: str,
    original_fds_text: str,
    crash_log_text: str,
    patched_fds_text: str,
    report_markdown: str,
    t_end_s: float,
    total_timeout_sec: float = 21600.0,
    rerun_metrics: dict[str, float] | None = None,
) -> T22RunArtifact:
    """
    离线可测的端到端编排主干（使用 T17 v3 canonical 四模块驱动解析、DAG、预算、Verifier 与 RequirementMapper）。
    """
    budget = BudgetManager(total_timeout_s=total_timeout_sec, split=BudgetSplit())
    dag = build_t22_dag()
    dag_order = dag.validate_acyclic()

    # Step 1: PLAN — 解析输入
    dag.mark_running("parse_inputs")
    parsed_instr = parse_instruction(instruction_text)
    records = parse_fds_text(original_fds_text)
    meshes = extract_meshes(records)
    crash = parse_crash_log_text(crash_log_text, last_n=20)
    dag.mark_done("parse_inputs")

    # Step 2: PLAN — 热点映射与六大根因审计
    dag.mark_running("hotspot_audit")
    hotspot = map_ijk_to_xyz_and_neighbors(meshes, crash, records, radius=1.0)
    root_causes = static_audit_six_causes(records, meshes, crash, hotspot)
    diag_json = export_diag_schema(crash, meshes, root_causes)
    dag.mark_done("hotspot_audit")

    # Step 3: WORK — 生成 Diff 与算力预算核算
    if budget.must_enter_finalize():
        raise TimeoutError("Budget exhausted before WORK phase")
    dag.mark_running("design_patch")
    unified_diff = build_unified_diff(original_fds_text, patched_fds_text, filename="case.fds")
    _ = estimate_ram_and_runtime(extract_meshes(parse_fds_text(patched_fds_text)), t_end_s=t_end_s)
    dag.mark_done("design_patch")

    # Step 4: VERIFY — Verifier 各道门与一票否决检查
    dag.mark_running("verify_gates")
    verification = verify_fds_convergence_fix(
        original_fds_text=original_fds_text,
        patched_fds_text=patched_fds_text,
        crash_info=crash,
        hotspot=hotspot,
        unified_diff=unified_diff,
        t_end_s=t_end_s,
        rerun_metrics=rerun_metrics,
    )
    if verification.passed:
        dag.mark_done("verify_gates")
    else:
        failed_ids = [g.gate_id for g in verification.gates if not g.passed]
        dag.mark_failed("verify_gates", f"Verifier failed gates: {failed_ids}")

    # Step 5: VERIFY — RequirementMapper 覆盖核验
    mapper = build_t22_requirement_mapper()
    req_results = mapper.verify_all(
        {
            "report.md": report_markdown,
            "cfd_diag_t22.json": json.dumps(diag_json, ensure_ascii=False, indent=2),
            "fix.diff": unified_diff,
        }
    )
    failures = mapper.mandatory_failures(req_results)
    if verification.passed and not failures:
        dag.mark_done("map_requirements")
        dag.mark_done("finalize_report")

    return T22RunArtifact(
        parsed_instruction=parsed_instr,
        diag_json=diag_json,
        hotspot=hotspot,
        unified_diff=unified_diff,
        verification=verification,
        requirement_results=req_results,
        mandatory_failures=failures,
        dag_order=dag_order,
    )
