"""Tests for ple.engineering.calc_runner (Rev 3.0 section 11.4,
section 15.4 Gate G3).

Uses the shared fake_session scaffold: dummy model credentials are set
before any ple module is imported, and no real key is ever read here.

All fixtures are synthetic (hand-computed values). No wind-trial
numbers appear in this file.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import fake_session

fake_session.ensure_env()

from ple.engineering import calc_runner, ledger  # noqa: E402

# q = 0.00256 * V^2 with V = 115 mph -> 0.00256 * 13225 = 33.856 psf.
Q_RECORDED = 33.856

CALC_CODE = """\
import json

with open("inputs.json") as f:
    data = json.load(f)
v = data["V"]["value"]
print(json.dumps({"q": 0.00256 * v * v}))
"""

NAN_CODE = """\
import json

print(json.dumps({"q": float("nan")}))
"""

INF_CODE = """\
import json

print(json.dumps({"q": float("inf")}))
"""

SLEEP_CODE = """\
import json
import time

time.sleep(30)
print(json.dumps({"q": 1.0}))
"""

FAIL_CODE = """\
import sys

print("boom", file=sys.stderr)
sys.exit(3)
"""

BAD_JSON_CODE = """\
print("this is not json")
"""


def _ledger_with_calc(code_text, recorded_q=Q_RECORDED,
                      tolerances=None, code_name="calc.py",
                      extra_params=None):
    work = tempfile.mkdtemp(prefix="calc-runner-test-")
    workdir = Path(work)
    code_path = workdir / code_name
    code_path.write_text(code_text, encoding="utf-8")
    led = ledger.empty_ledger("T-TEST", unit_system="us",
                              governing_standard="ASCE 7-16")
    led["evidence"] = [ledger.new_evidence("E1", "task/drawing.pdf")]
    led["parameters"]["V"] = ledger.new_parameter(
        "V", 115.0, "mph", "source", evidence_ids=["E1"])
    for name, value, unit in (extra_params or []):
        led["parameters"][name] = ledger.new_parameter(
            name, value, unit, "source", evidence_ids=["E1"])
    calc = ledger.new_calculation(
        "C1", "analytic", ["V"], ["q = 0.00256 V^2"],
        code_path=code_name,
        output={"q": {"value": recorded_q, "unit": "psf"}},
        tolerances=tolerances or {"abs_tol": 1e-6, "rel_tol": 1e-9},
        status="draft")
    led["calculations"] = [calc]
    return led, workdir, calc


class TestReplayCalculation(unittest.TestCase):

    def test_reproduces_recorded_calculation(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "reproduced")
        self.assertEqual(result["calc_id"], "C1")
        self.assertEqual(len(result["compared"]), 1)
        entry = result["compared"][0]
        self.assertEqual(entry["name"], "q")
        self.assertEqual(entry["recorded"], Q_RECORDED)
        self.assertAlmostEqual(entry["replayed"], Q_RECORDED, places=9)
        self.assertTrue(entry["passed"])
        self.assertEqual(result["python"], sys.version)

    def test_mismatch_detected(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE,
                                               recorded_q=40.0)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "mismatch")
        self.assertFalse(result["compared"][0]["passed"])
        self.assertAlmostEqual(result["compared"][0]["replayed"],
                               Q_RECORDED, places=9)

    def test_tolerance_honored(self):
        # Recorded value off by 1e-7 relative: inside rel_tol 1e-6.
        led, workdir, calc = _ledger_with_calc(
            CALC_CODE, recorded_q=Q_RECORDED * (1 + 1e-7),
            tolerances={"abs_tol": 0.0, "rel_tol": 1e-6})
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "reproduced")
        # Same offset is outside rel_tol 1e-9.
        led, workdir, calc = _ledger_with_calc(
            CALC_CODE, recorded_q=Q_RECORDED * (1 + 1e-7),
            tolerances={"abs_tol": 0.0, "rel_tol": 1e-9})
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "mismatch")

    def test_near_zero_abs_tol_behavior(self):
        # Recorded 0, replayed 1e-12: with abs_tol=0 the relative
        # tolerance alone cannot rescue a near-zero value
        # (|0 - 1e-12| > 0 + 1e-9 * 1e-12), so it must mismatch.
        tiny_code = 'import json\nprint(json.dumps({"q": 1e-12}))\n'
        led, workdir, calc = _ledger_with_calc(
            tiny_code, recorded_q=0.0,
            tolerances={"abs_tol": 0.0, "rel_tol": 1e-9})
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "mismatch")
        # An absolute tolerance of 1e-9 covers the same gap.
        led, workdir, calc = _ledger_with_calc(
            tiny_code, recorded_q=0.0,
            tolerances={"abs_tol": 1e-9, "rel_tol": 1e-9})
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "reproduced")

    def test_default_tolerances_when_undeclared(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE,
                                               tolerances={})
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "reproduced")

    def test_nan_flagged_as_error(self):
        led, workdir, calc = _ledger_with_calc(NAN_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "error")
        self.assertIn("finite", result["detail"])

    def test_inf_flagged_as_error(self):
        led, workdir, calc = _ledger_with_calc(INF_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "error")
        self.assertIn("finite", result["detail"])

    def test_timeout(self):
        led, workdir, calc = _ledger_with_calc(SLEEP_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir,
                                                timeout_sec=1)
        self.assertEqual(result["status"], "timeout")

    def test_code_outside_workdir_refused(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        outside = Path(tempfile.mkdtemp(prefix="calc-runner-out-"))
        outside_code = outside / "calc.py"
        outside_code.write_text(CALC_CODE, encoding="utf-8")
        calc["code_path"] = str(outside_code)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "no_code")
        self.assertIn("workdir", result["detail"])

    def test_dotdot_escape_refused(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["code_path"] = "../escape.py"
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "no_code")

    def test_missing_code_file(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["code_path"] = "no-such-file.py"
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "no_code")

    def test_no_code_path(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["code_path"] = None
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "no_code")

    def test_nonzero_exit_is_error(self):
        led, workdir, calc = _ledger_with_calc(FAIL_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "error")
        self.assertIn("3", result["detail"])

    def test_non_json_stdout_is_error(self):
        led, workdir, calc = _ledger_with_calc(BAD_JSON_CODE)
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "error")

    def test_missing_input_parameter_is_error(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["inputs"] = ["V", "NOPE"]
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "error")
        self.assertIn("NOPE", result["detail"])

    def test_missing_output_name_is_mismatch(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["output"] = {"q": {"value": Q_RECORDED, "unit": "psf"},
                          "extra": {"value": 1.0, "unit": ""}}
        result = calc_runner.replay_calculation(calc, led, workdir)
        self.assertEqual(result["status"], "mismatch")
        extra = [c for c in result["compared"] if c["name"] == "extra"]
        self.assertEqual(len(extra), 1)
        self.assertIsNone(extra[0]["replayed"])
        self.assertFalse(extra[0]["passed"])


class TestReplayLedger(unittest.TestCase):

    def test_replay_ledger_counts(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        second = ledger.new_calculation(
            "C2", "analytic", ["V"], ["q = 0.00256 V^2"],
            code_path="calc.py",
            output={"q": {"value": 99.0, "unit": "psf"}},
            tolerances={"abs_tol": 1e-6, "rel_tol": 1e-9},
            status="draft")
        led["calculations"].append(second)
        result = calc_runner.replay_ledger(led, workdir)
        self.assertEqual(result["reproduced"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(
            {r["calc_id"] for r in result["results"]}, {"C1", "C2"})

    def test_replay_ledger_skips_code_less_calculations(self):
        led, workdir, calc = _ledger_with_calc(CALC_CODE)
        calc["code_path"] = None
        result = calc_runner.replay_ledger(led, workdir)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["reproduced"], 0)
        self.assertEqual(result["failed"], 0)


if __name__ == "__main__":
    unittest.main()
