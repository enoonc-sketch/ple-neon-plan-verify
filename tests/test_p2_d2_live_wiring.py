"""Live-path tests for the P2-D2 solver registry wiring in
``ple/solve.py::_run_staged`` (taskbook §三.2).

The model client is stubbed (no network, no key) and the session is the
real ``FakeSession`` backed by a temporary directory, following
``tests/test_stages.py``. These tests prove the wiring — the staged flow
asks the registry FIRST per work item, a matched solver with structured
inputs runs the REAL solver (T28 ``solve_t28_seismic``,
T14 ``solve_footing_settlement`` via the dict->dataclass adapter), the
result lands in the ledger with evidence_ids, the model worker is
never called for solver items, and unmatched / input-less items fall
back to the model worker explicitly. Solver outputs are recorded as
``draft`` calculations: they still pass through the VERIFY stage
(verifier.py + UnifiedCritic), never exempted.

Test data: the T28 input is the canonical baseline from
``tests/t28/test_seismic_t28.py``; the T14 config is the canonical
config from ``tests/t14/test_t14_settlement.py`` written as a JSON-style
dict (the form a planner would emit). No task answers are embedded.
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
from ple.plan_schema import TaskPlan  # noqa: E402
from ple.solve import _run_staged  # noqa: E402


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


def _tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


def _worker_ledger():
    """Minimal valid ledger a fallback worker stage writes.

    Without it the post-stage checkpoint reports E_LEDGER_EMPTY and
    spends a repair round, which would mask the fallback assertion.
    """
    from ple.engineering import ledger as ledger_mod

    led = ledger_mod.empty_ledger(
        "T-REG", unit_system="us", governing_standard="IEEE 399"
    )
    led["evidence"].append(
        ledger_mod.new_evidence("EV-1", "input.pdf", page_or_sheet="p. 1")
    )
    led["parameters"]["v_nom"] = ledger_mod.new_parameter(
        "v_nom", 480.0, "V", "source", evidence_ids=["EV-1"]
    )
    return led


def _t28_data():
    """Canonical T28 baseline input (plain JSON dict)."""
    return {
        "code": {
            "asce7_edition": "7-16",
            "risk_cat": "II",
            "ie": 1.0,
            "site_class": "D",
            "ss": 1.25,
            "s1": 0.45,
            "tl_s": 8.0,
        },
        "system": {
            "name": "Special Reinforced Masonry Shear Walls",
            "R": 5.0,
            "omega_0": 2.5,
            "cd": 3.5,
            "rho": 1.0,
            "ct_si": 0.0488,
            "x_exp": 0.75,
        },
        "geometry": {
            "len_x_m": 40.0,
            "wid_y_m": 24.0,
            "h_n_m": 7.5,
            "parapet_h_m": 1.0,
            "diaphragm_type": "Flexible",
        },
        "masses": {
            "roof_dl_kpa": 1.20,
            "snow_pf_kpa": 1.60,
            "storage_ll_kpa": 0.0,
            "ext_wall_wt_kpa": 2.80,
            "point_equip": [{"id": "RTU-1", "wt_kn": 65.0, "x_m": 15.0, "y_m": 12.0}],
        },
        "shear_walls": [
            {"id": "SW-W", "dir": "Y", "x_m": 0.0, "y_m": 12.0,
             "len_m": 20.0, "trib_facade_len_m": 24.0, "rel_k": 1.0},
            {"id": "SW-E", "dir": "Y", "x_m": 40.0, "y_m": 12.0,
             "len_m": 20.0, "trib_facade_len_m": 24.0, "rel_k": 1.0},
            {"id": "SW-S", "dir": "X", "x_m": 20.0, "y_m": 0.0,
             "len_m": 32.0, "trib_facade_len_m": 40.0, "rel_k": 1.0},
            {"id": "SW-N", "dir": "X", "x_m": 20.0, "y_m": 24.0,
             "len_m": 32.0, "trib_facade_len_m": 40.0, "rel_k": 1.0},
        ],
    }


def _t14_cfg_dict():
    """Canonical T14 config as a JSON-style dict (planner-shaped input)."""
    return {
        "footing": {
            "B_m": 3.0, "L_m": 3.0, "Df_m": 1.5, "rigid": True,
            "p_sustained_kn": 1800.0, "q_gross_kpa": 200.0, "q_net_kpa": None,
        },
        "gwt_depth_m": 1.5,
        "layers": [
            {"name": "Sand Fill", "z_top_m": 0.0, "z_bot_m": 1.5,
             "gamma_kpa_m": 18.5, "gamma_sat_kpa_m": 19.5, "compressible": False},
            {"name": "Soft-Med Clay", "z_top_m": 1.5, "z_bot_m": 9.5,
             "gamma_kpa_m": 17.5, "gamma_sat_kpa_m": 18.2, "compressible": True,
             "e0": 0.92, "cc": 0.30, "cr": 0.05, "is_modified_ratio": False,
             "ocr_mode": "constant_sigma_p", "sigma_p_kpa": 85.0,
             "cv_m2_yr": 1.8, "drainage": "double", "eu_kpa": 12000.0,
             "nu_u": 0.5},
        ],
        "max_total_mm": 25.4,
        "stress_method": "Boussinesq_center",
    }


def _plan_with_items(items, discipline="structural", standard="ASCE 7"):
    return TaskPlan(
        deliverables=[],
        task_id="T-REG",
        discipline=discipline,
        governing_standard=standard,
        work_items=items,
        verification_plan=[],
    )


class TestRegistryLiveWiring(unittest.TestCase):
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

    def _run(self, session, plan):
        return asyncio.run(_run_staged(
            session, "registry live wiring test", plan, "",
            worker_tools=[], guard=None, dispatcher=None, mcp_defs=[],
            worker_note="", until=lambda share: 0,
            time_for=lambda wrap_up: True,
            budget=None, requirement_mapper=None,
        ))

    def test_solver_items_run_real_solvers_and_skip_model_worker(self):
        """W1 (T28) + W2 (T14) run the real solvers; W3 uses the worker.

        The model is called exactly twice: once for the W3 worker stage
        and once for the auditor. Solver items never reach the model.
        """
        plan = _plan_with_items([
            {
                "id": "W1",
                "title": "Calculate seismic base shear",
                "description": "Perform seismic_load check per ASCE 7-22",
                "depends_on": [],
                "solver_inputs": {"data": _t28_data()},
            },
            {
                "id": "W2",
                "title": "Compute clay footing consolidation settlement",
                "description": "Verify footing_settlement across clay sublayers",
                "depends_on": [],
                # Per-item discipline: the plan discipline ("structural")
                # would hard-gate the geotech solver out. Canonical
                # work_items carry no discipline field, so a
                # single-discipline plan can only dispatch its own
                # discipline's solvers (see report gap G-2).
                "discipline": "civil_geotech",
                "solver_inputs": {"cfg": _t14_cfg_dict(), "dz_m": 0.25},
            },
            {
                "id": "W3",
                "title": "Write executive summary memo",
                "description": "Summarize project scope and review notes.",
                "depends_on": [],
            },
        ])
        agent_mod.client = FakeClient([
            _reply(content="W3 done: memo written."),
            _reply(content="PASS"),
        ])
        session = self._session("registry live wiring test")
        summary = self._run(session, plan)
        logs = " ".join(session.logs)

        # The model was called exactly twice (W3 worker + auditor):
        # solver items never reached the model worker.
        self.assertEqual(
            len(agent_mod.client.chat.completions.calls), 2,
            "solver items must not call the model worker",
        )

        # Registry-first routing is logged for every item.
        self.assertIn("registry: W1 solved by structural.seismic.t28", logs)
        self.assertIn(
            "registry: W2 solved by civil_geotech.settlement.t14", logs
        )
        self.assertIn(
            "registry: no solver for W3 (no_matching_solver); model worker",
            logs,
        )

        # Solver results are in the container ledger with evidence_ids.
        ledger = json.loads(
            (self.root / "engineering_ledger.json").read_text()
        )
        ev_ids = {
            entry.get("evidence_id")
            for entry in ledger["evidence"]
            if isinstance(entry, dict)
        }
        self.assertTrue(
            any(e.startswith("ev_solver_t28_W1_") for e in ev_ids),
            f"T28 evidence missing: {sorted(ev_ids)}",
        )
        self.assertTrue(
            any(e.startswith("ev_solver_t14_W2_") for e in ev_ids),
            f"T14 evidence missing: {sorted(ev_ids)}",
        )
        calcs = {
            calc.get("calc_id"): calc
            for calc in ledger["calculations"]
            if isinstance(calc, dict)
        }
        self.assertIn("solver-t28-W1", calcs)
        self.assertIn("solver-t14-W2", calcs)
        # Real solver numbers, not stubs: T28 base shear from the real
        # baseline input and T14 total settlement (188.25 mm, the
        # measured canonical value). (600.0 is the D2 unit test's stub
        # value, NOT the real solver's answer.)
        self.assertAlmostEqual(
            calcs["solver-t28-W1"]["output"]["base_shear_kn"]["value"],
            537.7666666666667,
        )
        self.assertEqual(
            calcs["solver-t14-W2"]["output"]["s_total_mm"]["value"],
            188.25,
        )
        # Draft status: solver output is real work, still awaiting the
        # VERIFY stage (never exempted).
        self.assertEqual(calcs["solver-t28-W1"]["status"], "draft")
        self.assertEqual(calcs["solver-t14-W2"]["status"], "draft")

        # The staged summary discloses the solver routing.
        self.assertIn("solved by registry solver structural.seismic.t28", summary)
        self.assertIn(
            "solved by registry solver civil_geotech.settlement.t14", summary
        )
        self.assertIn("requires verifier.py + UnifiedCritic review", summary)

    def test_matched_solver_without_inputs_falls_back_to_model_worker(self):
        """T03 matches the registry but has no structured inputs.

        The item must fall back to the model worker explicitly (never
        silently skipped), and the fallback reason is logged.
        """
        plan = _plan_with_items([
            {
                "id": "W1",
                "title": "Run Newton-Raphson power flow and bus voltage study",
                "description": "Execute power_flow and build ybus for bus voltage check",
                "depends_on": [],
            },
        ], discipline="electrical", standard="IEEE 399")
        agent_mod.client = FakeClient([
            _reply(tool_calls=[_tool_call(
                "c1", "write_file",
                {"path": "engineering_ledger.json",
                 "content": json.dumps(_worker_ledger())},
            )]),
            _reply(content="W1 done: power flow memo written."),
            _reply(content="PASS"),
        ])
        session = self._session("registry fallback test")
        summary = self._run(session, plan)
        logs = " ".join(session.logs)

        self.assertIn(
            "registry: solver electrical.power_flow.t03 matched for W1 "
            "but no structured solver_inputs; falling back to model worker",
            logs,
        )
        # The worker ran (model called three times: worker tool call,
        # worker summary, auditor).
        self.assertEqual(
            len(agent_mod.client.chat.completions.calls), 3,
        )
        self.assertIn("W1 done: power flow memo written.", summary)
        # No solver evidence was recorded for the fallback item.
        ledger = json.loads(
            (self.root / "engineering_ledger.json").read_text()
        )
        self.assertEqual(
            [e for e in ledger["evidence"]
             if str(e.get("evidence_id", "")).startswith("ev_solver_")],
            [],
        )

    def test_solver_calc_excluded_from_arbitration(self):
        """Two unrelated solver calcs must not block the finalize gate.

        Arbitration compares two independent paths for the SAME
        quantity; pairing unrelated solver outputs always "disagrees"
        (every unshared name fails), so solver calcs are excluded from
        pairwise arbitration. The gate must allow with no blockers.
        """
        plan = _plan_with_items([
            {
                "id": "W1",
                "title": "Calculate seismic base shear",
                "description": "Perform seismic_load check per ASCE 7-22",
                "depends_on": [],
                "solver_inputs": {"data": _t28_data()},
            },
            {
                "id": "W2",
                "title": "Compute clay footing consolidation settlement",
                "description": "Verify footing_settlement across clay sublayers",
                "depends_on": [],
                "discipline": "civil_geotech",
                "solver_inputs": {"cfg": _t14_cfg_dict(), "dz_m": 0.25},
            },
        ])
        agent_mod.client = FakeClient([_reply(content="PASS")])
        session = self._session("registry arbitration test")
        self._run(session, plan)
        logs = " ".join(session.logs)
        self.assertIn("arbitration: 0 pair(s)", logs)
        self.assertIn("finalize gate: allow=True", logs)


if __name__ == "__main__":
    unittest.main()
