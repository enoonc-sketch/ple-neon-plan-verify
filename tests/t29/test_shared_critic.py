"""tests/test_shared_critic.py — Offline Precision/Recall tests on T27 v3 shared Critic (52 samples)."""

from __future__ import annotations

from ple.quality.critic import build_default_critic, measure_precision_recall


def test_shared_critic_52_samples_precision_recall_unity() -> None:
    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.tn == 8
    assert report.fp == 0
    assert report.fn == 0
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.f1 == 1.0


def test_shared_critic_t29_subset_precision_recall_unity() -> None:
    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic, source_filter="T29")
    assert report.total == 6
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.fp == 0
    assert report.fn == 0
