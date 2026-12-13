from __future__ import annotations

from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.critic_samples import ALL_CRITIC_SAMPLES


def test_shared_critic_sample_corpus_counts() -> None:
    defect_count = sum(1 for sample in ALL_CRITIC_SAMPLES if sample.is_defect)
    clean_count = sum(1 for sample in ALL_CRITIC_SAMPLES if not sample.is_defect)

    assert len(ALL_CRITIC_SAMPLES) == 52
    assert defect_count == 44
    assert clean_count == 8


def test_shared_critic_precision_and_recall_are_perfect() -> None:
    critic = build_default_critic()
    report = measure_precision_recall(critic=critic, samples=ALL_CRITIC_SAMPLES)

    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.f1 == 1.0
    assert report.mismatches == ()
