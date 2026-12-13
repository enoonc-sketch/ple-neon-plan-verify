from __future__ import annotations

import pytest

from ple.quality.critic import build_default_critic, measure_precision_recall


def test_shared_t27_v3_critic_52_samples_precision_recall_unity() -> None:
    report = measure_precision_recall()
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == pytest.approx(1.0)
    assert report.recall == pytest.approx(1.0)
    assert report.f1 == pytest.approx(1.0)
    assert report.mismatches == ()


def test_shared_critic_default_instance_inspects_clean_payload() -> None:
    critic = build_default_critic()
    findings = critic.inspect({"asd_factor": 0.7, "equilibrium_rel_err": 0.0})
    assert isinstance(findings, list)
