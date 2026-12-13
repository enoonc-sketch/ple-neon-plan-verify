"""Drop-in replacement for ``_discover_mcp`` in ``ple/solve.py``.

Because ``ple/solve.py`` from the verified D2 harness was not attached in D3,
do not overwrite ``ple/solve.py`` wholesale. Replace only ``_discover_mcp`` in
``ple/solve.py`` with the function below (preserving its exact 4-tuple return
signature and error-propagation behavior).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ple.mcp import DEFAULT_TOP_N, SafetyPolicy, discover_mcp


async def _discover_mcp(
    session: Any,
    *,
    work_item: Mapping[str, Any] | None = None,
    plan_discipline: str = "",
    top_n: int = DEFAULT_TOP_N,
    safety_policy: SafetyPolicy | None = None,
) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]], str]:
    """Discover MCP tools using ToolCatalog + two-stage ToolSelector (top N=8) + SafeMcpExecutor.

    Returns ``(dispatcher, worker_defs, read_only_defs, catalog_text)``.
    Any discovery failure raises so the caller logs and continues without MCP tools.
    """
    return await discover_mcp(
        session,
        work_item=work_item,
        plan_discipline=plan_discipline,
        top_n=top_n,
        safety_policy=safety_policy,
    )
