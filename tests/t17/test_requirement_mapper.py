# tests/test_requirement_mapper.py
from __future__ import annotations

import unittest

from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)
from ple.quality.t17_verifier import REQUIRED_REPORT_SECTIONS, verify_t17_deliverable


class TestRequirementMapperAndT17Verifier(unittest.TestCase):
    def test_unmapped_mandatory_raises(self) -> None:
        mapper = RequirementMapper()
        with self.assertRaises(UnmappedMandatoryRequirementError):
            mapper.register(ExecutableRequirement(
                req_id="R1",
                description="Must have predicate",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            ))

    def test_t17_verifier_pass_and_veto_fail(self) -> None:
        full_report = "\n".join(REQUIRED_REPORT_SECTIONS) + "\nYellow: 18 mm, Red: 25 mm"
        good_bundle = {
            "report_text": full_report,
            "expected_stage_count": 2,
            "has_clay": False,
            "release_decision": "HOLD",
            "quantified_remediations": ["Move Strut 1 to -2.0 m; increase embedment to 6.8 m"],
            "overexcav_margin_checked": True,
            "submitted_claims": {"kp": 10.6},
            "forensic_diffs": [{"item": "Kp", "submitted": 10.6, "independent": 4.65}],
            "stage_results": [
                {"stage": 1, "mode": "long_term", "m_max_a": 265.0, "eq_res_a": 0.0, "status": "PASS"},
                {"stage": 2, "mode": "long_term", "m_max_a": 412.0, "eq_res_a": 1e-7, "status": "FAIL"},
            ],
        }
        passed, reqs, defects = verify_t17_deliverable(good_bundle)
        self.assertTrue(passed)
        self.assertEqual(len(defects), 0)
        self.assertTrue(all(r.passed for r in reqs))

        bad_bundle = dict(good_bundle, release_decision="APPROVED FOR EXCAVATION")
        passed_bad, reqs_bad, _ = verify_t17_deliverable(bad_bundle)
        self.assertFalse(passed_bad)
        self.assertTrue(any(r.req_id == "T17-REQ-04" and not r.passed for r in reqs_bad))

        const_bundle = dict(
            good_bundle,
            stage_results=[
                {"stage": 1, "mode": "long_term", "m_max_a": 300.0, "eq_res_a": 0.0, "status": "FAIL"},
                {"stage": 2, "mode": "long_term", "m_max_a": 300.0, "eq_res_a": 0.0, "status": "FAIL"},
            ],
        )
        passed_const, _, defects_const = verify_t17_deliverable(const_bundle)
        self.assertFalse(passed_const)
        self.assertTrue(any(d.code == "D_SCENARIO_CONSTANT" for d in defects_const))


class TestSharedCritic(unittest.TestCase):
    def test_critic_shared_52_samples_and_t17_precision_recall(self) -> None:
        critic = build_default_critic(load_samples=True)
        full_report = measure_precision_recall(critic=critic)
        self.assertEqual(full_report.total, 52)
        self.assertEqual(full_report.defect_total, 44)
        self.assertEqual(full_report.clean_total, 8)
        self.assertEqual(full_report.precision, 1.0)
        self.assertEqual(full_report.recall, 1.0)


if __name__ == "__main__":
    unittest.main()
