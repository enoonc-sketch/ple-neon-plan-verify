"""Tests for ple.quality.risk (Rev 3.0 section 4.3).

Synthetic fixtures only: F0-F3 grading, unknown kinds mapping to F1
with an explicit note, risk-register construction, and summaries.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.quality.risk import grade_failure, new_risk, risk_summary  # noqa: E402


class NewRiskTest(unittest.TestCase):
    def test_shape_and_defaults(self):
        risk = new_risk("high", "key parameter unconfirmed")
        self.assertEqual(risk, {
            "level": "high",
            "description": "key parameter unconfirmed",
            "evidence_id": None,
            "mitigation": None,
            "resolved": False,
        })

    def test_full_fields(self):
        risk = new_risk("medium", "uncertain standard version",
                        evidence_id="EV-2", mitigation="check errata",
                        resolved=True)
        self.assertEqual(risk["evidence_id"], "EV-2")
        self.assertEqual(risk["mitigation"], "check errata")
        self.assertTrue(risk["resolved"])

    def test_all_levels_accepted(self):
        for level in ("low", "medium", "high"):
            self.assertEqual(new_risk(level, "x")["level"], level)

    def test_unknown_level_rejected(self):
        with self.assertRaises(ValueError):
            new_risk("critical", "x")


class GradeFailureTest(unittest.TestCase):
    def test_f0_rate_limit(self):
        self.assertEqual(grade_failure("rate_limit", "")["grade"], "F0")

    def test_f0_model_429(self):
        self.assertEqual(grade_failure("model 429", "")["grade"], "F0")

    def test_f0_model_5xx(self):
        self.assertEqual(grade_failure("model 5xx", "")["grade"], "F0")

    def test_f0_transient_tool_timeout(self):
        self.assertEqual(
            grade_failure("transient tool timeout", "")["grade"], "F0")

    def test_f0_single_parse_failure(self):
        self.assertEqual(
            grade_failure("single parse failure", "")["grade"], "F0")

    def test_f0_action_mentions_retry(self):
        action = grade_failure("rate_limit", "hit 429 twice")["action"]
        self.assertIn("retry", action.lower())
        self.assertIn("hit 429 twice", action)

    def test_f1_tool_unavailable(self):
        self.assertEqual(
            grade_failure("tool unavailable", "")["grade"], "F1")

    def test_f1_unsupported_format(self):
        self.assertEqual(
            grade_failure("unsupported format", "")["grade"], "F1")

    def test_f1_missing_key_column(self):
        self.assertEqual(
            grade_failure("missing key column", "")["grade"], "F1")

    def test_f1_action_mentions_replanning(self):
        action = grade_failure("tool_unavailable", "")["action"]
        self.assertIn("replan", action.lower())

    def test_f2_key_parameter_unconfirmed(self):
        self.assertEqual(
            grade_failure("key parameter unconfirmed", "")["grade"], "F2")

    def test_f2_calculations_conflict(self):
        self.assertEqual(
            grade_failure("two calculations conflict", "")["grade"], "F2")

    def test_f2_ambiguous_drawing_reading(self):
        self.assertEqual(
            grade_failure("ambiguous drawing reading", "")["grade"], "F2")

    def test_f2_uncertain_standard_version(self):
        self.assertEqual(
            grade_failure("uncertain standard version", "")["grade"], "F2")

    def test_f2_action_mentions_high_risk(self):
        action = grade_failure("calculations_conflict", "")["action"]
        self.assertIn("high risk", action.lower())
        self.assertIn("do not finalize", action.lower())

    def test_f3_protocol_failure(self):
        self.assertEqual(
            grade_failure("protocol failure", "")["grade"], "F3")

    def test_f3_task_cancelled(self):
        self.assertEqual(
            grade_failure("task cancelled", "")["grade"], "F3")

    def test_f3_budget_exhausted(self):
        self.assertEqual(
            grade_failure("budget exhausted", "")["grade"], "F3")

    def test_f3_cannot_write_target_dir(self):
        self.assertEqual(
            grade_failure("cannot write target dir", "")["grade"], "F3")

    def test_f3_action_mentions_stop(self):
        action = grade_failure("budget_exhausted", "")["action"]
        self.assertIn("stop", action.lower())

    def test_unknown_kind_maps_to_f1_with_explicit_note(self):
        result = grade_failure("something_weird", "weird detail")
        self.assertEqual(result["grade"], "F1")
        self.assertIn("unknown failure kind", result["action"])
        self.assertIn("something_weird", result["action"])
        self.assertIn("F1", result["action"])
        self.assertIn("weird detail", result["action"])

    def test_grades_are_only_f0_to_f3(self):
        for kind in ("rate_limit", "tool_unavailable",
                     "calculations_conflict", "budget_exhausted",
                     "totally_unknown"):
            self.assertIn(grade_failure(kind, "")["grade"],
                          ("F0", "F1", "F2", "F3"))


class RiskSummaryTest(unittest.TestCase):
    def test_empty_register(self):
        self.assertEqual(risk_summary([]), "(no risks registered)")
        self.assertEqual(risk_summary(None), "(no risks registered)")

    def test_one_line_per_risk(self):
        risks = [
            new_risk("high", "key parameter unconfirmed"),
            new_risk("low", "minor rounding", resolved=True,
                     mitigation="rounded to 3 s.f."),
        ]
        summary = risk_summary(risks)
        lines = summary.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("[high]", lines[0])
        self.assertIn("unresolved", lines[0])
        self.assertIn("[low]", lines[1])
        self.assertIn("resolved", lines[1])
        self.assertIn("rounded to 3 s.f.", lines[1])

    def test_evidence_id_shown_when_present(self):
        summary = risk_summary(
            [new_risk("medium", "x", evidence_id="EV-9")])
        self.assertIn("EV-9", summary)


if __name__ == "__main__":
    unittest.main()
