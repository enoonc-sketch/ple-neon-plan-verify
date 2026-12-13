"""T08 Community Solar Backfeed CPM scheduler & dual-calendar verifier.

- Zero hardcoded task answers: driven strictly by workspace schedule payloads.
- Explicit BD vs CD separation enforced on every task and dependency edge.
- Independent dual-calendar verification: NumPy busday_offset vs pure-Python loop (0-day diff).
- Strict Pre-Backfeed vs Post-Backfeed separation (Post-Backfeed feeds COD cascade only).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

import numpy as np

from ple.planner.dag import WorkDAG, WorkNode

Unit = Literal["BD", "CD"]
RelType = Literal["FS", "SS", "FF"]
PhaseType = Literal["Pre-Backfeed", "Post-Backfeed"]

WEEKDAY_NAMES: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def parse_iso_date(val: str) -> date:
    return date.fromisoformat(val.strip())


def format_date_with_weekday(d: date) -> str:
    return f"{d.isoformat()} ({WEEKDAY_NAMES[d.weekday()]})"


@dataclass(frozen=True)
class MoratoriumWindow:
    start: date
    end: date
    reason: str = ""

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


@dataclass(frozen=True)
class DependencyEdge:
    pred_id: str
    rel_type: RelType = "FS"
    lag: int = 0
    lag_unit: Unit = "BD"

    def __post_init__(self) -> None:
        if self.lag_unit not in ("BD", "CD"):
            raise ValueError(f"Edge to {self.pred_id}: invalid lag_unit '{self.lag_unit}'")


@dataclass
class AuthorityOverrideRecord:
    task_id: str
    field_name: str
    old_value: object
    old_source: str
    old_timestamp: str
    new_value: object
    new_source: str
    new_timestamp: str


@dataclass
class ScheduleTask:
    id: str
    name: str
    owner: str
    phase: PhaseType
    duration: int
    unit: Unit
    predecessors: list[DependencyEdge] = field(default_factory=list)
    fixed_finish: date | None = None
    fixed_start: date | None = None
    source_ref: str = ""
    source_timestamp: str = ""
    is_outage_notice: bool = False
    is_hold_point: bool = False

    def __post_init__(self) -> None:
        if self.unit not in ("BD", "CD"):
            raise ValueError(f"Task {self.id}: invalid unit '{self.unit}', must be 'BD' or 'CD'")
        if self.phase not in ("Pre-Backfeed", "Post-Backfeed"):
            raise ValueError(f"Task {self.id}: invalid phase '{self.phase}'")
        if self.duration < 0:
            raise ValueError(f"Task {self.id}: negative duration {self.duration}")


@dataclass
class CPMNodeResult:
    task_id: str
    name: str
    owner: str
    duration: int
    unit: Unit
    es: date
    ef: date
    ls: date
    lf: date
    total_float_bd: int
    free_float_bd: int
    is_critical: bool
    is_near_critical: bool
    source_ref: str


@dataclass
class CPMResult:
    status_date: date
    requested_backfeed_date: date
    raw_backfeed_date: date
    projected_backfeed_date: date
    moratorium_triggered: bool
    moratorium_delay_cd: int
    variance_vs_requested_cd: int
    variance_vs_requested_bd: int
    node_results: dict[str, CPMNodeResult]
    critical_paths: list[list[str]]
    near_critical_nodes: list[str]
    post_backfeed_cod: date | None
    cliff_margin_bd: int | None
    drop_dead_date: date | None


class PrimaryNumpyCalendar:
    """Primary calendar engine backed by numpy.busdaycalendar / busday_offset / busday_count."""

    def __init__(self, holidays: Iterable[date]) -> None:
        self.holidays: set[date] = set(holidays)
        hol_arr = np.array([h.isoformat() for h in sorted(self.holidays)], dtype="datetime64[D]")
        self._cal = np.busdaycalendar(weekmask="1111100", holidays=hol_arr)

    def add_duration(self, start: date, delta: int, unit: Unit) -> date:
        if unit == "CD":
            return start + timedelta(days=delta)
        if unit != "BD":
            raise ValueError(f"Unsupported unit: {unit}")
        base = np.datetime64(start.isoformat(), "D")
        roll: Literal["forward", "backward"] = "forward" if delta >= 0 else "backward"
        shifted = np.busday_offset(base, delta, roll=roll, busdaycal=self._cal)
        return date.fromisoformat(str(shifted))

    def business_days_between(self, d1: date, d2: date) -> int:
        a = np.datetime64(d1.isoformat(), "D")
        b = np.datetime64(d2.isoformat(), "D")
        return int(np.busday_count(a, b, busdaycal=self._cal))

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays


class IndependentLoopCalendar:
    """Independent verification calendar engine using pure-Python day-by-day iteration."""

    def __init__(self, holidays: Iterable[date]) -> None:
        self.holidays: set[date] = set(holidays)

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def add_duration(self, start: date, delta: int, unit: Unit) -> date:
        if unit == "CD":
            return start + timedelta(days=delta)
        if unit != "BD":
            raise ValueError(f"Unsupported unit: {unit}")
        cur = start
        if delta == 0:
            while not self.is_business_day(cur):
                cur += timedelta(days=1)
            return cur

        step = 1 if delta > 0 else -1
        while not self.is_business_day(cur):
            cur += timedelta(days=step)
        remaining = abs(delta)
        while remaining > 0:
            cur += timedelta(days=step)
            if self.is_business_day(cur):
                remaining -= 1
        return cur

    def business_days_between(self, d1: date, d2: date) -> int:
        if d1 == d2:
            return 0
        sign = 1 if d2 > d1 else -1
        lo, hi = (d1, d2) if d2 > d1 else (d2, d1)
        count = 0
        cur = lo
        while cur < hi:
            if self.is_business_day(cur):
                count += 1
            cur += timedelta(days=1)
        return sign * count


CalendarEngine = PrimaryNumpyCalendar | IndependentLoopCalendar


def apply_authority_overrides(
    base_tasks: Sequence[ScheduleTask],
    updates: Sequence[dict[str, object]],
) -> tuple[list[ScheduleTask], list[AuthorityOverrideRecord]]:
    """Apply authoritative updates ordered by source_timestamp ascending with full audit log."""
    task_map: dict[str, ScheduleTask] = {t.id: t for t in base_tasks}
    sorted_updates = sorted(updates, key=lambda u: str(u.get("source_timestamp", "")))
    audit_log: list[AuthorityOverrideRecord] = []

    for upd in sorted_updates:
        tid = str(upd["task_id"])
        if tid not in task_map:
            continue
        task = task_map[tid]
        new_ts = str(upd.get("source_timestamp", ""))
        new_src = str(upd.get("source_ref", ""))
        if task.source_timestamp and new_ts < task.source_timestamp:
            continue

        for fld in ("fixed_finish", "fixed_start", "duration", "unit"):
            if fld in upd and upd[fld] is not None:
                raw_val = upd[fld]
                new_val: object = (
                    parse_iso_date(str(raw_val))
                    if fld in ("fixed_finish", "fixed_start")
                    else raw_val
                )
                old_val: object = getattr(task, fld)
                if new_val != old_val:
                    audit_log.append(
                        AuthorityOverrideRecord(
                            task_id=tid,
                            field_name=fld,
                            old_value=old_val.isoformat() if isinstance(old_val, date) else old_val,
                            old_source=task.source_ref,
                            old_timestamp=task.source_timestamp,
                            new_value=new_val.isoformat() if isinstance(new_val, date) else new_val,
                            new_source=new_src,
                            new_timestamp=new_ts,
                        )
                    )
                    setattr(task, fld, new_val)
        if new_ts:
            task.source_timestamp = new_ts
        if new_src:
            task.source_ref = new_src

    return list(task_map.values()), audit_log


def project_to_valid_energization_day(
    raw_date: date,
    holidays: set[date],
    moratoriums: Sequence[MoratoriumWindow],
    allowed_weekdays: Sequence[int] = (0, 1, 2, 3, 4),
) -> tuple[date, bool]:
    """Projection operator P_M(d): skip weekends, holidays, disallowed weekdays & moratoriums."""
    allowed = set(allowed_weekdays)
    if not allowed or any(w < 0 or w > 6 for w in allowed):
        raise ValueError(f"Invalid allowed_weekdays: {allowed_weekdays}")

    cur = raw_date
    hit_moratorium = False
    for _ in range(730):
        in_mor = False
        for window in moratoriums:
            if window.contains(cur):
                hit_moratorium = True
                in_mor = True
                cur = window.end + timedelta(days=1)
                break
        if in_mor:
            continue
        if cur.weekday() not in allowed or cur in holidays:
            cur += timedelta(days=1)
            continue
        return cur, hit_moratorium
    raise RuntimeError(f"Cannot project valid energization day within 2 years of {raw_date}")


def compute_moratorium_cliff(
    raw_bf_date: date,
    holidays: set[date],
    moratoriums: Sequence[MoratoriumWindow],
    allowed_weekdays: Sequence[int],
    cal: CalendarEngine,
) -> tuple[int | None, date | None]:
    """Compute business-day cliff margin and drop-dead date before next moratorium."""
    upcoming = sorted([m for m in moratoriums if m.end >= raw_bf_date], key=lambda m: m.start)
    if not upcoming:
        return None, None
    nxt = upcoming[0]
    if nxt.contains(raw_bf_date):
        return 0, None
    allowed_set = set(allowed_weekdays)
    cur = nxt.start - timedelta(days=1)
    while cur >= raw_bf_date:
        if cur.weekday() in allowed_set and cur not in holidays:
            margin_bd = cal.business_days_between(raw_bf_date, cur)
            return margin_bd, cur
        cur -= timedelta(days=1)
    return 0, None


def solve_cpm_dag(
    tasks: Sequence[ScheduleTask],
    status_date: date,
    requested_backfeed_date: date,
    holidays: Iterable[date],
    moratoriums: Sequence[MoratoriumWindow],
    allowed_weekdays: Sequence[int] = (0, 1, 2, 3, 4),
    near_critical_threshold_bd: int = 10,
    calendar_engine: CalendarEngine | None = None,
) -> CPMResult:
    """Solve forward/backward CPM on Pre-Backfeed tasks and cascade Post-Backfeed COD."""
    hol_set = set(holidays)
    cal: CalendarEngine = calendar_engine or PrimaryNumpyCalendar(hol_set)

    pre_tasks = {t.id: t for t in tasks if t.phase == "Pre-Backfeed"}
    post_tasks = {t.id: t for t in tasks if t.phase == "Post-Backfeed"}

    dag = WorkDAG(
        WorkNode(
            node_id=t.id,
            title=t.name,
            phase="WORK",
            depends_on=[e.pred_id for e in t.predecessors if e.pred_id in pre_tasks],
        )
        for t in pre_tasks.values()
    )
    topo_order = dag.validate_acyclic()

    es_map: dict[str, date] = {}
    ef_map: dict[str, date] = {}
    for tid in topo_order:
        t = pre_tasks[tid]
        earliest_start = status_date
        earliest_finish_constraint: date | None = None

        for edge in t.predecessors:
            if edge.pred_id not in pre_tasks:
                continue
            if edge.rel_type == "FS":
                cand = cal.add_duration(ef_map[edge.pred_id], edge.lag, edge.lag_unit)
                earliest_start = max(earliest_start, cand)
            elif edge.rel_type == "SS":
                cand = cal.add_duration(es_map[edge.pred_id], edge.lag, edge.lag_unit)
                earliest_start = max(earliest_start, cand)
            elif edge.rel_type == "FF":
                cand_f = cal.add_duration(ef_map[edge.pred_id], edge.lag, edge.lag_unit)
                earliest_finish_constraint = (
                    cand_f
                    if earliest_finish_constraint is None
                    else max(earliest_finish_constraint, cand_f)
                )

        if t.fixed_start is not None:
            earliest_start = max(earliest_start, t.fixed_start)

        if t.fixed_finish is not None:
            ef = t.fixed_finish
            es = cal.add_duration(ef, -t.duration, t.unit) if t.duration > 0 else ef
        else:
            es = earliest_start
            ef = cal.add_duration(es, t.duration, t.unit)
            if earliest_finish_constraint is not None and ef < earliest_finish_constraint:
                ef = earliest_finish_constraint
                es = cal.add_duration(ef, -t.duration, t.unit)

        es_map[tid] = es
        ef_map[tid] = ef

    raw_bf_date = max(ef_map.values()) if ef_map else status_date
    proj_bf_date, mor_hit = project_to_valid_energization_day(
        raw_bf_date, hol_set, moratoriums, allowed_weekdays
    )

    succs: dict[str, list[tuple[str, DependencyEdge]]] = {tid: [] for tid in pre_tasks}
    for tid, t in pre_tasks.items():
        for edge in t.predecessors:
            if edge.pred_id in pre_tasks:
                succs[edge.pred_id].append((tid, edge))

    ls_map: dict[str, date] = {}
    lf_map: dict[str, date] = {}
    for tid in reversed(topo_order):
        t = pre_tasks[tid]
        if not succs[tid]:
            lf = raw_bf_date
        else:
            lf_cands: list[date] = []
            for s_id, edge in succs[tid]:
                if edge.rel_type == "FS":
                    lf_cands.append(cal.add_duration(ls_map[s_id], -edge.lag, edge.lag_unit))
                elif edge.rel_type == "FF":
                    lf_cands.append(cal.add_duration(lf_map[s_id], -edge.lag, edge.lag_unit))
                elif edge.rel_type == "SS":
                    ls_bound = cal.add_duration(ls_map[s_id], -edge.lag, edge.lag_unit)
                    lf_cands.append(cal.add_duration(ls_bound, t.duration, t.unit))
            lf = min(lf_cands)

        ls = cal.add_duration(lf, -t.duration, t.unit) if t.duration > 0 else lf
        lf_map[tid] = lf
        ls_map[tid] = ls

    node_results: dict[str, CPMNodeResult] = {}
    for tid in topo_order:
        t = pre_tasks[tid]
        tf_bd = cal.business_days_between(ef_map[tid], lf_map[tid])
        if not succs[tid]:
            ff_bd = cal.business_days_between(ef_map[tid], raw_bf_date)
        else:
            ff_cands = [
                cal.business_days_between(
                    cal.add_duration(ef_map[tid], edge.lag, edge.lag_unit), es_map[s_id]
                )
                for s_id, edge in succs[tid]
                if edge.rel_type == "FS"
            ]
            ff_bd = min(ff_cands) if ff_cands else tf_bd

        is_crit = tf_bd == 0
        is_near = (not is_crit) and (0 < tf_bd <= near_critical_threshold_bd)
        node_results[tid] = CPMNodeResult(
            task_id=tid,
            name=t.name,
            owner=t.owner,
            duration=t.duration,
            unit=t.unit,
            es=es_map[tid],
            ef=ef_map[tid],
            ls=ls_map[tid],
            lf=lf_map[tid],
            total_float_bd=tf_bd,
            free_float_bd=ff_bd,
            is_critical=is_crit,
            is_near_critical=is_near,
            source_ref=t.source_ref,
        )

    crit_ids = {tid for tid, r in node_results.items() if r.is_critical}
    crit_starts = [
        tid
        for tid in topo_order
        if tid in crit_ids and not any(e.pred_id in crit_ids for e in pre_tasks[tid].predecessors)
    ]
    critical_paths: list[list[str]] = []

    def _dfs_crit(cur: str, path: list[str]) -> None:
        nxt_crit = [s_id for s_id, _ in succs[cur] if s_id in crit_ids]
        if not nxt_crit:
            critical_paths.append(list(path))
            return
        for nxt in nxt_crit:
            _dfs_crit(nxt, [*path, nxt])

    for st in crit_starts:
        _dfs_crit(st, [st])

    near_critical_nodes = [tid for tid in topo_order if node_results[tid].is_near_critical]

    post_cod: date | None = None
    if post_tasks:
        post_ef: dict[str, date] = {}
        post_dag = WorkDAG(
            WorkNode(
                node_id=t.id,
                title=t.name,
                phase="WORK",
                depends_on=[e.pred_id for e in t.predecessors if e.pred_id in post_tasks],
            )
            for t in post_tasks.values()
        )
        for tid in post_dag.validate_acyclic():
            t = post_tasks[tid]
            st_date = proj_bf_date
            for edge in t.predecessors:
                if edge.pred_id in post_ef:
                    st_date = max(
                        st_date, cal.add_duration(post_ef[edge.pred_id], edge.lag, edge.lag_unit)
                    )
            post_ef[tid] = cal.add_duration(st_date, t.duration, t.unit)
        post_cod = max(post_ef.values())

    cliff_margin_bd, drop_dead_date = compute_moratorium_cliff(
        raw_bf_date, hol_set, moratoriums, allowed_weekdays, cal
    )

    return CPMResult(
        status_date=status_date,
        requested_backfeed_date=requested_backfeed_date,
        raw_backfeed_date=raw_bf_date,
        projected_backfeed_date=proj_bf_date,
        moratorium_triggered=mor_hit,
        moratorium_delay_cd=(proj_bf_date - raw_bf_date).days,
        variance_vs_requested_cd=(proj_bf_date - requested_backfeed_date).days,
        variance_vs_requested_bd=cal.business_days_between(requested_backfeed_date, proj_bf_date),
        node_results=node_results,
        critical_paths=critical_paths,
        near_critical_nodes=near_critical_nodes,
        post_backfeed_cod=post_cod,
        cliff_margin_bd=cliff_margin_bd,
        drop_dead_date=drop_dead_date,
    )


def _clone_tasks(tasks: Sequence[ScheduleTask]) -> list[ScheduleTask]:
    return [
        ScheduleTask(
            id=t.id,
            name=t.name,
            owner=t.owner,
            phase=t.phase,
            duration=t.duration,
            unit=t.unit,
            predecessors=list(t.predecessors),
            fixed_finish=t.fixed_finish,
            fixed_start=t.fixed_start,
            source_ref=t.source_ref,
            source_timestamp=t.source_timestamp,
            is_outage_notice=t.is_outage_notice,
            is_hold_point=t.is_hold_point,
        )
        for t in tasks
    ]


def run_scenarios(
    base_tasks: Sequence[ScheduleTask],
    status_date: date,
    requested_backfeed_date: date,
    holidays: Iterable[date],
    moratoriums: Sequence[MoratoriumWindow],
    allowed_weekdays: Sequence[int] = (0, 1, 2, 3, 4),
    crash_overrides: dict[str, int] | None = None,
    risk_buffer_bd: int = 10,
    post_moratorium_queue_buffer_bd: int = 5,
) -> dict[str, CPMResult]:
    """Run baseline, accelerated, and risk_adjusted_p80 scenarios."""
    hol_set = set(holidays)

    baseline = solve_cpm_dag(
        _clone_tasks(base_tasks),
        status_date,
        requested_backfeed_date,
        hol_set,
        moratoriums,
        allowed_weekdays,
    )

    accel_tasks = _clone_tasks(base_tasks)
    if crash_overrides:
        for t in accel_tasks:
            if t.id in crash_overrides:
                t.duration = max(0, crash_overrides[t.id])
    accelerated = solve_cpm_dag(
        accel_tasks,
        status_date,
        requested_backfeed_date,
        hol_set,
        moratoriums,
        allowed_weekdays,
    )

    p80_tasks = _clone_tasks(base_tasks)
    pre_ids = [t.id for t in p80_tasks if t.phase == "Pre-Backfeed"]
    p80_tasks.append(
        ScheduleTask(
            id="_RISK_BUFFER_P80",
            name="P80 Schedule Contingency Buffer",
            owner="Shared",
            phase="Pre-Backfeed",
            duration=risk_buffer_bd,
            unit="BD",
            predecessors=[DependencyEdge(pred_id=pid, rel_type="FS") for pid in pre_ids],
            source_ref="Risk Contingency Model (P80)",
        )
    )
    p80 = solve_cpm_dag(
        p80_tasks,
        status_date,
        requested_backfeed_date,
        hol_set,
        moratoriums,
        allowed_weekdays,
    )
    if (
        baseline.moratorium_triggered
        and p80.projected_backfeed_date == baseline.projected_backfeed_date
    ):
        cal = PrimaryNumpyCalendar(hol_set)
        queued_raw = cal.add_duration(
            p80.projected_backfeed_date, post_moratorium_queue_buffer_bd, "BD"
        )
        queued_proj, _ = project_to_valid_energization_day(
            queued_raw, hol_set, moratoriums, allowed_weekdays
        )
        p80.projected_backfeed_date = queued_proj
        p80.variance_vs_requested_cd = (queued_proj - requested_backfeed_date).days
        p80.variance_vs_requested_bd = cal.business_days_between(
            requested_backfeed_date, queued_proj
        )

    return {
        "baseline": baseline,
        "accelerated": accelerated,
        "risk_adjusted_p80": p80,
    }


def independent_calendar_verify(
    tasks: Sequence[ScheduleTask],
    status_date: date,
    requested_backfeed_date: date,
    holidays: Iterable[date],
    moratoriums: Sequence[MoratoriumWindow],
    allowed_weekdays: Sequence[int] = (0, 1, 2, 3, 4),
) -> tuple[bool, list[str]]:
    """Cross-verify NumPy vs pure-Python loop calendar engines with strict 0-day tolerance."""
    hol_set = set(holidays)
    primary = solve_cpm_dag(
        _clone_tasks(tasks),
        status_date,
        requested_backfeed_date,
        hol_set,
        moratoriums,
        allowed_weekdays,
        calendar_engine=PrimaryNumpyCalendar(hol_set),
    )
    independent = solve_cpm_dag(
        _clone_tasks(tasks),
        status_date,
        requested_backfeed_date,
        hol_set,
        moratoriums,
        allowed_weekdays,
        calendar_engine=IndependentLoopCalendar(hol_set),
    )

    mismatches: list[str] = []
    if primary.raw_backfeed_date != independent.raw_backfeed_date:
        mismatches.append(
            f"raw_backfeed_date mismatch: primary={primary.raw_backfeed_date} "
            f"vs indep={independent.raw_backfeed_date}"
        )
    if primary.projected_backfeed_date != independent.projected_backfeed_date:
        mismatches.append(
            f"projected_backfeed_date mismatch: primary={primary.projected_backfeed_date} "
            f"vs indep={independent.projected_backfeed_date}"
        )
    for tid, p_res in primary.node_results.items():
        i_res = independent.node_results[tid]
        for fld in ("es", "ef", "ls", "lf", "total_float_bd"):
            if getattr(p_res, fld) != getattr(i_res, fld):
                mismatches.append(
                    f"Task {tid}.{fld} mismatch: primary={getattr(p_res, fld)} "
                    f"vs indep={getattr(i_res, fld)}"
                )
    return len(mismatches) == 0, mismatches
