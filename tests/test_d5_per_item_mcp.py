"""P2-D5 Item 2 tests for per-item _discover_mcp re-discovery (D3/D2 gap G-1).

Verifies inside ``ple.solve._run_staged`` / ``ple.solve.solve`` that:
- When a ``work_item`` has a ``discipline`` field, ``_discover_mcp`` is
  called with ``work_item=item`` and ``plan_discipline=item["discipline"]``.
- When a ``work_item`` has no ``discipline`` field, it falls back to
  ``task_plan.discipline`` without guessing.
- When neither has a discipline, ``plan_discipline=""`` is passed (never
  hard-guessed).
- When ``session.mcp_servers`` is empty, per-item re-discovery is skipped.
- A transient failure in per-item re-discovery falls back cleanly to the
  task-level MCP tools/dispatcher without killing the stage.
- ``SessionCancelledError`` from per-item re-discovery is never swallowed.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, patch

from ple import solve as solve_mod
from ple.protocol.session import SessionCancelledError, TaskSessionContext


class _McpFakeSession:
    def __init__(
        self,
        *,
        mcp_servers: list[dict[str, Any]] | None = None,
        context: TaskSessionContext | None = None,
    ) -> None:
        self.task_id = "t-d5-mcp"
        self.instruction = "Coordinate MEP and civil checks via MCP."
        self.workdir = "."  # P2-D5 verification fix F-1: see test_d5_live_guards.py.
        self.mcp_servers = list(mcp_servers or [])
        if context is not None:
            self.context = context
        self.final_message = ""
        self.logs: list[str] = []
        self.files: dict[str, bytes] = {}
        self.done_payloads: list[dict[str, Any]] = []

    def time_left(self) -> float:
        return 600.0

    async def log(self, message: str) -> None:
        self.logs.append(message)

    async def read_file(self, path: str, **kwargs: Any) -> bytes:
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    async def write_file(self, path: str, content: str) -> dict[str, Any]:
        self.files[path] = content.encode("utf-8") if isinstance(content, str) else content
        return {"ok": True}

    async def exec(self, command: str, *, timeout_sec: float | None = None) -> dict[str, Any]:
        return {"exit_code": 0, "output": "", "timed_out": False}

    async def send_done(self, payload: dict[str, Any]) -> None:
        self.done_payloads.append(dict(payload))


@dataclass
class _StubDeliverable:
    path: str = "summary.md"
    format: str = "markdown"
    source_files: list[str] = field(default_factory=list)


@dataclass
class _StubPlan:
    task_id: str = "t-d5-mcp"
    unit_system: str = "SI"
    governing_standard: str = ""
    discipline: str = ""
    deliverables: list[_StubDeliverable] = field(default_factory=lambda: [_StubDeliverable()])
    work_items: list[dict[str, Any]] = field(default_factory=list)
    verification_plan: list[dict[str, Any]] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    generation: dict[str, Any] | None = None


def _open_coverage_report() -> Any:
    class _Gate:
        blocked = False
        reason = ""
        missing_mandatory_requirement_count = 0

    class _Report:
        unresolved_questions: tuple[Any, ...] = ()
        gate = _Gate()
        mapper = None

    return _Report()


def _stub_registry() -> Any:
    class _Decision:
        route = "MODEL"
        solver = None
        reason = "no_match"
        score = 0.0

    class _Reg:
        def dispatch(self, item: Any, task_plan: Any = None) -> Any:
            return _Decision()

    return _Reg()


def test_per_item_discover_uses_work_item_discipline_when_present() -> None:
    async def _run() -> None:
        raw = _McpFakeSession(mcp_servers=[{"name": "mep-srv", "url": "http://mcp"}])
        plan = _StubPlan(
            discipline="electrical",
            work_items=[
                {
                    "id": "W1",
                    "title": "Route chilled water pipe",
                    "description": "Update HVAC routing",
                    "discipline": "hvac",
                    "depends_on": [],
                }
            ],
        )

        discover_calls: list[dict[str, Any]] = []
        task_dispatcher = object()
        item_dispatcher = object()
        seen_worker_mcp: list[tuple[Any, list[Any]]] = []

        async def _fake_discover(session: Any, *, work_item: Any = None, plan_discipline: str = "", **kw: Any) -> Any:
            discover_calls.append({"work_item": work_item, "plan_discipline": plan_discipline})
            if work_item is None:
                return task_dispatcher, [{"name": "mcp_task_tool"}], [], "task catalog"
            return item_dispatcher, [{"name": "mcp_hvac_route"}], [], "hvac catalog"

        async def _fake_agent(
            session: Any, messages: list[dict[str, Any]], tools: list[Any], *args: Any, **kwargs: Any
        ) -> str:
            if kwargs.get("final") is True:
                seen_worker_mcp.append((kwargs.get("mcp"), list(tools)))
                return "W1 done"
            text = "\n".join(str(m.get("content", "")) for m in messages)
            return "PASS" if "engineer's summary" in text else "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", side_effect=_fake_discover),
            patch.object(solve_mod, "_ledger_checkpoint", new=AsyncMock(return_value=({"calculations": []}, []))),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            await solve_mod.solve(raw)

        assert len(discover_calls) == 2
        assert discover_calls[0]["work_item"] is None
        assert discover_calls[1]["work_item"]["id"] == "W1"
        assert discover_calls[1]["plan_discipline"] == "hvac"
        assert seen_worker_mcp[0][0] is item_dispatcher
        assert {"name": "mcp_hvac_route"} in seen_worker_mcp[0][1]
        assert any("source=work_item" in line for line in raw.logs)



    asyncio.run(_run())
def test_per_item_discover_falls_back_to_plan_discipline_when_item_has_none() -> None:
    async def _run() -> None:
        raw = _McpFakeSession(mcp_servers=[{"name": "civil-srv", "url": "http://mcp"}])
        plan = _StubPlan(
            discipline="civil",
            work_items=[
                {"id": "W1", "title": "Check footing settlement", "description": "Geotech", "depends_on": []}
            ],
        )
        discover_calls: list[dict[str, Any]] = []

        async def _fake_discover(session: Any, *, work_item: Any = None, plan_discipline: str = "", **kw: Any) -> Any:
            discover_calls.append({"work_item": work_item, "plan_discipline": plan_discipline})
            return object(), [{"name": "mcp_civil_check"}], [], "catalog"

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            if kwargs.get("final") is True:
                return "W1 done"
            text = "\n".join(str(m.get("content", "")) for m in messages)
            return "PASS" if "engineer's summary" in text else "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", side_effect=_fake_discover),
            patch.object(solve_mod, "_ledger_checkpoint", new=AsyncMock(return_value=({"calculations": []}, []))),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            await solve_mod.solve(raw)

        assert len(discover_calls) == 2
        assert discover_calls[1]["work_item"]["id"] == "W1"
        assert discover_calls[1]["plan_discipline"] == "civil"
        assert any("source=plan" in line for line in raw.logs)



    asyncio.run(_run())
def test_per_item_discover_passes_empty_discipline_when_neither_set() -> None:
    async def _run() -> None:
        raw = _McpFakeSession(mcp_servers=[{"name": "doc-srv", "url": "http://mcp"}])
        plan = _StubPlan(
            discipline="",
            work_items=[
                {"id": "W1", "title": "General document review", "description": "Check doc", "depends_on": []}
            ],
        )
        discover_calls: list[dict[str, Any]] = []

        async def _fake_discover(session: Any, *, work_item: Any = None, plan_discipline: str = "", **kw: Any) -> Any:
            discover_calls.append({"work_item": work_item, "plan_discipline": plan_discipline})
            return object(), [{"name": "mcp_doc_read"}], [], "catalog"

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            if kwargs.get("final") is True:
                return "W1 done"
            text = "\n".join(str(m.get("content", "")) for m in messages)
            return "PASS" if "engineer's summary" in text else "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", side_effect=_fake_discover),
            patch.object(solve_mod, "_ledger_checkpoint", new=AsyncMock(return_value=({"calculations": []}, []))),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            await solve_mod.solve(raw)

        assert len(discover_calls) == 2
        assert discover_calls[1]["plan_discipline"] == ""
        assert any("source=none" in line for line in raw.logs)



    asyncio.run(_run())
def test_per_item_discover_skipped_when_no_mcp_servers() -> None:
    async def _run() -> None:
        raw = _McpFakeSession(mcp_servers=[])
        plan = _StubPlan(
            discipline="civil",
            work_items=[{"id": "W1", "title": "Local calc", "depends_on": []}],
        )
        discover_mock = AsyncMock()

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            if kwargs.get("final") is True:
                return "W1 done"
            text = "\n".join(str(m.get("content", "")) for m in messages)
            return "PASS" if "engineer's summary" in text else "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", new=discover_mock),
            patch.object(solve_mod, "_ledger_checkpoint", new=AsyncMock(return_value=({"calculations": []}, []))),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            await solve_mod.solve(raw)

        discover_mock.assert_not_awaited()



    asyncio.run(_run())
def test_per_item_discover_failure_falls_back_to_task_level_mcp() -> None:
    async def _run() -> None:
        raw = _McpFakeSession(mcp_servers=[{"name": "srv", "url": "http://mcp"}])
        plan = _StubPlan(
            discipline="electrical",
            work_items=[{"id": "W1", "title": "Load flow", "depends_on": []}],
        )
        task_dispatcher = object()
        seen_mcp: list[Any] = []

        async def _flaky_discover(session: Any, *, work_item: Any = None, plan_discipline: str = "", **kw: Any) -> Any:
            if work_item is None:
                return task_dispatcher, [{"name": "mcp_task_fallback"}], [], "catalog"
            raise RuntimeError("transient per-item mcp error")

        async def _fake_agent(
            session: Any, messages: list[dict[str, Any]], tools: list[Any], *args: Any, **kwargs: Any
        ) -> str:
            if kwargs.get("final") is True:
                seen_mcp.append(kwargs.get("mcp"))
                return "W1 done"
            text = "\n".join(str(m.get("content", "")) for m in messages)
            return "PASS" if "engineer's summary" in text else "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", side_effect=_flaky_discover),
            patch.object(solve_mod, "_ledger_checkpoint", new=AsyncMock(return_value=({"calculations": []}, []))),
            patch.object(solve_mod, "_run_independent_verification", new=AsyncMock(return_value=None)),
            patch.object(solve_mod, "ArtifactFinalizer", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            await solve_mod.solve(raw)

        # P4 fix 2: the missing stub deliverable forces bounded VERIFY
        # repair rounds; every worker call still uses the task-level
        # dispatcher fallback.
        assert seen_mcp and all(m is task_dispatcher for m in seen_mcp)
        assert any("keeping task-level MCP tools" in line for line in raw.logs)



    asyncio.run(_run())
def test_per_item_discover_propagates_session_cancelled_error() -> None:
    async def _run() -> None:
        ctx = TaskSessionContext(task_id="t-cancel-mcp", timeout_s=600.0)
        raw = _McpFakeSession(
            mcp_servers=[{"name": "srv", "url": "http://mcp"}],
            context=ctx,
        )
        plan = _StubPlan(
            discipline="electrical",
            work_items=[{"id": "W1", "title": "Load flow", "depends_on": []}],
        )

        async def _cancel_on_item(session: Any, *, work_item: Any = None, plan_discipline: str = "", **kw: Any) -> Any:
            if work_item is None:
                return object(), [], [], ""
            ctx.request_cancel("mcp_cancelled")
            raise SessionCancelledError("cancelled during per-item discovery")

        async def _fake_agent(session: Any, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> str:
            return "{}"

        with (
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_open_coverage_report()),
            patch.object(solve_mod, "parse_plan", return_value=(plan, [])),
            patch.object(solve_mod, "render_plan", return_value="Plan"),
            patch.object(solve_mod, "get_default_registry", return_value=_stub_registry()),
            patch.object(solve_mod, "_discover_mcp", side_effect=_cancel_on_item),
            patch.object(solve_mod, "agent", side_effect=_fake_agent),
        ):
            result = await solve_mod.solve(raw)

        assert ctx.done_sent is True
        assert len(raw.done_payloads) == 1
        assert raw.done_payloads[0]["status"] == "cancelled"
        assert "cancelled" in result.lower()

    asyncio.run(_run())
