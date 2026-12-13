"""P4 fix 2: staged VERIFY crash, deliverable anchoring, stub repair.

T19/T27 pilots scored 0 with empty artifacts: (1) the staged path
never assigned ``work`` so the VERIFY fix loop raised
UnboundLocalError; (2) T27 wrote submission.zip to a wrong directory;
(3) T19 left solution.py a stub and never generated model.ifc, yet
the run ended without a repair round.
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
from ple.solve import _deliverable_gaps, solve  # noqa: E402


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


def _plan(deliverables, work_items=None):
    return "```json\n" + json.dumps({
        "task_id": None,
        "deliverables": deliverables,
        "work_items": work_items or [],
        "method": "write deliverables",
        "assumptions": [],
        "unresolved_questions": [],
    }) + "\n```"


class TestDeliverableAnchor(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_client = agent_mod.client

    def tearDown(self):
        agent_mod.client = self._old_client
        self._tmp.cleanup()

    def test_misplaced_deliverable_is_rescued(self):
        wrong = self.root / "output" / "submission.zip"
        wrong.parent.mkdir(parents=True)
        wrong.write_bytes(b"zip-bytes")
        plan = SimpleNamespace(deliverables=[
            SimpleNamespace(path="task/output/submission.zip"),
        ])
        session = fake_session.FakeSession(self.root, instruction="t")
        gaps = asyncio.run(_deliverable_gaps(session, plan))
        self.assertEqual(gaps, [])
        self.assertEqual(
            (self.root / "task/output/submission.zip").read_bytes(),
            b"zip-bytes",
        )
        self.assertIn("deliverable rescue", " ".join(session.logs))

    def test_missing_and_stub_are_gaps(self):
        (self.root / "solution.py").write_text(
            "def solve():\n    raise NotImplementedError  # TODO\n")
        plan = SimpleNamespace(deliverables=[
            SimpleNamespace(path="model.ifc"),
            SimpleNamespace(path="solution.py"),
        ])
        session = fake_session.FakeSession(self.root, instruction="t")
        gaps = asyncio.run(_deliverable_gaps(session, plan))
        self.assertEqual(len(gaps), 2)
        self.assertIn("model.ifc", gaps[0])
        self.assertIn("stub", gaps[1])

    def test_missing_deliverable_forces_repair_despite_pass(self):
        plan = _plan([{
            "path": "model.ifc", "format": "ifc",
            "required_sections": ["Model"], "verification": "exists",
            "source_files": [],
        }])
        script = [
            _reply(content=plan),
            _reply(content="Ledger only; model not generated."),
            _reply(content="PASS"),  # verifier passes, gap must force fix
            _reply(tool_calls=[_tool_call("c1", "write_file", {
                "path": "model.ifc",
                "content": "ISO-10303-21;\nHEADER;\nENDSEC;\n",
            })]),
            _reply(content="Generated model.ifc."),
            _reply(content="PASS"),
            _reply(content="PASS"),
            _reply(content="PASS"),
        ]
        session = fake_session.FakeSession(
            self.root, instruction="Produce model.ifc.")
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertTrue((self.root / "model.ifc").exists())
        self.assertTrue(final)
        self.assertIn(
            "deliverable gaps (deterministic)", " ".join(session.logs))

    def test_staged_verify_fix_round_does_not_crash(self):
        plan = _plan(
            [{
                "path": "report.md", "format": "md",
                "required_sections": ["Findings"],
                "verification": "file exists", "source_files": [],
            }],
            work_items=[{
                "id": "W1", "title": "Write the report",
                "description": "Write report.md.",
            }],
        )
        script = [
            _reply(content=plan),
            _reply(tool_calls=[_tool_call("c1", "write_file", {
                "path": "report.md",
                "content": "# Report\n\n## Findings\n\nok.\n",
            })]),
            _reply(content="W1 done."),
            _reply(content="Ledger noted."),       # ledger repair round
            _reply(content="PASS"),                # auditor
            _reply(content="Gap: add a conclusion."),  # verifier
            _reply(tool_calls=[_tool_call("c2", "write_file", {
                "path": "report.md",
                "content": "# Report\n\n## Findings\n\nok.\n\n"
                           "## Conclusion\n\ndone.\n",
            })]),
            _reply(content="Added conclusion."),
            _reply(content="PASS"),                # verifier again
        ]
        session = fake_session.FakeSession(
            self.root, instruction="Write report.md.")
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        self.assertIn("Conclusion", (self.root / "report.md").read_text())
        self.assertIn("Added conclusion", final)


if __name__ == "__main__":
    unittest.main()
