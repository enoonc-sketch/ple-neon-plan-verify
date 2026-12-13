from __future__ import annotations

import pytest

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def test_unmapped_mandatory_requirement_raises_canonical_error() -> None:
    mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="mandatory requirement without predicate",
                target_artifact="results_json",
                locator="missing",
                mandatory=True,
                predicate=None,
            )
        )


def test_mapped_requirements_verify_and_report_failures() -> None:
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="REQ-OK",
            description="passes",
            target_artifact="results_json",
            locator="ok",
            mandatory=True,
            predicate=lambda b: (bool(b.get("ok")), "checked"),
        )
    )
    res_pass = mapper.verify_all({"ok": True})
    assert RequirementMapper.mandatory_failures(res_pass) == []
    res_fail = mapper.verify_all({"ok": False})
    assert len(RequirementMapper.mandatory_failures(res_fail)) == 1
