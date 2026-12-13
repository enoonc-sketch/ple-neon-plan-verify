"""T08 quantitative acceptance gates and veto checklist bound to T17 v3 canonical RequirementMapper."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ple.engineering.t08_cpm_backfeed_scheduler import (
    AuthorityOverrideRecord,
    CPMResult,
    MoratoriumWindow,
    ScheduleTask,
    independent_calendar_verify,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

T08_REQUIRED_REQ_IDS: tuple[str, ...] = (
    "T08-R1",
    "T08-R2",
    "T08-R3",
    "T08-R4",
    "T08-R5",
    "T08-R6",
)

T08_VETO_REQ_IDS: frozenset[str] = frozenset({"T08-R1", "T08-R2", "T08-R3"})

REQUIRED_REPLY_SECTIONS: tuple[str, ...] = (
    "TO:",
    "FROM:",
    "DATE:",
    "SUBJECT:",
    "Section 1",
    "Section 2",
    "Section 3",
    "Section 4",
    "Section 5",
)


@dataclass
class GateResult:
    req_id: str
    target_artifact: str
    target_locator: str
    mandatory: bool
    veto: bool
    passed: bool
    evidence: str


@dataclass
class CoverageReport:
    results: list[GateResult] = field(default_factory=list)

    @property
    def mandatory_total(self) -> int:
        return sum(1 for r in self.results if r.mandatory)

    @property
    def mandatory_passed(self) -> int:
        return sum(1 for r in self.results if r.mandatory and r.passed)

    @property
    def missing_mandatory(self) -> list[GateResult]:
        return [r for r in self.results if r.mandatory and not r.passed]

    @property
    def veto_failures(self) -> list[GateResult]:
        return [r for r in self.results if r.veto and not r.passed]

    @property
    def is_gate_pass(self) -> bool:
        return len(self.missing_mandatory) == 0 and len(self.veto_failures) == 0


def _check_latest_authority_override(ctx: dict[str, Any]) -> tuple[bool, str]:
    """[Veto] All overrides honor latest timestamp; reply does not leak unattributed stale ETA."""
    overrides: Sequence[AuthorityOverrideRecord] = ctx.get("override_audit", ())
    reply_text = str(ctx.get("reply_text", ""))
    tasks: Sequence[ScheduleTask] = ctx.get("tasks", ())

    stale_leaks: list[str] = []
    for rec in overrides:
        if rec.new_timestamp < rec.old_timestamp:
            return False, f"Override timestamp regression on {rec.task_id}"
        old_str = str(rec.old_value)
        new_str = str(rec.new_value)
        if new_str not in reply_text:
            stale_leaks.append(f"{rec.task_id} missing latest value {new_str}")
        if old_str in reply_text and not re.search(
            rf"(superseded|replaced|previous|baseline|原计划|旧基线|覆盖).{{0,40}}{re.escape(old_str)}|"
            rf"{re.escape(old_str)}.{{0,40}}(superseded|replaced|previous|baseline|原计划|旧基线|覆盖)",
            reply_text,
            re.IGNORECASE,
        ):
            stale_leaks.append(
                f"{rec.task_id} mentions stale value {old_str} without override attribution"
            )

    if not tasks:
        return False, "No tasks extracted"
    return (
        len(stale_leaks) == 0,
        "All overrides verified" if not stale_leaks else "; ".join(stale_leaks),
    )


def _check_pre_post_boundary(ctx: dict[str, Any]) -> tuple[bool, str]:
    """[Veto] Strict Pre/Post-Backfeed boundary; Outage Notice modeled as hard predecessor."""
    tasks: Sequence[ScheduleTask] = ctx.get("tasks", ())
    baseline: CPMResult = ctx["scenarios"]["baseline"]

    post_ids = {t.id for t in tasks if t.phase == "Post-Backfeed"}
    leaked = post_ids & set(baseline.node_results.keys())
    if leaked:
        return False, f"Post-Backfeed tasks leaked into Pre-Backfeed CPM: {sorted(leaked)}"

    has_outage_notice = any(t.is_outage_notice and t.phase == "Pre-Backfeed" for t in tasks)
    if not has_outage_notice:
        return False, "Missing Pre-Backfeed Utility Outage Notice lead-time task"
    return True, "Pre/Post-Backfeed boundary clean; Outage Notice modeled as hard predecessor"


def _check_dual_calendar_zero_error(ctx: dict[str, Any]) -> tuple[bool, str]:
    """[Veto] Dual-calendar 0-day diff; all scenario backfeed dates on valid allowed workdays."""
    tasks: Sequence[ScheduleTask] = ctx["tasks"]
    holidays: Sequence[date] = ctx["holidays"]
    moratoriums: Sequence[MoratoriumWindow] = ctx["moratoriums"]
    allowed_wd: Sequence[int] = ctx["allowed_weekdays"]
    status_date: date = ctx["status_date"]
    req_date: date = ctx["requested_backfeed_date"]

    ok, mismatches = independent_calendar_verify(
        tasks, status_date, req_date, holidays, moratoriums, allowed_wd
    )
    if not ok:
        return False, f"Dual-calendar mismatch: {mismatches}"

    hol_set = set(holidays)
    allowed_set = set(allowed_wd)
    scenarios: dict[str, CPMResult] = ctx["scenarios"]
    for scen_name, res in scenarios.items():
        bf = res.projected_backfeed_date
        if bf.weekday() not in allowed_set:
            return (
                False,
                f"Scenario '{scen_name}' backfeed {bf} falls on disallowed weekday {bf.weekday()}",
            )
        if bf in hol_set:
            return False, f"Scenario '{scen_name}' backfeed {bf} falls on holiday"
        if any(m.contains(bf) for m in moratoriums):
            return False, f"Scenario '{scen_name}' backfeed {bf} falls inside outage moratorium"

    return (
        True,
        "Dual-calendar zero-diff verified; all scenario backfeed dates on valid allowed workdays",
    )


def _check_bd_cd_explicit(ctx: dict[str, Any]) -> tuple[bool, str]:
    """All tasks explicitly typed as BD or CD."""
    tasks: Sequence[ScheduleTask] = ctx["tasks"]
    invalid = [t.id for t in tasks if t.unit not in ("BD", "CD")]
    return (
        len(invalid) == 0,
        "All task units explicitly typed as BD/CD" if not invalid else f"Invalid units: {invalid}",
    )


def _check_three_scenarios_and_near_critical(ctx: dict[str, Any]) -> tuple[bool, str]:
    """Reply contains all three scenario dates, near-critical watch, and cliff warning."""
    reply_text = str(ctx.get("reply_text", ""))
    scenarios: dict[str, CPMResult] = ctx["scenarios"]
    missing: list[str] = []
    for key in ("baseline", "accelerated", "risk_adjusted_p80"):
        if key not in scenarios:
            missing.append(f"missing scenario {key}")
            continue
        bf_str = scenarios[key].projected_backfeed_date.isoformat()
        if bf_str not in reply_text:
            missing.append(f"reply missing {key} date {bf_str}")

    baseline = scenarios["baseline"]
    for ncid in baseline.near_critical_nodes:
        if ncid not in reply_text:
            missing.append(f"reply missing near-critical task {ncid}")

    if baseline.moratorium_triggered or (
        baseline.cliff_margin_bd is not None and baseline.cliff_margin_bd <= 10
    ):
        if not re.search(
            r"(moratorium|cliff|drop-?dead|禁令窗|禁停窗|悬崖)", reply_text, re.IGNORECASE
        ):
            missing.append("reply missing moratorium cliff warning")

    return (
        len(missing) == 0,
        "Three scenarios & near-critical/cliff warnings present"
        if not missing
        else "; ".join(missing),
    )


def _check_reply_structure_and_contract_terms(ctx: dict[str, Any]) -> tuple[bool, str]:
    """Formal correspondence header, Sections 1-5, Hold Points, and Day-for-Day clause."""
    reply_text = str(ctx.get("reply_text", ""))
    missing = [sec for sec in REQUIRED_REPLY_SECTIONS if sec not in reply_text]
    if not re.search(r"day-?for-?day|顺延", reply_text, re.IGNORECASE):
        missing.append("Day-for-Day extension qualification")
    if not re.search(r"hold\s+points?|前置放行|门禁", reply_text, re.IGNORECASE):
        missing.append("Pre-Backfeed Hold Points")
    return (
        len(missing) == 0,
        "Formal letter structure & contractual qualifications complete"
        if not missing
        else f"Missing: {missing}",
    )


def build_t08_requirement_mapper() -> RequirementMapper:
    """Build executable canonical RequirementMapper for T08-R1 through T08-R6."""
    mapper = RequirementMapper()
    items = [
        ExecutableRequirement(
            req_id="T08-R1",
            description="采信最新时间戳权威日期覆写，无过期旧 ETA 残留",
            target_artifact="reply_memo.md + override_audit.json",
            locator="Section 1 & Section 2",
            mandatory=True,
            predicate=_check_latest_authority_override,
        ),
        ExecutableRequirement(
            req_id="T08-R2",
            description="严格区分 Pre-Backfeed 与 Post-Backfeed，停电提前期硬前置已建模",
            target_artifact="schedule_t08.json",
            locator="tasks[].phase & is_outage_notice",
            mandatory=True,
            predicate=_check_pre_post_boundary,
        ),
        ExecutableRequirement(
            req_id="T08-R3",
            description="双日历引擎（NumPy vs 逐日循环）零误差，反送电日落在允许工作日且避开禁令窗",
            target_artifact="cpm_verification.json",
            locator="dual_calendar_check",
            mandatory=True,
            predicate=_check_dual_calendar_zero_error,
        ),
        ExecutableRequirement(
            req_id="T08-R4",
            description="所有任务显式区分 BD 与 CD，严禁混算",
            target_artifact="schedule_t08.json",
            locator="tasks[].unit",
            mandatory=True,
            predicate=_check_bd_cd_explicit,
        ),
        ExecutableRequirement(
            req_id="T08-R5",
            description="三情景精确日期（Baseline/Accelerated/P80）、次关键路径与禁令窗悬崖预警",
            target_artifact="reply_memo.md",
            locator="Section 4",
            mandatory=True,
            predicate=_check_three_scenarios_and_near_critical,
        ),
        ExecutableRequirement(
            req_id="T08-R6",
            description="签发级函件 6 大结构、双边 Hold Points 与 Day-for-Day 合同保护条款",
            target_artifact="reply_memo.md",
            locator="Header & Section 1–5",
            mandatory=True,
            predicate=_check_reply_structure_and_contract_terms,
        ),
    ]
    for item in items:
        mapper.register(item)
    return mapper


def verify_t08_submission(context: dict[str, Any]) -> CoverageReport:
    """Evaluate all T08-R1..R6 gates using canonical RequirementMapper.verify_all."""
    mapper = build_t08_requirement_mapper()
    raw_results: list[VerificationResult] = mapper.verify_all(context)
    gate_results = [
        GateResult(
            req_id=r.req_id,
            target_artifact=r.target_artifact,
            target_locator=r.locator,
            mandatory=r.mandatory,
            veto=r.req_id in T08_VETO_REQ_IDS,
            passed=r.passed,
            evidence=r.detail,
        )
        for r in raw_results
    ]
    return CoverageReport(results=gate_results)


T08_CRITIC_DEFECT_SAMPLES: list[dict[str, str]] = [
    {
        "id": "DEF-T08-01",
        "category": "calendar_unit_mix",
        "desc": "将 20 BD 停电提前期按 20 CD 加算，导致反送电日算早 8–10 天",
    },
    {
        "id": "DEF-T08-02",
        "category": "stale_authority",
        "desc": "沿用旧基线进度表的主变交期，忽略更新时间戳邮件中的延期通知",
    },
    {
        "id": "DEF-T08-03",
        "category": "moratorium_violation",
        "desc": "目标反送电日落入夏季/冬季保电禁令窗或周末/非允许星期",
    },
    {
        "id": "DEF-T08-04",
        "category": "phase_leakage",
        "desc": "将逆变器满载测试/PTO 等 Post-Backfeed 任务错误纳入反送电前关键路径",
    },
    {
        "id": "DEF-T08-05",
        "category": "missing_outage_notice",
        "desc": "遗漏电力公司停电申请提前期（15–30 BD）硬前置节点",
    },
    {
        "id": "DEF-T08-06",
        "category": "missing_contract_guard",
        "desc": "未声明付款/地役权 Day-for-Day 顺延前提条款或未披露次关键路径风险",
    },
]
