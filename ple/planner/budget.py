# ple/planner/budget.py
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetSplit:
    plan: float = 0.10
    work: float = 0.65
    verify: float = 0.17
    finalize: float = 0.08


class BudgetManager:
    """Wall-clock budget manager with dynamic wrap-up and verify reserves (Rev 4.0 WP-02)."""

    def __init__(
        self,
        total_timeout_s: float,
        split: BudgetSplit | None = None,
        min_finalize_reserve_s: float = 45.0,
        max_finalize_reserve_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if total_timeout_s <= 0:
            raise ValueError("total_timeout_s must be positive")
        self.total_timeout_s = float(total_timeout_s)
        self.split = split if split is not None else BudgetSplit()
        self._clock = clock
        self._start_ts = self._clock()
        self._cancelled = False
        self.finalize_reserve_s = min(
            max(self.total_timeout_s * self.split.finalize, min_finalize_reserve_s),
            max_finalize_reserve_s,
            self.total_timeout_s * 0.35,
        )
        self.verify_reserve_s = min(
            self.total_timeout_s * self.split.verify,
            max(0.0, self.total_timeout_s - self.finalize_reserve_s) * 0.5,
        )

    def mark_cancelled(self) -> None:
        self._cancelled = True

    def elapsed_s(self) -> float:
        return max(0.0, self._clock() - self._start_ts)

    def remaining_s(self) -> float:
        return max(0.0, self.total_timeout_s - self.elapsed_s())

    def phase_budget_s(self, phase: str) -> float:
        mapping = {
            "PLAN": self.total_timeout_s * self.split.plan,
            "WORK": self.total_timeout_s * self.split.work,
            "VERIFY": self.verify_reserve_s,
            "FINALIZE": self.finalize_reserve_s,
        }
        return mapping[phase.upper()]

    def must_enter_finalize(self) -> bool:
        return self._cancelled or self.remaining_s() <= self.finalize_reserve_s

    def can_start_work_item(self, estimated_s: float) -> bool:
        if self.must_enter_finalize():
            return False
        return (self.remaining_s() - estimated_s) >= (self.verify_reserve_s + self.finalize_reserve_s)

    def can_start_verify(self, estimated_s: float = 30.0) -> bool:
        if self._cancelled:
            return False
        return (self.remaining_s() - estimated_s) >= self.finalize_reserve_s

    def safe_call_timeout_s(self, requested_s: float, phase: str) -> float:
        """Clamp individual tool/model call timeout so finalize never exceeds remaining wall-clock."""
        rem = self.remaining_s()
        if phase.upper() == "FINALIZE":
            return max(5.0, min(requested_s, max(rem - 5.0, 5.0)))
        usable = max(5.0, rem - self.finalize_reserve_s)
        return min(requested_s, usable)
