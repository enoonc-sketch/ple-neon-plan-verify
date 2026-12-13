"""Backward-compatible shim re-exporting T27 samples & unified measure_precision_recall."""

from __future__ import annotations

from ple.quality.critic import (
    CriticSample,
    measure_precision_recall,
)
from ple.quality.critic import (
    detect_t27_wind_defects as evaluate_wind_critic_rules,
)
from ple.quality.critic_samples import T27_SAMPLES as WIND_CRITIC_SAMPLES

__all__ = [
    "CriticSample",
    "WIND_CRITIC_SAMPLES",
    "evaluate_wind_critic_rules",
    "measure_precision_recall",
]
