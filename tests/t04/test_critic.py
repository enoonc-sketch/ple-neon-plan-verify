"""Shared Critic 52-sample verification tests (44 defects + 8 clean controls, P=R=1.0)."""

from __future__ import annotations

import unittest

from ple.quality.critic import build_default_critic, measure_precision_recall


class TestSharedCritic52Samples(unittest.TestCase):
    def test_critic_full_52_sample_bank_perfect_precision_and_recall(self) -> None:
        rep = measure_precision_recall()
        self.assertEqual(rep.total, 52)
        self.assertEqual(rep.defect_total, 44)
        self.assertEqual((rep.tp, rep.fp, rep.fn, rep.tn), (44, 0, 0, 8))
        self.assertEqual(rep.precision, 1.0)
        self.assertEqual(rep.recall, 1.0)

    def test_critic_default_detectors_registered(self) -> None:
        critic = build_default_critic()
        self.assertGreaterEqual(len(critic.detectors), 4)
        self.assertIn("t25_detector", critic.detectors)
        self.assertIn("t29_detector", critic.detectors)


if __name__ == "__main__":
    unittest.main()
