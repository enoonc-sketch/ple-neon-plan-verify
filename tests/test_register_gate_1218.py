"""Regression tests 2026-12-18: register-gate review fixes 1 + 4.

Fix 1: DG_REGISTER_ROWS_SHORT / recall repair prompts list uncovered
constraints verbatim (plan constraints minus register-row text match),
falling back to the full constraint list when matching finds no gap.
Fix 4: delivery-gate repair rounds are adaptive -- continue while
errors fall, cap 4, stop on equal/rising errors.

Run: venv-test/bin/python -m pytest test_register_gate_1218.py -q
"""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

from ple.quality.delivery_gate import (  # noqa: E402
    check_ledger_completeness,
    check_ledger_recall,
    repair_prompt,
    run_delivery_gate,
    uncovered_register_constraints,
)
from ple.solve import (  # noqa: E402
    MAX_DELIVERY_GATE_ROUNDS,
    delivery_gate_should_continue,
)


def _plan(n=12):
    return {"constraints": [
        f"Constraint {i} alpha{i} beta{i} limit {i + 10} mm shall hold "
        f"for subsystem{i} under loadcase{i} with margin{i} verified "
        f"by calculation{i} and recorded in register{i} evidence{i}"
        for i in range(n)
    ]}


def _ledger_covering(plan, idxs):
    return {
        "register": [
            {"key": f"r{i}", "check": plan["constraints"][i],
             "value": i + 10, "units": "mm", "conclusion": "pass"}
            for i in idxs
        ],
        "parameters": {}, "calculations": [],
    }


def test_rows_short_lists_uncovered_verbatim():
    plan = _plan(12)
    led = _ledger_covering(plan, range(3))
    issues = check_ledger_completeness(plan, led)
    assert len(issues) == 1 and issues[0]["code"] == "DG_REGISTER_ROWS_SHORT"
    msg = issues[0]["message"]
    assert "missing 9 row(s)" in msg
    for i in range(3, 12):  # every uncovered constraint, verbatim
        assert f"[C{i + 1}] {plan['constraints'][i]}" in msg
    for i in range(3):  # covered ones are not listed as gaps
        assert f"[C{i + 1}]" not in msg


def test_uncovered_helper_difference():
    plan = _plan(12)
    led = _ledger_covering(plan, [0, 5, 11])
    got = [idx for idx, _ in uncovered_register_constraints(plan, led)]
    assert got == [1, 2, 3, 4, 6, 7, 8, 9, 10]


def test_rows_short_fallback_lists_all_when_merged():
    # One merged row text-matches every constraint but row count is
    # short: matching finds no gap, so list ALL constraints verbatim.
    plan = _plan(12)
    led = {"register": [{"key": "merged",
                         "check": " ".join(plan["constraints"]),
                         "conclusion": "pass"}],
           "parameters": {}, "calculations": []}
    issues = check_ledger_completeness(plan, led)
    assert issues and issues[0]["code"] == "DG_REGISTER_ROWS_SHORT"
    msg = issues[0]["message"]
    assert "could not identify" in msg
    for i, text in enumerate(plan["constraints"]):
        assert f"[C{i + 1}] {text}" in msg


def test_rows_short_no_ledger_lists_all():
    plan = _plan(12)
    issues = check_ledger_completeness(plan, None)
    assert issues and issues[0]["code"] == "DG_REGISTER_ROWS_SHORT"
    for i, text in enumerate(plan["constraints"]):
        assert f"[C{i + 1}] {text}" in issues[0]["message"]


def test_recall_lists_all_uncovered_verbatim_no_cap():
    # 20 constraints, 2 covered: 18 uncovered > old 10-item cap, and
    # each text is >120 chars so old truncation would cut it.
    plan = _plan(20)
    assert all(len(c) > 120 for c in plan["constraints"])
    led = _ledger_covering(plan, range(2))
    issues = check_ledger_recall(plan, led)
    assert len(issues) == 1 and issues[0]["code"] == "DG_LEDGER_RECALL_LOW"
    msg = issues[0]["message"]
    assert "more)" not in msg and "..." not in msg
    for i in range(2, 20):
        assert f"[C{i + 1}] {plan['constraints'][i]}" in msg


def test_repair_prompt_carries_gap_list():
    plan = _plan(12)
    led = _ledger_covering(plan, range(3))
    issues, _ = run_delivery_gate(plan, led)
    prompt = repair_prompt(issues, plan, led)
    assert "DG_REGISTER_ROWS_SHORT" in prompt
    for i in range(3, 12):
        assert plan["constraints"][i] in prompt
    # gap list attached once, not duplicated per issue
    assert prompt.count("Uncovered constraints") == 1


def test_repair_prompt_attaches_gap_when_issue_bare():
    plan = _plan(12)
    led = _ledger_covering(plan, range(3))
    bare = [{"severity": "error", "code": "DG_REGISTER_ROWS_SHORT",
             "message": "register has 3 rows, missing 9 row(s)",
             "location": "ledger.register"}]
    prompt = repair_prompt(bare, plan, led)
    assert "Uncovered constraints" in prompt
    assert plan["constraints"][11] in prompt
    # backward compatible: no plan/ledger -> still works, no crash
    assert "DG_REGISTER_ROWS_SHORT" in repair_prompt(bare)


def test_adaptive_rounds_cap_is_4():
    assert MAX_DELIVERY_GATE_ROUNDS == 4


def test_adaptive_continue_while_falling():
    # 17 -> 13 -> 9 -> 4 style convergence keeps going past old cap 2
    assert delivery_gate_should_continue(17, 13, rounds_done=1)
    assert delivery_gate_should_continue(13, 9, rounds_done=2)
    assert delivery_gate_should_continue(9, 4, rounds_done=3)


def test_adaptive_stop_at_cap():
    assert not delivery_gate_should_continue(9, 4, rounds_done=4)
    assert not delivery_gate_should_continue(4, 1, rounds_done=5)


def test_adaptive_stop_when_not_falling():
    assert not delivery_gate_should_continue(6, 6, rounds_done=1)  # equal
    assert not delivery_gate_should_continue(6, 8, rounds_done=1)  # rising
    assert not delivery_gate_should_continue(6, 6, rounds_done=3)


def test_adaptive_stop_when_clean():
    assert not delivery_gate_should_continue(6, 0, rounds_done=1)
    assert not delivery_gate_should_continue(0, 0, rounds_done=0)
