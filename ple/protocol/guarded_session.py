# serve.py
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from ple.planner.budget import BudgetManager
from ple.protocol.p01_p08_guards import (
    InFlightRouter,
    ProtocolFrameError,
    ProtocolVersionError,
    TaskContext,
    encode_guarded_frame,
    validate_task_frame,
    websocket_keepalive_kwargs,
)

logger = logging.getLogger(__name__)


async def send_frame_guarded(ws: Any, payload: dict[str, Any]) -> None:
    """P-07: 所有出站帧发送前经本地 JSON 合法性与 16 MiB 上限拦截。"""
    try:
        raw = encode_guarded_frame(payload)
    except ProtocolFrameError as exc:
        logger.error("Blocked invalid outbound frame locally: %s", exc)
        raise
    await ws.send(raw.decode("utf-8"))


async def handle_ws_session(ws: Any, solve_coro_factory: Any) -> None:
    """P-01 / P-02 / P-06: 首帧协议校验与 cancel 优雅收尾入口。"""
    first_raw = await ws.recv()
    try:
        first_frame = json.loads(first_raw)
        ctx: TaskContext = validate_task_frame(first_frame)  # P-01 / P-02
    except ProtocolVersionError as exc:
        logger.error("Protocol rejected: %s", exc)
        await send_frame_guarded(ws, {"type": "error", "error": str(exc)})
        await ws.close(code=1002, reason="Unsupported protocol version")
        return
    except (ProtocolFrameError, ValueError, TypeError, AttributeError) as exc:
        # Malformed first frame (not JSON, not an object, not a task frame,
        # missing instruction/session): answer with a clean error frame and
        # close, instead of letting the exception kill the socket with 1011.
        logger.error("Malformed task frame: %s", exc)
        await send_frame_guarded(
            ws, {"type": "error", "error": f"expected a task message first: {exc}"}
        )
        await ws.close(code=1002, reason="Malformed task frame")
        return

    router = InFlightRouter()
    budget = BudgetManager(total_timeout_s=ctx.timeout_s)
    solve_task = asyncio.create_task(solve_coro_factory(ctx, ws, router, budget))

    try:
        async for raw_msg in ws:
            frame = json.loads(raw_msg)
            msg_type = frame.get("type")
            if msg_type == "result":
                router.resolve(frame)  # P-03: 按 request_id 路由乱序响应
            elif msg_type == "cancel":
                ctx.cancelled = True
                budget.mark_cancelled()
                router.handle_cancel()  # P-06: 停止新请求并取消在途 Future
                wrap_timeout = budget.safe_call_timeout_s(30.0, "FINALIZE")
                await asyncio.wait_for(
                    send_frame_guarded(
                        ws,
                        {"type": "done", "status": "cancelled", "summary": "Cancelled by evaluator"},
                    ),
                    timeout=wrap_timeout,
                )
                solve_task.cancel()
                break
    finally:
        if not solve_task.done():
            solve_task.cancel()


def build_ws_server_kwargs(command_timeout_s: float = 1800.0) -> dict[str, Any]:
    """P-08: 启动 websockets.serve 时注入与长命令解耦的 ping keepalive 参数。"""
    return websocket_keepalive_kwargs(command_timeout_s=command_timeout_s)
