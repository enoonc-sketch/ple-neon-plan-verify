"""T08 Plan -> Execute -> Verify solver wired to T17 v3 canonical ple/ modules & P-01..P-08 guards."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from ple.engineering.t08_cpm_backfeed_scheduler import (
    AuthorityOverrideRecord,
    CPMResult,
    DependencyEdge,
    MoratoriumWindow,
    PhaseType,
    RelType,
    ScheduleTask,
    Unit,
    apply_authority_overrides,
    format_date_with_weekday,
    parse_iso_date,
    run_scenarios,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction
from ple.protocol.p01_p08_guards import read_full_file_guarded
from ple.quality.t08_backfeed_verifier import CoverageReport, verify_t08_submission


@dataclass
class T08SolveOutput:
    parsed: ParsedInstruction
    work_dag_order: list[str]
    budget_allocations: dict[str, float]
    override_audit: list[AuthorityOverrideRecord]
    scenarios: dict[str, CPMResult]
    reply_markdown: str
    verification: CoverageReport


def build_t08_work_dag() -> WorkDAG:
    """Construct deterministic T08 workflow DAG."""
    return WorkDAG(
        [
            WorkNode(
                node_id="W1_INGEST",
                title="全量读取协议/进度表/邮件并按时间戳排序",
                phase="PLAN",
                depends_on=[],
            ),
            WorkNode(
                node_id="W2_OVERRIDE",
                title="执行最新权威日期覆写并切割 Pre/Post-Backfeed",
                phase="PLAN",
                depends_on=["W1_INGEST"],
            ),
            WorkNode(
                node_id="W3_CPM_SOLVE",
                title="双日历引擎 CPM 正逆推与三情景/悬崖测算",
                phase="WORK",
                depends_on=["W2_OVERRIDE"],
            ),
            WorkNode(
                node_id="W4_DRAFT_REPLY",
                title="生成签发级回复函、里程碑倒排表与 Hold Points",
                phase="WORK",
                depends_on=["W3_CPM_SOLVE"],
            ),
            WorkNode(
                node_id="W5_VERIFY",
                title="独立双算复核与 RequirementMapper 一票否决门禁",
                phase="VERIFY",
                depends_on=["W4_DRAFT_REPLY"],
            ),
        ]
    )


async def ingest_paginated_document(
    read_fn: Callable[[str, int, int], Awaitable[dict[str, Any]]],
    path: str,
) -> str:
    """Use P-05 guard to read long email/contract files without truncation loss."""
    return await read_full_file_guarded(read_fn, path)


def render_formal_reply_memo(
    meta: dict[str, str],
    scenarios: dict[str, CPMResult],
    override_audit: Sequence[AuthorityOverrideRecord],
    tasks: Sequence[ScheduleTask],
    hold_points: dict[str, Sequence[str]],
    contract_clauses: Sequence[str],
    acceleration_notes: Sequence[str],
) -> str:
    """Render formal T08 correspondence memo using verified CPMResult values only."""
    base = scenarios["baseline"]
    accel = scenarios["accelerated"]
    p80 = scenarios["risk_adjusted_p80"]

    feasible = base.projected_backfeed_date <= base.requested_backfeed_date
    if feasible:
        determination = (
            f"we confirm the requested backfeed date of "
            f"{format_date_with_weekday(base.requested_backfeed_date)} is achievable."
        )
    else:
        determination = (
            f"the requested backfeed date of "
            f"{format_date_with_weekday(base.requested_backfeed_date)} "
            f"is NOT achievable under the latest authoritative schedule inputs. "
            f"The earliest realistic baseline backfeed date is "
            f"{format_date_with_weekday(base.projected_backfeed_date)} "
            f"(+{base.variance_vs_requested_cd} calendar days / "
            f"+{base.variance_vs_requested_bd} business days vs. request)."
        )

    lines: list[str] = [
        f"TO: {meta.get('to', 'Project Stakeholders / Interconnection Team')}",
        f"FROM: {meta.get('from', 'Lead Electrical & Interconnection Engineer (PE / PMP)')}",
        f"DATE: {base.status_date.isoformat()}",
        (
            "SUBJECT: Formal Backfeed / Initial Energization Date Determination — "
            f"{meta.get('project_name', 'Community Solar Facility')}"
        ),
        (
            "PROJECT NAME & INTERCONNECTION QUEUE ID: "
            f"{meta.get('project_name', 'N/A')} / {meta.get('queue_id', 'N/A')}"
        ),
        (
            "REFERENCE DOCUMENTS: "
            f"{meta.get('references', 'IA, CA, Latest EPC Schedule, Utility SOP, OEM Updates')}"
        ),
        "",
        "## Section 1 — Direct Response & Executive Determination",
        (
            f"Based on the latest verified project records as of "
            f"{format_date_with_weekday(base.status_date)}, {determination}"
        ),
    ]
    if base.moratorium_triggered:
        lines.append(
            f"Critically, raw Pre-Backfeed completion on "
            f"{format_date_with_weekday(base.raw_backfeed_date)} collides with the utility peak "
            f"outage moratorium, triggering a cliff-effect shift of "
            f"+{base.moratorium_delay_cd} calendar days to "
            f"{format_date_with_weekday(base.projected_backfeed_date)}."
        )
    if base.post_backfeed_cod is not None:
        lines.append(
            "Cascading Post-Backfeed commissioning (strictly excluded from Pre-Backfeed CPM) "
            f"places projected COD at {format_date_with_weekday(base.post_backfeed_cod)}."
        )

    if override_audit:
        lines.extend(
            [
                "",
                "### Authoritative Schedule Overrides Applied (Latest Timestamp Supersedes Baseline)",
            ]
        )
        for rec in override_audit:
            lines.append(
                f"- **{rec.task_id}.{rec.field_name}**: updated to `{rec.new_value}` "
                f"({rec.new_source}, {rec.new_timestamp}), superseding previous baseline "
                f"`{rec.old_value}` ({rec.old_source}, {rec.old_timestamp})."
            )

    lines.extend(
        [
            "",
            "## Section 2 — Critical Path & Milestone Schedule Table (Pre-Backfeed Only)",
            "| ID | Activity | Owner | Duration | Predecessors | ES | EF | Total Float (BD) | Critical | Source |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    task_pred_str = {
        t.id: (
            ", ".join(
                f"{e.pred_id}({e.rel_type}+{e.lag}{e.lag_unit})" if e.lag else e.pred_id
                for e in t.predecessors
            )
            or "—"
        )
        for t in tasks
    }
    for tid, res in base.node_results.items():
        crit_flag = "YES (CP)" if res.is_critical else ("Near-CP" if res.is_near_critical else "No")
        lines.append(
            f"| {res.task_id} | {res.name} | {res.owner} | {res.duration} {res.unit} | "
            f"{task_pred_str.get(tid, '—')} | {res.es.isoformat()} | {res.ef.isoformat()} | "
            f"{res.total_float_bd} BD | {crit_flag} | {res.source_ref} |"
        )

    accel_status = (
        "Moratorium hit"
        if accel.moratorium_triggered
        else f"Clear (Cliff margin: {accel.cliff_margin_bd} BD; Drop-Dead: {accel.drop_dead_date})"
    )
    base_status = (
        f"Moratorium cliff triggered (+{base.moratorium_delay_cd} CD)"
        if base.moratorium_triggered
        else "Clear"
    )
    p80_status = (
        "Includes P80 + post-moratorium queue buffer"
        if base.moratorium_triggered
        else "Includes P80 contingency"
    )
    near_cp_str = ", ".join(base.near_critical_nodes) if base.near_critical_nodes else "None"

    lines.extend(
        [
            "",
            "## Section 3 — Pre-Backfeed Hold Points & Party Responsibilities",
            "### Developer / EPC Hold Points",
            *[f"- {item}" for item in hold_points.get("epc", ())],
            "### Utility / AHJ / Third-Party Hold Points",
            *[f"- {item}" for item in hold_points.get("utility", ())],
            "",
            "## Section 4 — Scenario Analysis, Schedule Risks & Acceleration Options",
            "| Scenario | Target Backfeed Date | Variance vs. Request | Moratorium / Cliff Status |",
            "|---|---|---|---|",
            (
                "| Accelerated / Optimistic | "
                f"{format_date_with_weekday(accel.projected_backfeed_date)} | "
                f"{accel.variance_vs_requested_cd:+d} CD | {accel_status} |"
            ),
            (
                "| Baseline Realistic | "
                f"{format_date_with_weekday(base.projected_backfeed_date)} | "
                f"{base.variance_vs_requested_cd:+d} CD | {base_status} |"
            ),
            (
                "| Risk-Adjusted (P80) | "
                f"{format_date_with_weekday(p80.projected_backfeed_date)} | "
                f"{p80.variance_vs_requested_cd:+d} CD | {p80_status} |"
            ),
            "",
            f"**Near-Critical Path Watch (TF <= 10 BD)**: {near_cp_str}.",
            *[f"- {note}" for note in acceleration_notes],
            "",
            "## Section 5 — Assumptions & Contractual Qualifications",
            *[f"- {clause}" for clause in contract_clauses],
        ]
    )
    return "\n".join(lines)


def _parse_dependency_edge(raw: str | dict[str, Any]) -> DependencyEdge:
    if isinstance(raw, str):
        return DependencyEdge(pred_id=raw)
    return DependencyEdge(
        pred_id=str(raw["pred_id"]),
        rel_type=cast(RelType, str(raw.get("rel_type", "FS"))),
        lag=int(raw.get("lag", 0)),
        lag_unit=cast(Unit, str(raw.get("lag_unit", "BD"))),
    )


def solve_t08_pipeline(
    instruction: str,
    raw_schedule_payload: dict[str, Any],
    budget_seconds: float = 21600.0,
    budget_split: BudgetSplit | None = None,
) -> T08SolveOutput:
    """End-to-end deterministic T08 orchestration pipeline."""
    budget = BudgetManager(total_timeout_s=budget_seconds, split=budget_split)
    budget_allocations: dict[str, float] = {
        phase: round(budget.phase_budget_s(phase), 6)
        for phase in ("PLAN", "WORK", "VERIFY", "FINALIZE")
    }
    parsed = parse_instruction(instruction)
    dag = build_t08_work_dag()
    topo = dag.validate_acyclic()

    dag.mark_running("W1_INGEST")
    status_date = parse_iso_date(str(raw_schedule_payload["status_date"]))
    requested_bf = parse_iso_date(str(raw_schedule_payload["requested_backfeed_date"]))
    holidays = [parse_iso_date(str(h)) for h in raw_schedule_payload.get("holidays", [])]
    moratoriums = [
        MoratoriumWindow(
            start=parse_iso_date(str(m["start"])),
            end=parse_iso_date(str(m["end"])),
            reason=str(m.get("reason", "")),
        )
        for m in raw_schedule_payload.get("outage_moratorium", [])
    ]
    allowed_wd = [
        int(w) for w in raw_schedule_payload.get("allowed_energization_weekdays", [0, 1, 2, 3, 4])
    ]

    base_tasks: list[ScheduleTask] = []
    for item in raw_schedule_payload["tasks"]:
        preds = [_parse_dependency_edge(p) for p in item.get("predecessors", [])]
        base_tasks.append(
            ScheduleTask(
                id=str(item["id"]),
                name=str(item["name"]),
                owner=str(item["owner"]),
                phase=cast(PhaseType, str(item["phase"])),
                duration=int(item["duration"]),
                unit=cast(Literal["BD", "CD"], str(item["unit"])),
                predecessors=preds,
                fixed_finish=(
                    parse_iso_date(str(item["fixed_finish"])) if item.get("fixed_finish") else None
                ),
                fixed_start=(
                    parse_iso_date(str(item["fixed_start"])) if item.get("fixed_start") else None
                ),
                source_ref=str(item.get("source_ref", "")),
                source_timestamp=str(item.get("source_timestamp", "")),
                is_outage_notice=bool(item.get("is_outage_notice", False)),
                is_hold_point=bool(item.get("is_hold_point", False)),
            )
        )
    dag.mark_done("W1_INGEST")

    dag.mark_running("W2_OVERRIDE")
    resolved_tasks, audit_log = apply_authority_overrides(
        base_tasks, raw_schedule_payload.get("authority_updates", [])
    )
    dag.mark_done("W2_OVERRIDE")

    if not budget.can_start_work_item(estimated_s=20.0):
        raise RuntimeError("Budget exhausted or cancelled before CPM solve")
    dag.mark_running("W3_CPM_SOLVE")
    raw_crash = raw_schedule_payload.get("crash_overrides")
    crash_overrides: dict[str, int] | None = (
        {str(k): int(v) for k, v in raw_crash.items()} if isinstance(raw_crash, dict) else None
    )
    scenarios = run_scenarios(
        base_tasks=resolved_tasks,
        status_date=status_date,
        requested_backfeed_date=requested_bf,
        holidays=holidays,
        moratoriums=moratoriums,
        allowed_weekdays=allowed_wd,
        crash_overrides=crash_overrides,
        risk_buffer_bd=int(raw_schedule_payload.get("risk_buffer_bd", 10)),
        post_moratorium_queue_buffer_bd=int(
            raw_schedule_payload.get("post_moratorium_queue_buffer_bd", 5)
        ),
    )
    dag.mark_done("W3_CPM_SOLVE")

    dag.mark_running("W4_DRAFT_REPLY")
    reply_md = render_formal_reply_memo(
        meta=raw_schedule_payload.get("meta", {}),
        scenarios=scenarios,
        override_audit=audit_log,
        tasks=resolved_tasks,
        hold_points=raw_schedule_payload.get("hold_points", {}),
        contract_clauses=raw_schedule_payload.get("contract_clauses", []),
        acceleration_notes=raw_schedule_payload.get("acceleration_notes", []),
    )
    dag.mark_done("W4_DRAFT_REPLY")

    dag.mark_running("W5_VERIFY")
    verification = verify_t08_submission(
        {
            "tasks": resolved_tasks,
            "override_audit": audit_log,
            "scenarios": scenarios,
            "holidays": holidays,
            "moratoriums": moratoriums,
            "allowed_weekdays": allowed_wd,
            "status_date": status_date,
            "requested_backfeed_date": requested_bf,
            "reply_text": reply_md,
        }
    )
    if verification.is_gate_pass:
        dag.mark_done("W5_VERIFY")
    else:
        failed_ids = [r.req_id for r in verification.missing_mandatory]
        dag.mark_failed("W5_VERIFY", f"Failed gates: {failed_ids}")

    return T08SolveOutput(
        parsed=parsed,
        work_dag_order=topo,
        budget_allocations=budget_allocations,
        override_audit=audit_log,
        scenarios=scenarios,
        reply_markdown=reply_md,
        verification=verification,
    )
