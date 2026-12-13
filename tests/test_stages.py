"""End-to-end tests for the Phase 3 staged `solve()` flow (Rev 3.0
Appendix B, sections 4.2, 6.2-6.4, 7.3, 11.1-11.3, 12.2-12.4, 13.1-13.3).

The model client is stubbed (no network, no key): a scripted fake
returns canned planner / stage / auditor / verifier replies, while the
session is the real `FakeSession` backed by a temporary directory.
These tests prove the wiring -- fresh conversation per work item,
ledger checkpoints with one repair round, calculation replay,
programmatic generation from the ledger, critic + arbitration +
finalize gate, and the fresh-context auditor -- not model behavior.

The staged plan uses synthetic hand-computed values only (velocity
pressure qz = 0.00256 * 115^2 = 33.856 psf); no task answers are
embedded anywhere.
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
from ple.config import (  # noqa: E402
    CHECK_SHARE,
    FINALIZE_SHARE,
    PLAN_SHARE,
    VERIFY_SHARE,
    WORK_SHARE,
    wrap_up_sec,
)
from ple.solve import solve  # noqa: E402


class FakeMessage:
    """A stub OpenAI chat message with a working `model_dump`."""

    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []

    def model_dump(self, exclude_none=True):
        out = {"role": "assistant"}
        if self.content is not None:
            out["content"] = self.content
        if self.tool_calls:
            out["tool_calls"] = self.tool_calls
        return out


def _reply(content=None, tool_calls=None):
    message = FakeMessage(content, tool_calls)
    finish = "tool_calls" if tool_calls else "stop"
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=None,
    )


def _tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


class FakeCompletions:
    """Scripted `chat.completions`: pops one canned reply per call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.index = 0

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.index >= len(self.script):
            raise AssertionError("model called more times than scripted")
        reply = self.script[self.index]
        self.index += 1
        return reply


class FakeClient:
    """Stub for `ple.agent.client`."""

    def __init__(self, script):
        self.chat = SimpleNamespace(completions=FakeCompletions(script))


CALC_SCRIPT = (
    "import json\n"
    "inputs = json.load(open('inputs.json'))\n"
    "v = inputs['wind_speed']['value']\n"
    "qz = 0.00256 * v ** 2\n"
    "print(json.dumps({'qz': {'value': qz, 'unit': 'psf'}}))\n"
)


def _w1_ledger():
    """Ledger after stage W1: source parameter + register, no calc yet."""
    return {
        "version": 1,
        "task_id": None,
        "unit_system": "us",
        "governing_standard": "ASCE/SEI 7-16",
        "evidence": [{
            "evidence_id": "EV-1",
            "source_path": "wind.pdf",
            "page_or_sheet": "p. 3",
        }],
        "parameters": {
            "wind_speed": {
                "name": "wind_speed",
                "value": 115,
                "unit": "mph",
                "provenance": "source",
                "evidence_ids": ["EV-1"],
                "calc_id": None,
                "assumption": False,
                "uncertainty": None,
                "validation_status": "validated",
                "notes": None,
                "per_scenario": {"S1": 115, "S2": 120},
            },
        },
        "calculations": [],
        "scenarios": [
            {"scenario_id": "S1"},
            {"scenario_id": "S2"},
        ],
        "register": [
            {
                "document": "ASCE/SEI 7-16",
                "clause": "26.10",
                "requirement": "velocity pressure",
                "value": 28.75,
                "units": "psf",
                "items": ["wind-pressure"],
            },
            {
                "document": "ASCE/SEI 7-16",
                "clause": "27.4",
                "requirement": "shear capacity",
                "value": 618.88,
                "units": "kip",
                "items": ["shear-check"],
            },
        ],
        "deliverables": {"report.md": ["wind_speed"]},
        "unresolved_questions": [],
        "risks": [],
    }


def _w2_ledger():
    """Ledger after stage W2: the velocity-pressure calculation added."""
    ledger = _w1_ledger()
    ledger["calculations"] = [{
        "calc_id": "calc-1",
        "method": "analytic",
        "inputs": ["wind_speed"],
        "equations_or_reference": ["ASCE 7-16 Eq. 26.10-1"],
        "code_path": "calc.py",
        "runtime": "python3",
        "output": {"qz": {"value": 33.856, "unit": "psf"}},
        "unit_check": "pass",
        "independent_check": None,
        "tolerances": {"abs_tol": 0.01, "rel_tol": 0.01},
        "status": "verified",
    }]
    return ledger


def _staged_plan_json():
    return (
        "```json\n"
        + json.dumps({
            "task_id": None,
            "discipline": "structural",
            "objective": "Compute velocity pressure per scenario.",
            "governing_standard": "ASCE/SEI 7-16",
            "unit_system": "us",
            "risk_level": "low",
            "work_items": [
                {"id": "W1", "title": "Freeze parameters and register",
                 "description": "Read wind.pdf into the ledger."},
                {"id": "W2", "title": "Compute velocity pressure",
                 "description": "One value per scenario.",
                 "depends_on": ["W1"]},
            ],
            "verification_plan": [
                {"key": "wind-pressure", "scope": "scenario"},
                {"key": "shear-check", "scope": "model"},
            ],
            "generation": {
                "outputs": [{
                    "path": "report.md",
                    "format": "md",
                    "title": "Results",
                    "tables": [{
                        "name": "pressures",
                        "columns": ["Scenario", "qz (psf)"],
                        "rows": [["S1", {
                            "ledger": "calculations[0].output.qz",
                        }]],
                    }],
                    "sections": [{
                        "title": "Results",
                        "text": "Velocity pressure qz is "
                                "{ledger:calculations[0].output.qz}.",
                    }],
                }]
            },
            "deliverables": [{
                "path": "report.md",
                "format": "md",
                "required_sections": ["Results"],
                "verification": "file exists and contains Results",
                "source_files": ["wind.pdf"],
            }],
            "method": "ASCE 7-16 velocity pressure, per scenario.",
            "assumptions": [],
            "unresolved_questions": [],
        })
        + "\n```"
    )


class TestStagedFlow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_client = agent_mod.client

    def tearDown(self):
        agent_mod.client = self._old_client
        self._tmp.cleanup()

    def _session(self, instruction, **kwargs):
        return fake_session.FakeSession(
            self.root, instruction=instruction, **kwargs
        )

    def test_staged_end_to_end_with_generation(self):
        """Two stages -> replay -> generation -> critic -> auditor.

        Every number in the generated report comes from the ledger:
        the report must contain the replayed qz value 33.856.
        """
        (self.root / "wind.pdf").write_text("task input\n")
        session = self._session(
            "Compute velocity pressure per ASCE 7-16 for scenarios "
            "S1 and S2, and deliver report.md."
        )
        script = [
            _reply(content=_staged_plan_json()),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "engineering_ledger.json",
                 "content": json.dumps(_w1_ledger())},
            )]),
            _reply(content="W1 done: parameters frozen, 2 scenarios, "
                           "2 register rows."),
            _reply(tool_calls=[_tool_call(
                "c2", "write_file",
                {"path": "calc.py", "content": CALC_SCRIPT},
            )]),
            _reply(tool_calls=[_tool_call(
                "c3", "write_file",
                {"path": "engineering_ledger.json",
                 "content": json.dumps(_w2_ledger())},
            )]),
            _reply(content="W2 done: qz 33.856 psf, calc-1 verified."),
            _reply(content="PASS"),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        logs = " ".join(session.logs)

        # The ledger survived both stages and carries the calculation.
        ledger = json.loads(
            (self.root / "engineering_ledger.json").read_text())
        self.assertEqual(len(ledger["calculations"]), 1)
        self.assertEqual(
            ledger["calculations"][0]["output"]["qz"]["value"], 33.856)

        # The report was generated from the ledger, not hand-typed.
        report = (self.root / "report.md").read_text()
        self.assertIn("33.856", report)
        self.assertIn("Results", report)

        # Every gate ran and passed cleanly.
        self.assertIn("ledger checkpoint W1: 0 errors, 0 warnings", logs)
        self.assertIn("ledger checkpoint W2: 0 errors, 0 warnings", logs)
        self.assertIn("calc replay: 1 reproduced, 0 failed", logs)
        self.assertIn("generation: 1 files, 0 fallbacks, 0 errors", logs)
        self.assertIn("critic: 0 finding(s)", logs)
        self.assertIn("auditor: PASS", logs)
        self.assertIn("finalize gate: allow=True", logs)

        # The final message is honest and complete.
        self.assertIn("- report.md: PASS", final)
        self.assertIn("All deliverables passed their final checks.", final)
        self.assertIn("Staged run", final)

        # Each stage ran in its own fresh conversation: the second
        # stage's user message carries no W1 history.
        stage2_call = agent_mod.client.chat.completions.calls[3]
        stage2_text = json.dumps(stage2_call["messages"])
        self.assertIn("W2", stage2_text)
        self.assertNotIn("W1 done", stage2_text)

    def test_missing_ledger_is_disclosed_not_hidden(self):
        """A stage that leaves the ledger empty: the checkpoint fails
        (empty ledger + uncovered check family), the repair round runs,
        and the final message discloses the gaps instead of claiming
        a pass on unverified work (Rev 3.0 section 4.3)."""
        (self.root / "input.txt").write_text("input data\n")
        session = self._session("Write report.md.")
        plan = (
            "```json\n"
            + json.dumps({
                "task_id": None,
                "work_items": [
                    {"id": "W1", "title": "Write the report",
                     "description": "Write report.md."},
                ],
                "verification_plan": [
                    {"key": "findings-check", "scope": "model"},
                ],
                "deliverables": [{
                    "path": "report.md",
                    "format": "md",
                    "required_sections": ["Findings"],
                    "verification": "file exists",
                    "source_files": [],
                }],
                "method": "write it",
                "assumptions": [],
                "unresolved_questions": [],
            })
            + "\n```"
        )
        script = [
            _reply(content=plan),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "report.md",
                 "content": "# Report\n\n## Findings\n\nok.\n"},
            )]),
            _reply(content="Wrote report.md."),
            # Repair round: the model still does not write a ledger.
            _reply(content="Ledger noted; nothing further to add."),
            _reply(content="PASS"),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        logs = " ".join(session.logs)

        self.assertIn("ledger checkpoint W1: 2 errors, 0 warnings", logs)
        self.assertIn("ledger checkpoint W1 after repair: "
                      "2 errors, 0 warnings", logs)
        self.assertIn("E_LEDGER_EMPTY", final)
        self.assertIn("V_REGISTER_COVERAGE", final)
        self.assertIn("no arbitration evidence", final)
        # The deliverable itself still passed its file checks.
        self.assertIn("- report.md: PASS", final)

    def test_staged_plan_without_generation_still_verifies(self):
        """Work items without a generation spec: the worker writes the
        deliverable itself; replay and critic still run."""
        (self.root / "input.txt").write_text("input data\n")
        session = self._session("Write report.md.")
        plan = (
            "```json\n"
            + json.dumps({
                "task_id": None,
                "work_items": [
                    {"id": "W1", "title": "Write the report",
                     "description": "Write report.md."},
                ],
                "deliverables": [{
                    "path": "report.md",
                    "format": "md",
                    "required_sections": ["Findings"],
                    "verification": "file exists",
                    "source_files": [],
                }],
                "method": "write it",
                "assumptions": [],
                "unresolved_questions": [],
            })
            + "\n```"
        )
        script = [
            _reply(content=plan),
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "engineering_ledger.json",
                 "content": json.dumps(_w1_ledger())},
            )]),
            _reply(tool_calls=[_tool_call(
                "c2", "write_file",
                {"path": "report.md",
                 "content": "# Report\n\n## Findings\n\nok.\n"},
            )]),
            _reply(content="W1 done: report written."),
            _reply(content="PASS"),
            _reply(content="PASS"),
        ]
        agent_mod.client = FakeClient(script)
        final = asyncio.run(solve(session))
        logs = " ".join(session.logs)
        self.assertIn("ledger checkpoint W1: 0 errors, 0 warnings", logs)
        self.assertIn("calc replay: 0 reproduced, 0 failed", logs)
        self.assertIn("critic: 0 finding(s)", logs)
        self.assertIn("- report.md: PASS", final)


class TestLedgerCheckpoint(unittest.TestCase):
    def test_missing_file_reports_e_ledger_missing(self):
        import tempfile

        from ple.plan_schema import TaskPlan
        from ple.solve import _ledger_checkpoint

        with tempfile.TemporaryDirectory() as tmp:
            session = fake_session.FakeSession(
                Path(tmp), instruction="x")
            plan = TaskPlan(deliverables=[])
            ledger, issues = asyncio.run(
                _ledger_checkpoint(session, plan))
            self.assertIsNone(ledger)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["code"], "E_LEDGER_MISSING")
            self.assertEqual(issues[0]["severity"], "error")

    def test_empty_ledger_is_an_error(self):
        import tempfile

        from ple.plan_schema import TaskPlan
        from ple.solve import _ledger_checkpoint, _seed_ledger

        with tempfile.TemporaryDirectory() as tmp:
            session = fake_session.FakeSession(
                Path(tmp), instruction="x")
            plan = TaskPlan(deliverables=[])
            asyncio.run(session.write_file(
                "engineering_ledger.json",
                json.dumps(_seed_ledger(plan))))
            _, issues = asyncio.run(_ledger_checkpoint(session, plan))
            codes = [i["code"] for i in issues]
            self.assertIn("E_LEDGER_EMPTY", codes)


class TestStageBudget(unittest.TestCase):
    def test_budget_shares_add_up(self):
        # Rev 3.0 section 7.3: parse 8-12% / work 55-65% /
        # verify+fix 15-22% / finalize 8-12%.
        self.assertAlmostEqual(
            PLAN_SHARE + WORK_SHARE + VERIFY_SHARE + FINALIZE_SHARE,
            1.0,
        )
        self.assertEqual(CHECK_SHARE, VERIFY_SHARE + FINALIZE_SHARE)
        self.assertTrue(0.08 <= PLAN_SHARE <= 0.12)
        self.assertTrue(0.55 <= WORK_SHARE <= 0.65)
        self.assertTrue(0.15 <= VERIFY_SHARE <= 0.22)
        self.assertTrue(0.08 <= FINALIZE_SHARE <= 0.12)

    def test_wrap_up_reserve(self):
        # Rev 3.0 section 7.3: max(min_wrap_up_sec, 6% of initial).
        self.assertEqual(wrap_up_sec(None), 240)
        self.assertEqual(wrap_up_sec(1000), 240)
        self.assertEqual(wrap_up_sec(10000), 600)
        self.assertEqual(wrap_up_sec(21600), 1296)


if __name__ == "__main__":
    unittest.main()
