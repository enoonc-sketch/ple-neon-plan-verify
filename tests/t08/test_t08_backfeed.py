"""Comprehensive T08 solver, CPM dual-calendar, scenario, and verifier tests."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from ple.engineering.t08_cpm_backfeed_scheduler import (
    DependencyEdge,
    IndependentLoopCalendar,
    MoratoriumWindow,
    PrimaryNumpyCalendar,
    ScheduleTask,
    independent_calendar_verify,
    project_to_valid_energization_day,
    solve_cpm_dag,
)
from ple.quality.t08_backfeed_verifier import verify_t08_submission
from ple.solvers.t08_backfeed_solver import solve_t08_pipeline

OAK_RIDGE_HOLIDAYS = ["2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07"]


def _oak_ridge_payload() -> dict[str, Any]:
    return {
        "status_date": "2026-04-06",
        "requested_backfeed_date": "2026-06-02",
        "holidays": list(OAK_RIDGE_HOLIDAYS),
        "outage_moratorium": [
            {
                "start": "2026-06-15",
                "end": "2026-08-31",
                "reason": "Summer Peak Load Moratorium",
            }
        ],
        "allowed_energization_weekdays": [1, 2, 3],
        "tasks": [
            {
                "id": "T1",
                "name": "Main Transformer Delivery",
                "owner": "OEM/EPC",
                "phase": "Pre-Backfeed",
                "duration": 0,
                "unit": "CD",
                "fixed_finish": "2026-04-20",
                "predecessors": [],
                "source_ref": "Baseline Schedule Rev 2",
                "source_timestamp": "2026-03-10",
            },
            {
                "id": "T2",
                "name": "Transformer Rigging, Dress & NETA Testing",
                "owner": "EPC",
                "phase": "Pre-Backfeed",
                "duration": 10,
                "unit": "BD",
                "predecessors": ["T1"],
                "source_ref": "EPC Schedule Rev 2",
                "source_timestamp": "2026-03-10",
            },
            {
                "id": "T3",
                "name": "Protection Settings & NETA Report Utility Review",
                "owner": "Utility",
                "phase": "Pre-Backfeed",
                "duration": 5,
                "unit": "BD",
                "predecessors": ["T2", "T5"],
                "source_ref": "Utility Switching SOP",
                "source_timestamp": "2026-03-10",
            },
            {
                "id": "T4",
                "name": "Utility Outage Notice Lead Time",
                "owner": "Utility",
                "phase": "Pre-Backfeed",
                "duration": 15,
                "unit": "BD",
                "predecessors": ["T3"],
                "source_ref": "IA & Switching SOP",
                "source_timestamp": "2026-03-10",
                "is_outage_notice": True,
            },
            {
                "id": "T5",
                "name": "Substation 3V0/DTT Fiber Channel Construction & Testing",
                "owner": "Utility",
                "phase": "Pre-Backfeed",
                "duration": 25,
                "unit": "BD",
                "predecessors": [],
                "source_ref": "Utility Construction Schedule",
                "source_timestamp": "2026-03-10",
            },
            {
                "id": "T6",
                "name": "AHJ Final Electrical Inspection Release",
                "owner": "AHJ",
                "phase": "Pre-Backfeed",
                "duration": 5,
                "unit": "BD",
                "predecessors": ["T2", "T5"],
                "source_ref": "AHJ Permit SOP",
                "source_timestamp": "2026-03-10",
            },
            {
                "id": "T7",
                "name": "Inverter Cold/Hot Commissioning, Witness Test & PTO",
                "owner": "EPC/Utility",
                "phase": "Post-Backfeed",
                "duration": 15,
                "unit": "BD",
                "predecessors": [],
                "source_ref": "Commissioning Plan",
                "source_timestamp": "2026-03-10",
            },
        ],
        "authority_updates": [
            {
                "task_id": "T1",
                "fixed_finish": "2026-05-04",
                "source_ref": "OEM Email Update 2026-04-04",
                "source_timestamp": "2026-04-04",
            }
        ],
        "crash_overrides": {"T2": 7},
        "risk_buffer_bd": 10,
        "post_moratorium_queue_buffer_bd": 5,
        "meta": {
            "to": "Oak Ridge Project Sponsor / Interconnection Team",
            "from": "Lead Electrical & Interconnection Engineer (PE / PMP)",
            "project_name": "Oak Ridge Community Solar (5 MWac)",
            "queue_id": "Q-2025-0418",
            "references": "IA, CA, Baseline Rev 2, OEM Email 2026-04-04, Utility Switching SOP",
        },
        "hold_points": {
            "epc": ["T-15 BD: Complete main transformer NETA ATS testing and submit report."],
            "utility": [
                "T-15 BD: Approve protection settings and confirm outage switching window."
            ],
        },
        "contract_clauses": [
            "All utility durations are subject to Day-for-Day schedule extension if IA milestone "
            "payments or site easements remain unexecuted."
        ],
        "acceleration_notes": [
            "Double-shift rigging/NETA testing reduces T2 from 10 BD to 7 BD, clearing the "
            "2026-06-15 moratorium cliff, recovering 82 calendar days "
            "(T5 buffer narrows to 2 BD)."
        ],
    }


def test_bd_cd_calendar_and_holiday_skip() -> None:
    hols = {date.fromisoformat(h) for h in OAK_RIDGE_HOLIDAYS}
    np_cal = PrimaryNumpyCalendar(hols)
    py_cal = IndependentLoopCalendar(hols)

    # 2026-05-18 (Mon) + 5 BD skips 2026-05-25 Memorial Day -> 2026-05-26 (Tue)
    assert np_cal.add_duration(date(2026, 5, 18), 5, "BD") == date(2026, 5, 26)
    assert py_cal.add_duration(date(2026, 5, 18), 5, "BD") == date(2026, 5, 26)
    # 2026-05-18 + 5 CD does not skip weekend/holiday -> 2026-05-23
    assert np_cal.add_duration(date(2026, 5, 18), 5, "CD") == date(2026, 5, 23)
    assert py_cal.add_duration(date(2026, 5, 18), 5, "CD") == date(2026, 5, 23)


def test_moratorium_projection_and_friday_rejection() -> None:
    hols = {date.fromisoformat(h) for h in OAK_RIDGE_HOLIDAYS}
    mors = [MoratoriumWindow(date(2026, 6, 15), date(2026, 8, 31), "Summer Peak")]
    # Friday 2026-06-12 is disallowed under [1,2,3], pushing into 2026-06-15 -> 2026-09-01
    proj_fri, hit_fri = project_to_valid_energization_day(date(2026, 6, 12), hols, mors, [1, 2, 3])
    assert proj_fri == date(2026, 9, 1)
    assert hit_fri is True
    # Thursday 2026-06-11 is valid and clears moratorium
    proj_thu, hit_thu = project_to_valid_energization_day(date(2026, 6, 11), hols, mors, [1, 2, 3])
    assert proj_thu == date(2026, 6, 11)
    assert hit_thu is False


def test_oak_ridge_end_to_end_numbers_and_gates() -> None:
    out = solve_t08_pipeline(
        instruction=(
            "Draft Oak Ridge Community Solar backfeed energization reply "
            "with CPM and scenarios."
        ),
        raw_schedule_payload=_oak_ridge_payload(),
        budget_seconds=21600.0,
    )
    # Budget allocations
    assert out.budget_allocations["PLAN"] == 2160.0
    assert out.budget_allocations["WORK"] == 14040.0
    assert out.budget_allocations["VERIFY"] == 3672.0
    assert out.budget_allocations["FINALIZE"] == 300.0

    # Authority override
    assert len(out.override_audit) == 1
    assert out.override_audit[0].old_value == "2026-04-20"
    assert out.override_audit[0].new_value == "2026-05-04"

    base = out.scenarios["baseline"]
    accel = out.scenarios["accelerated"]
    p80 = out.scenarios["risk_adjusted_p80"]

    # Forward pass exact dates
    assert base.node_results["T1"].ef == date(2026, 5, 4)
    assert (base.node_results["T2"].es, base.node_results["T2"].ef) == (
        date(2026, 5, 4),
        date(2026, 5, 18),
    )
    assert (base.node_results["T3"].es, base.node_results["T3"].ef) == (
        date(2026, 5, 18),
        date(2026, 5, 26),
    )
    assert (base.node_results["T4"].es, base.node_results["T4"].ef) == (
        date(2026, 5, 26),
        date(2026, 6, 16),
    )

    # Critical / Near-Critical / Non-Critical float assertions
    assert base.critical_paths == [["T1", "T2", "T3", "T4"]]
    assert base.node_results["T5"].total_float_bd == 5
    assert base.node_results["T5"].is_near_critical is True
    assert base.near_critical_nodes == ["T5"]
    assert base.node_results["T6"].total_float_bd == 15
    assert base.node_results["T6"].is_critical is False
    assert "T7" not in base.node_results

    # Baseline moratorium cliff & COD cascade
    assert base.raw_backfeed_date == date(2026, 6, 16)
    assert base.projected_backfeed_date == date(2026, 9, 1)
    assert base.moratorium_triggered is True
    assert base.moratorium_delay_cd == 77
    assert base.variance_vs_requested_cd == 91
    assert base.variance_vs_requested_bd == 63  # 13 weeks (65) - 2 holidays (06-19, 07-03)
    assert base.post_backfeed_cod == date(2026, 9, 23)

    # Accelerated scenario & cliff recovery
    assert accel.projected_backfeed_date == date(2026, 6, 11)
    assert accel.moratorium_triggered is False
    assert accel.drop_dead_date == date(2026, 6, 11)
    assert accel.cliff_margin_bd == 0
    assert (base.projected_backfeed_date - accel.projected_backfeed_date).days == 82
    assert accel.node_results["T5"].free_float_bd == 2

    # Conservative P80 scenario
    assert p80.projected_backfeed_date == date(2026, 9, 9)
    assert p80.variance_vs_requested_cd == 99

    # All T08-R1..R6 gates pass
    assert out.verification.is_gate_pass is True
    assert out.verification.mandatory_passed == 6
    assert out.verification.mandatory_total == 6


def test_dual_calendar_zero_diff_and_negative_guards() -> None:
    hols = [date.fromisoformat(h) for h in OAK_RIDGE_HOLIDAYS]
    mors = [MoratoriumWindow(date(2026, 6, 15), date(2026, 8, 31), "Summer Peak")]
    tasks = [
        ScheduleTask("T1", "Xfmr", "OEM", "Pre-Backfeed", 0, "CD", fixed_finish=date(2026, 5, 4)),
        ScheduleTask("T2", "Test", "EPC", "Pre-Backfeed", 10, "BD", [DependencyEdge("T1")]),
        ScheduleTask("T3", "Review", "Utility", "Pre-Backfeed", 5, "BD", [DependencyEdge("T2")]),
        ScheduleTask(
            "T4",
            "Outage",
            "Utility",
            "Pre-Backfeed",
            15,
            "BD",
            [DependencyEdge("T3")],
            is_outage_notice=True,
        ),
    ]
    ok, mismatches = independent_calendar_verify(
        tasks, date(2026, 4, 6), date(2026, 6, 2), hols, mors, [1, 2, 3]
    )
    assert ok is True
    assert mismatches == []

    # Negative 1: invalid BD/CD unit rejected at construction
    with pytest.raises(ValueError, match="invalid unit"):
        ScheduleTask("BAD", "Bad Unit", "EPC", "Pre-Backfeed", 5, "WD")  # type: ignore[arg-type]

    # Negative 2: Friday energization date caught by T08-R3 veto gate
    res = solve_cpm_dag(tasks, date(2026, 4, 6), date(2026, 6, 2), hols, mors, [1, 2, 3])
    res.projected_backfeed_date = date(2026, 6, 12)  # Friday (disallowed)
    report = verify_t08_submission(
        {
            "tasks": tasks,
            "override_audit": [],
            "scenarios": {"baseline": res, "accelerated": res, "risk_adjusted_p80": res},
            "holidays": hols,
            "moratoriums": mors,
            "allowed_weekdays": [1, 2, 3],
            "status_date": date(2026, 4, 6),
            "requested_backfeed_date": date(2026, 6, 2),
            "reply_text": (
                "TO: X FROM: Y DATE: Z SUBJECT: S Section 1 Section 2 Section 3 "
                "Section 4 Section 5 Hold Points Day-for-Day 2026-06-12 moratorium"
            ),
        }
    )
    r3 = next(r for r in report.results if r.req_id == "T08-R3")
    assert r3.passed is False
    assert r3.veto is True
    assert "disallowed weekday" in r3.evidence


def test_t08_veto_stale_eta_and_missing_outage_notice() -> None:
    out = solve_t08_pipeline(
        instruction="Draft Oak Ridge backfeed reply.",
        raw_schedule_payload=_oak_ridge_payload(),
        budget_seconds=21600.0,
    )
    hols = [date.fromisoformat(h) for h in OAK_RIDGE_HOLIDAYS]
    mors = [MoratoriumWindow(date(2026, 6, 15), date(2026, 8, 31), "Summer Peak")]

    # T08-R1 Veto: stale ETA without latest 2026-05-04 in reply
    bad_reply = out.reply_markdown.replace("2026-05-04", "2026-04-20")
    tasks_no_outage = [
        ScheduleTask("T1", "Xfmr", "OEM", "Pre-Backfeed", 0, "CD", fixed_finish=date(2026, 5, 4)),
    ]
    report = verify_t08_submission(
        {
            "tasks": tasks_no_outage,
            "override_audit": out.override_audit,
            "scenarios": out.scenarios,
            "holidays": hols,
            "moratoriums": mors,
            "allowed_weekdays": [1, 2, 3],
            "status_date": date(2026, 4, 6),
            "requested_backfeed_date": date(2026, 6, 2),
            "reply_text": bad_reply,
        }
    )
    failed_vetoes = {r.req_id for r in report.veto_failures}
    assert "T08-R1" in failed_vetoes
    assert "T08-R2" in failed_vetoes
    assert report.is_gate_pass is False
