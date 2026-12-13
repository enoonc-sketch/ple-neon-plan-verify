# taskbridge.py
from __future__ import annotations

import uuid
from typing import Any

from ple.protocol.p01_p08_guards import (
    InFlightRouter,
    check_exec_timeout,
    encode_guarded_frame,
    read_full_file_guarded,
)


class GuardedTaskBridge:
    """包装官方 taskbridge，使所有工具调用统一受 P-03 / P-04 / P-05 / P-07 保护。"""

    def __init__(self, ws: Any, router: InFlightRouter) -> None:
        self._ws = ws
        self._router = router

    async def _call(self, tool_type: str, params: dict[str, Any]) -> dict[str, Any]:
        req_id = str(uuid.uuid4())
        fut = self._router.register(req_id)  # P-03 / P-06（cancel 后拒绝新请求）
        payload = {"type": tool_type, "request_id": req_id, **params}
        raw = encode_guarded_frame(payload)  # P-07
        await self._ws.send(raw.decode("utf-8"))
        return await fut

    async def exec_command(self, cmd: str, timeout_s: float = 300.0) -> dict[str, Any]:
        """P-04: exec 返回 exit_code=124 或 timed_out=True 时抛出 ToolTimeoutError 供 DAG 重试/重规划。"""
        result = await self._call("exec", {"command": cmd, "timeout_s": timeout_s})
        check_exec_timeout(result)
        return result

    async def read_file_chunk(self, path: str, start_line: int, end_line: int) -> dict[str, Any]:
        return await self._call(
            "read_file",
            {"path": path, "start_line": start_line, "end_line": end_line},
        )

    async def read_file_full(self, path: str, chunk_lines: int = 400) -> str:
        """P-05: 自动处理 truncated=True，绝不把截断片段当完整文件。"""
        return await read_full_file_guarded(
            self.read_file_chunk,
            path=path,
            chunk_lines=chunk_lines,
        )
