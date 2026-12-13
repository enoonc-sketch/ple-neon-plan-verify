from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit


def test_budget_split_defaults_sum_to_one() -> None:
    split = BudgetSplit()
    assert split.plan + split.work + split.verify + split.finalize == pytest.approx(1.0)


def test_budget_manager_t28_phase_splits() -> None:
    now = [0.0]
    mgr = BudgetManager(21600.0, clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)
    assert mgr.must_enter_finalize() is False

    now[0] = 21350.0  # 250s left <= 300s reserve
    assert mgr.must_enter_finalize() is True


def test_budget_manager_cancel_forces_finalize_and_bounds_timeout() -> None:
    now = [100.0]
    mgr = BudgetManager(1000.0, clock=lambda: now[0])
    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.safe_call_timeout_s(requested_s=120.0, phase="FINALIZE") <= 300.0
