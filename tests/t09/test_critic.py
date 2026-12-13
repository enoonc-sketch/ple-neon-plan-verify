"""Offline precision/recall tests for T27 v3 shared UnifiedCritic (52 samples, zero mocks)."""

from __future__ import annotations

from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.critic_samples import (
    ALL_CRITIC_SAMPLES,
    NEW_SAMPLES,
    T24_SAMPLES,
    T25_SAMPLES,
    T27_SAMPLES,
    T29_SAMPLES,
)


def test_critic_all_52_samples_precision_and_recall_unity() -> None:
    critic = build_default_critic()
    assert len(ALL_CRITIC_SAMPLES) == 52
    report = measure_precision_recall(samples=ALL_CRITIC_SAMPLES, critic=critic)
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


def test_critic_per_source_subsets_zero_mismatches() -> None:
    critic = build_default_critic()
    for subset in (T24_SAMPLES, T25_SAMPLES, T27_SAMPLES, T29_SAMPLES, NEW_SAMPLES):
        report = measure_precision_recall(samples=subset, critic=critic)
        assert report.fp == 0
        assert report.fn == 0
        assert report.precision == 1.0
        assert report.recall == 1.0
