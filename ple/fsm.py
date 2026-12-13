"""Explicit finite state machine for PLE Rev 4.0 §8.1 agent orchestration.

Drives stage transitions:
    RECEIVED -> DISCOVER -> PLAN -> EXECUTE -> VERIFY -> REPAIR -> FINALIZE -> DONE
with terminal failure/cancellation states FAILED and CANCELLED.

All legal transitions are hardcoded in TRANSITION_TABLE; disallowed transitions
raise InvalidStateTransitionError immediately. REPAIR is strictly bounded by
MAX_FIX_ROUNDS (default 2). Every stage entry and exit is logged to session.log.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

MAX_FIX_ROUNDS: Final[int] = 2


class RunState(StrEnum):
    """Canonical lifecycle states for a single PLE task run (Rev 4.0 §8.1)."""

    RECEIVED = "RECEIVED"
    DISCOVER = "DISCOVER"
    PLAN = "PLAN"
    EXECUTE = "EXECUTE"
    VERIFY = "VERIFY"
    REPAIR = "REPAIR"
    FINALIZE = "FINALIZE"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES: Final[frozenset[RunState]] = frozenset(
    {RunState.DONE, RunState.FAILED, RunState.CANCELLED}
)


# Hardcoded legal state transition table (Rev 4.0 §8.1).
# Any transition not present here is illegal and raises InvalidStateTransitionError.
TRANSITION_TABLE: Final[dict[RunState, frozenset[RunState]]] = {
    RunState.RECEIVED: frozenset(
        {RunState.DISCOVER, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.DISCOVER: frozenset(
        {RunState.PLAN, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.PLAN: frozenset(
        {RunState.EXECUTE, RunState.FINALIZE, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.EXECUTE: frozenset(
        {RunState.VERIFY, RunState.FINALIZE, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.VERIFY: frozenset(
        {RunState.FINALIZE, RunState.REPAIR, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.REPAIR: frozenset(
        {RunState.EXECUTE, RunState.VERIFY, RunState.FINALIZE, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.FINALIZE: frozenset(
        {RunState.DONE, RunState.FAILED, RunState.CANCELLED}
    ),
    RunState.DONE: frozenset(),
    RunState.FAILED: frozenset(),
    RunState.CANCELLED: frozenset(),
}


class FSMError(RuntimeError):
    """Base error for PLE finite state machine violations."""


class InvalidStateTransitionError(FSMError):
    """Raised when an undeclared or disallowed state transition is attempted."""

    def __init__(self, src: RunState, dst: RunState, reason: str = "") -> None:
        msg = f"Disallowed FSM transition: {src.value} -> {dst.value}"
        if reason:
            msg = f"{msg} ({reason})"
        super().__init__(msg)
        self.src = src
        self.dst = dst


class RepairLimitExceededError(FSMError):
    """Raised when attempting to enter REPAIR beyond MAX_FIX_ROUNDS."""

    def __init__(self, current_rounds: int, max_rounds: int) -> None:
        super().__init__(
            f"REPAIR round limit exceeded: attempted round {current_rounds + 1} "
            f"with max_fix_rounds={max_rounds}"
        )
        self.current_rounds = current_rounds
        self.max_rounds = max_rounds


@dataclass(frozen=True)
class TransitionRecord:
    """Immutable audit record of a single FSM transition."""

    from_state: RunState
    to_state: RunState
    timestamp_utc: str
    reason: str
    repair_round: int


@dataclass
class SessionStageLogger:
    """Writes stage entry/exit and transition events to session.log as JSONL."""

    log_path: Path | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    def _emit(self, payload: dict[str, Any]) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(),
            **payload,
        }
        self.events.append(record)
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log_stage_enter(self, state: RunState, **meta: Any) -> None:
        self._emit({"event": "stage_enter", "state": state.value, **meta})

    def log_stage_exit(
        self,
        state: RunState,
        duration_s: float,
        next_state: RunState | None = None,
        **meta: Any,
    ) -> None:
        self._emit(
            {
                "event": "stage_exit",
                "state": state.value,
                "duration_s": round(duration_s, 4),
                "next_state": next_state.value if next_state is not None else None,
                **meta,
            }
        )

    def log_transition(self, rec: TransitionRecord) -> None:
        self._emit(
            {
                "event": "transition",
                "from": rec.from_state.value,
                "to": rec.to_state.value,
                "reason": rec.reason,
                "repair_round": rec.repair_round,
            }
        )


class AgentFSM:
    """Explicit bounded finite state machine for PLE agent execution."""

    def __init__(
        self,
        *,
        initial_state: RunState = RunState.RECEIVED,
        max_fix_rounds: int = MAX_FIX_ROUNDS,
        session_log_path: Path | str | None = None,
        logger: SessionStageLogger | None = None,
    ) -> None:
        if max_fix_rounds < 0:
            raise ValueError("max_fix_rounds must be >= 0")
        self._state: RunState = initial_state
        self._max_fix_rounds: int = max_fix_rounds
        self._repair_rounds: int = 0
        self._history: list[TransitionRecord] = []
        if logger is not None:
            self._logger = logger
        else:
            path = Path(session_log_path) if session_log_path is not None else None
            self._logger = SessionStageLogger(log_path=path)

    @property
    def state(self) -> RunState:
        return self._state

    @property
    def max_fix_rounds(self) -> int:
        return self._max_fix_rounds

    @property
    def repair_rounds(self) -> int:
        return self._repair_rounds

    @property
    def can_repair(self) -> bool:
        return self._repair_rounds < self._max_fix_rounds

    @property
    def is_terminal(self) -> bool:
        return self._state in TERMINAL_STATES

    @property
    def history(self) -> tuple[TransitionRecord, ...]:
        return tuple(self._history)

    @property
    def logger(self) -> SessionStageLogger:
        return self._logger

    def allowed_next_states(self) -> frozenset[RunState]:
        allowed = TRANSITION_TABLE[self._state]
        if RunState.REPAIR in allowed and not self.can_repair:
            return allowed - {RunState.REPAIR}
        return allowed

    def transition(self, target: RunState, reason: str = "") -> RunState:
        """Validate and perform a state transition according to TRANSITION_TABLE."""
        allowed = TRANSITION_TABLE.get(self._state, frozenset())
        if target not in allowed:
            raise InvalidStateTransitionError(self._state, target, reason)

        if target is RunState.REPAIR:
            if self._repair_rounds >= self._max_fix_rounds:
                raise RepairLimitExceededError(self._repair_rounds, self._max_fix_rounds)
            self._repair_rounds += 1

        rec = TransitionRecord(
            from_state=self._state,
            to_state=target,
            timestamp_utc=datetime.now(UTC).isoformat(),
            reason=reason,
            repair_round=self._repair_rounds,
        )
        self._state = target
        self._history.append(rec)
        self._logger.log_transition(rec)
        return self._state


StageHandler = Callable[[AgentFSM], Awaitable[RunState]]


async def drive_fsm(
    fsm: AgentFSM,
    handlers: dict[RunState, StageHandler],
    *,
    is_cancelled: Callable[[], bool] | None = None,
) -> RunState:
    """Drive `fsm` from its current state until a terminal state is reached.

    Each non-terminal stage handler executes and returns the next RunState.
    Entry and exit of every stage are logged to `fsm.logger` (session.log).
    """
    while not fsm.is_terminal:
        current = fsm.state
        if is_cancelled is not None and is_cancelled():
            fsm.transition(RunState.CANCELLED, reason="cancelled_before_stage")
            break

        handler = handlers.get(current)
        if handler is None:
            fsm.transition(RunState.FAILED, reason=f"missing_handler:{current.value}")
            break

        fsm.logger.log_stage_enter(current, repair_round=fsm.repair_rounds)
        started = time.monotonic()
        next_state: RunState | None = None
        exit_meta: dict[str, Any] = {}
        try:
            next_state = await handler(fsm)
            if is_cancelled is not None and is_cancelled() and next_state not in TERMINAL_STATES:
                next_state = RunState.CANCELLED
                exit_meta["override"] = "cancelled_during_stage"
            fsm.transition(next_state, reason=f"stage_complete:{current.value}")
        except FSMError as exc:
            exit_meta["error"] = str(exc)
            fsm.logger.log_stage_exit(
                current, time.monotonic() - started, next_state=None, **exit_meta
            )
            raise
        except Exception as exc:  # noqa: BLE001
            exit_meta["error"] = f"{type(exc).__name__}: {exc}"
            fsm.logger.log_stage_exit(
                current, time.monotonic() - started, next_state=RunState.FAILED, **exit_meta
            )
            if not fsm.is_terminal:
                fsm.transition(RunState.FAILED, reason=f"unhandled_exception:{type(exc).__name__}")
            return fsm.state

        fsm.logger.log_stage_exit(
            current,
            time.monotonic() - started,
            next_state=next_state,
            **exit_meta,
        )

    return fsm.state