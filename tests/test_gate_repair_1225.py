"""Regression tests 2026-12-25: gate-repair non-convergence (1224).

Root causes from batch-1224 (T25 gate 12->2->2, T29 8->8, T15 no
gate/final lines at all):
1. Repair rounds read _harness/spec.json + generate.py and reran
   run_generate.py guessing -- the anti-spec rule only appeared for
   rubric/content codes and the header said "before regenerating".
   Fix: strict rules up front for every code + worker write guard
   on _harness/.
2. Gate log lines carried only error counts. Fix: _log_gate_issues
   logs every error item (code + location + message), chunked.
3. T15 plan rejected whole because generation.outputs[0].format was
   'zip' -> free-text fallback -> gate/final skipped silently.
   Fix: parse_plan salvages by dropping unproducible generation
   outputs / the generation spec; solve logs explicit skipped lines
   for gate and final when a plan is still unstructured.
"""
import asyncio
import json
import os
import sys

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from ple.plan_schema import parse_plan  # noqa: E402
from ple.quality.delivery_gate import repair_prompt  # noqa: E402
from ple.solve import _log_gate_issues, harness_write_guard  # noqa: E402


def test_repair_prompt_per_item_and_anti_spec_for_any_code():
    issues = [
        {"severity": "error", "code": "DG_TERMINAL_COVERAGE_MISSING",
         "location": "ledger",
         "message": "terminal type 'circuit' requires 59 connected, "
                    "but ledger has 0 numeric connection records (0/59)"},
        {"severity": "error", "code": "DG_COLLISION_CHECK_MISSING",
         "location": "ledger",
         "message": "plan mentions routing but ledger has no numeric "
                    "collision count record"},
    ]
    prompt = repair_prompt(issues)
    # Per-item errors reach the repair worker verbatim.
    assert "1. [DG_TERMINAL_COVERAGE_MISSING] (ledger)" in prompt
    assert "circuit' requires 59 connected" in prompt
    assert "2. [DG_COLLISION_CHECK_MISSING] (ledger)" in prompt
    # Anti-spec rule applies to non-rubric codes too, up front.
    assert "DO NOT read or modify anything under `_harness/`" in prompt
    assert "_harness/spec.json" in prompt
    assert "do not guess section" in prompt
    assert "run `_harness/run_generate.py`" in prompt
    # No invitation to regenerate via harness internals.
    assert "before regenerating" not in prompt
    # Exact ledger evidence shape + stale-record warning.
    assert "<connected>/<total>" in prompt
    assert "worst record" in prompt
    assert "collision_count" in prompt
    # Verify-by-readback + per-code report.
    assert "read each affected deliverable" in prompt
    assert "listing each error" in prompt


def test_harness_write_guard_blocks_spec_only():
    assert harness_write_guard("_harness/spec.json") is not None
    assert harness_write_guard("./_harness/generate.py") is not None
    assert harness_write_guard("sub/_harness/spec.json") is not None
    assert harness_write_guard("engineering_ledger.json") is None
    assert harness_write_guard("output/constraint_register.csv") is None
    assert harness_write_guard(
        "output/x.md", base_guard=lambda p: "base refusal") == "base refusal"
    # _harness refusal wins over base guard.
    assert "refused" in harness_write_guard(
        "_harness/spec.json", base_guard=lambda p: None)


class _FakeSession:
    def __init__(self):
        self.lines = []

    async def log(self, text):
        self.lines.append(text)


def test_log_gate_issues_logs_each_error_item():
    issues = [
        {"severity": "error", "code": "DG_A", "location": "ledger",
         "message": "first problem " + "x" * 900},
        {"severity": "warning", "code": "DG_W", "location": "ledger",
         "message": "just a warning"},
        {"severity": "error", "code": "DG_B", "location": "memo.md",
         "message": "second problem"},
    ]
    session = _FakeSession()
    asyncio.run(_log_gate_issues(session, issues))
    joined = "\n".join(session.lines)
    assert "delivery gate error 1/2: [DG_A] (ledger) first problem" in joined
    assert "delivery gate error 2/2: [DG_B] (memo.md) second problem" in joined
    assert "DG_W" not in joined
    # Chunked under the notebook 500-char log truncation.
    assert all(len(line) <= 420 for line in session.lines)
    assert "x" * 900 in joined.replace("\n", "")


def _plan_json(generation):
    return "```json\n" + json.dumps({
        "task_id": "t15-like",
        "discipline": "structural",
        "objective": "method package",
        "constraints": ["complete by day 250"],
        "work_items": [{"id": "W1", "title": "sequence",
                        "description": "build sequence"}],
        "generation": generation,
        "deliverables": [{
            "path": "output/submission.zip", "format": "zip",
            "required_sections": ["construction_sequence"],
            "verification": "zip contains sequence csv",
        }],
        "method": "rcpsp",
    }) + "\n```"


def test_parse_plan_salvages_zip_generation_output():
    # Exact T15 1224 failure shape.
    plan, errors = parse_plan(_plan_json(
        {"outputs": [{"path": "output/submission.zip", "format": "zip"}]}))
    assert errors == []
    assert plan is not None
    assert plan.generation is None
    assert plan.deliverables[0].format == "zip"


def test_parse_plan_keeps_producible_generation_outputs():
    plan, errors = parse_plan(_plan_json({"outputs": [
        {"path": "output/submission.zip", "format": "zip"},
        {"path": "output/method_note.md", "format": "md",
         "sections": [{"title": "Method", "text": "text"}]},
    ]}))
    assert errors == []
    assert plan is not None
    assert [o["format"] for o in plan.generation["outputs"]] == ["md"]


def test_parse_plan_still_rejects_broken_deliverables():
    bad = json.loads(_plan_json(None).strip("`json\n"))
    bad["deliverables"] = []
    plan, errors = parse_plan("```json\n" + json.dumps(bad) + "\n```")
    assert plan is None
    assert errors
