from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit


def test_budget_split_validation_and_phase_allocations() -> None:
    split = BudgetSplit()
    bm = BudgetManager(total_timeout_s=21_600.0, split=split, clock=lambda: 0.0)
    assert bm.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert bm.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert bm.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert bm.phase_budget_s("FINALIZE") == pytest.approx(300.0)

    with pytest.raises(ValueError, match="positive"):
        BudgetManager(total_timeout_s=0.0)


def test_budget_low_limit_and_cancel_grace_clamping() -> None:
    now = [0.0]
    bm = BudgetManager(total_timeout_s=100.0, min_finalize_reserve_s=45.0, clock=lambda: now[0])
    # finalize_reserve_s clamped to 35% of 100s = 35s
    assert bm.finalize_reserve_s == pytest.approx(35.0)
    assert bm.can_start_work_item(10.0) is True

    now[0] = 70.0  # remaining = 30s <= 35s finalize reserve
    assert bm.must_enter_finalize() is True
    assert bm.safe_call_timeout_s(60.0, phase="FINALIZE") == pytest.approx(25.0)

    bm.mark_cancelled()
    assert bm.must_enter_finalize() is True
    assert bm.can_start_verify() is False
