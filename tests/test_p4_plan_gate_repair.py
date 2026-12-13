"""P4 fix: plan coverage gate repair loop + degrade-to-execute.

T24 pilot failure: 7 of 8 auto-extracted mandatory requirements were
unmapped, the FSM went PLAN -> FINALIZE, and the task scored 0 with
empty deliverables. The gate must now (1) show the planner the
mandatory list up front, (2) feed unmapped items back for bounded
plan repair, and (3) degrade to execute-with-limitation rather than
finalize an empty task.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import fake_session

fake_session.ensure_env()

import ple.agent as agent_mod  # noqa: E402
from ple.planner.requirements import compile_requirements_and_coverage  # noqa: E402
from ple.solve import solve  # noqa: E402

TASK = "Produce report.xlsx and summary.pdf for the heat rejection study."


def _reply(content=None, tool_calls=None):
    message = SimpleNamespace(
        content=content,
        tool_calls=tool_calls or [],
        model_dump=lambda exclude_none=True: {
            "role": "assistant",
            **({"content": content} if content is not None else {}),
            **({"tool_calls": tool_calls} if tool_calls else {}),
        },
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=message,
            finish_reason="tool_calls" if tool_calls else "stop",
        )],
        usage=None,
    )


def _tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        outer = self

        class _Completions:
            async def create(self, **kwargs):
                outer.calls.append(kwargs)
                if not outer.script:
                    raise AssertionError("model called more than scripted")
                return outer.script.pop(0)

        self.chat = SimpleNamespace(completions=_Completions())


def _plan_json(deliverables, work_items=None):
    return "```json\n" + json.dumps({
        "task_id": None,
        "deliverables": deliverables,
        "work_items": work_items or [],
        "method": "compute then write deliverables",
        "assumptions": [],
        "unresolved_questions": [],
    }) + "\n```"


UNMAPPED_PLAN = _plan_json([{
    "path": "notes.md",
    "format": "md",
    "required_sections": ["Notes"],
    "verification": "notes exist",
    "source_files": [],
}])

MAPPED_PLAN = _plan_json([
    {
        "path": "report.xlsx",
        "format": "xlsx",
        "required_sections": ["Results"],
        "verification": "report.xlsx exists with Results",
        "source_files": [],
    },
    {
        "path": "summary.pdf",
        "format": "pdf",
        "required_sections": ["Summary"],
        "verification": "summary.pdf exists with Summary",
        "source_files": [],
    },
])


class TestPlanGateRepair(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_client = agent_mod.client

    def tearDown(self):
        agent_mod.client = self._old_client
        self._tmp.cleanup()

    def _run(self, script):
        session = fake_session.FakeSession(self.root, instruction=TASK)
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        return session, final

    def test_gate_repair_round_maps_requirements_and_executes(self):
        script = [
            _reply(content=UNMAPPED_PLAN),
            _reply(content=MAPPED_PLAN),  # gate repair reply
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "report.xlsx", "content": "xlsx-bytes"},
            )]),
            _reply(tool_calls=[_tool_call(
                "c2", "write_file",
                {"path": "summary.pdf", "content": "pdf-bytes"},
            )]),
            _reply(content="Delivered report.xlsx and summary.pdf."),
            _reply(content="PASS"),
        ]
        session, final = self._run(script)
        logs = " ".join(session.logs)
        self.assertIn("plan gate repair 1/2", logs)
        self.assertNotIn("degrading to execute", logs)
        self.assertTrue((self.root / "report.xlsx").exists())
        self.assertTrue((self.root / "summary.pdf").exists())
        self.assertIn("Delivered report.xlsx", final)
        # Planner saw the mandatory list up front.
        planner_text = agent_mod.client.calls[0]["messages"][1]["content"]
        self.assertIn("Mandatory requirements (coverage gate)", planner_text)
        self.assertIn("report.xlsx", planner_text)
        # Repair prompt named the unmapped requirements.
        repair_text = json.dumps(agent_mod.client.calls[1]["messages"])
        self.assertIn("coverage gate", repair_text)
        self.assertIn("REQ-", repair_text)

    def test_gate_still_blocked_degrades_to_execute_with_limitation(self):
        script = [
            _reply(content=UNMAPPED_PLAN),
            _reply(content=UNMAPPED_PLAN),  # repair: no improvement
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "notes.md", "content": "# Notes\n\nwork done\n"},
            )]),
            _reply(content="Delivered notes.md."),
            _reply(content="PASS"),
        ]
        session, final = self._run(script)
        logs = " ".join(session.logs)
        self.assertIn("degrading to execute with limitation", logs)
        self.assertTrue((self.root / "notes.md").exists())
        self.assertIn("Limitation (plan coverage gate", final)
        self.assertIn("Delivered notes.md", final)
        # Worker was handed the unmapped requirements explicitly.
        worker_text = json.dumps(agent_mod.client.calls[2]["messages"])
        self.assertIn("did not map", worker_text)

    def test_mapping_uses_work_item_description_and_sections(self):
        plan = {
            "deliverables": [{
                "path": "out.md",
                "format": "md",
                "required_sections": ["Heat rejection life cycle cost"],
                "verification": "exists",
            }],
            "work_items": [{
                "id": "W1",
                "title": "Compute",
                "description": "heat rejection life cycle cost analysis",
            }],
        }
        report = compile_requirements_and_coverage(
            "Must compute heat rejection life cycle cost. "
            "Produce out.md.",
            plan,
        )
        self.assertFalse(report.gate.blocked, report.gate.reason)


if __name__ == "__main__":
    unittest.main()
