from __future__ import annotations

import pytest

from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.critic_samples import ALL_CRITIC_SAMPLES
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_requirement_mapper_evaluates_predicates_and_reports_failures() -> None:
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="R1",
            description="Check count",
            target_artifact="out.json",
            locator="json:count",
            mandatory=True,
            predicate=lambda ctx: (ctx["count"] == 6, f"count={ctx['count']}"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="R2",
            description="Check flag",
            target_artifact="out.json",
            locator="json:flag",
            mandatory=True,
            predicate=lambda ctx: (bool(ctx.get("flag")), "missing flag"),
        )
    )

    results = mapper.verify_all({"count": 6})
    assert len(results) == 2
    failures = RequirementMapper.mandatory_failures(results)
    assert len(failures) == 1
    assert failures[0].req_id == "R2"


def test_requirement_mapper_raises_canonical_unmapped_error() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="R_MISSING",
                description="Mandatory without predicate",
                target_artifact="a.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )


def test_shared_critic_52_samples_precision_recall() -> None:
    report = measure_precision_recall(ALL_CRITIC_SAMPLES, build_default_critic())
    assert report.total == 52
    assert report.tp == 44
    assert report.fp == 0
    assert report.fn == 0
    assert report.tn == 8
    assert report.precision == pytest.approx(1.0)
    assert report.recall == pytest.approx(1.0)
