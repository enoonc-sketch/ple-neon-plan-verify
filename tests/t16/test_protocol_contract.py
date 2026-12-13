from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ple.planner.budget import BudgetManager
from ple.planner.dag import NodeStatus, WorkDAG, WorkNode
from ple.protocol.p01_p08_guards import (
    MAX_FRAME_BYTES,
    InFlightRouter,
    ProtocolFrameError,
    ProtocolVersionError,
    ToolTimeoutError,
    check_exec_timeout,
    encode_guarded_frame,
    read_full_file_guarded,
    validate_task_frame,
    websocket_keepalive_kwargs,
)


def test_p01_valid_handshake() -> None:
    ctx = validate_task_frame(
        {
            "type": "task",
            "protocol": 1,
            "session_id": "sess-t16-01",
            "instruction": "Audit structural fill compaction per ASTM D1557",
            "timeout_s": 21600.0,
            "workspace_dir": "/workspace",
        }
    )
    assert ctx.protocol == 1
    assert ctx.session_id == "sess-t16-01"
    assert ctx.timeout_s == 21600.0
    assert ctx.cancelled is False


def test_p02_unsupported_protocol() -> None:
    with pytest.raises(ProtocolVersionError, match="Unsupported protocol version"):
        validate_task_frame(
            {
                "type": "task",
                "protocol": 2,
                "session_id": "sess-bad",
                "instruction": "bad",
            }
        )


def test_p03_out_of_order_routing() -> None:
    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        router = InFlightRouter()
        fut_proctor = router.register("req-proctor")
        fut_field = router.register("req-field")
        assert router.resolve({"request_id": "req-field", "data": "rows"}) is True
        assert router.resolve({"request_id": "req-proctor", "data": "curves"}) is True
        return await fut_proctor, await fut_field

    res_proctor, res_field = asyncio.run(_run())
    assert res_proctor["data"] == "curves"
    assert res_field["data"] == "rows"


def test_p04_exec_timeout_replan() -> None:
    dag = WorkDAG([
        WorkNode("parse_logs", "Parse field logs", "WORK", max_retries=0),
        WorkNode("audit_6d", "Run 6D audit", "WORK", ["parse_logs"]),
    ])
    dag.mark_running("parse_logs")

    with pytest.raises(ToolTimeoutError):
        check_exec_timeout({"exit_code": 124, "timed_out": True})

    blocked = dag.mark_failed("parse_logs", "exec timed_out (exit_code=124)")
    assert blocked == ["audit_6d"]
    assert dag.get("audit_6d").status == NodeStatus.BLOCKED

    dag.inject_repair(WorkNode("repair_chunked", "Chunked log parser", "REPAIR"), "audit_6d")
    assert dag.get("audit_6d").status == NodeStatus.PENDING


def test_p05_truncated_file_guard() -> None:
    calls: list[tuple[int, int]] = []

    async def _paged_read(_path: str, start: int, end: int) -> dict[str, Any]:
        calls.append((start, end))
        if start == 1:
            return {"content": "chunk-1", "truncated": True}
        return {"content": "chunk-2", "truncated": False}

    full_text = asyncio.run(read_full_file_guarded(_paged_read, "field_tests.csv", chunk_lines=200))
    assert full_text == "chunk-1\nchunk-2"
    assert calls == [(1, 200), (201, 400)]


def test_p06_cancel_graceful_done() -> None:
    async def _run() -> None:
        now = [0.0]
        budget = BudgetManager(total_timeout_s=600.0, clock=lambda: now[0])
        router = InFlightRouter()
        fut = router.register("req-inflight")

        router.handle_cancel()
        budget.mark_cancelled()

        assert router.cancelled is True
        assert fut.cancelled() is True
        assert budget.must_enter_finalize() is True
        with pytest.raises(asyncio.CancelledError):
            router.register("req-late")

        done_bytes = encode_guarded_frame({"type": "done", "status": "cancelled"})
        assert b'"cancelled"' in done_bytes

    asyncio.run(_run())


def test_p07_frame_limit_and_json_guard() -> None:
    with pytest.raises(ProtocolFrameError, match="exceeds 16 MiB limit"):
        encode_guarded_frame({"type": "write_file", "content": "x" * (MAX_FRAME_BYTES + 10)})

    with pytest.raises(ProtocolFrameError, match="Malformed JSON"):
        encode_guarded_frame({"type": "write_file", "value": float("nan")})


def test_p08_long_exec_keepalive() -> None:
    kwargs = websocket_keepalive_kwargs(command_timeout_s=600.0)
    assert kwargs["ping_interval"] == 20.0
    assert kwargs["ping_timeout"] == 150.0
    assert kwargs["max_size"] == MAX_FRAME_BYTES
