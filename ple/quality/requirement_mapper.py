# ple/quality/requirement_mapper.py
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class UnmappedMandatoryRequirementError(ValueError):
    """Raised when a mandatory requirement lacks an executable verification predicate."""


@dataclass
class VerificationResult:
    req_id: str
    target_artifact: str
    locator: str
    passed: bool
    mandatory: bool
    detail: str


@dataclass
class ExecutableRequirement:
    req_id: str
    description: str
    target_artifact: str
    locator: str  # e.g., "Section 3: Six-Line Matrix" or "json:release_decision"
    mandatory: bool = True
    predicate: Callable[[dict[str, Any]], tuple[bool, str]] | None = None


class RequirementMapper:
    """Maps Deliverable.verification into executable checks rather than passive text."""

    def __init__(self) -> None:
        self._items: list[ExecutableRequirement] = []

    def register(self, item: ExecutableRequirement) -> None:
        if item.mandatory and item.predicate is None:
            raise UnmappedMandatoryRequirementError(
                f"Mandatory requirement {item.req_id} ({item.description}) has no executable predicate"
            )
        self._items.append(item)

    def verify_all(self, artifact_bundle: dict[str, Any]) -> list[VerificationResult]:
        results: list[VerificationResult] = []
        for item in self._items:
            if item.predicate is None:
                results.append(
                    VerificationResult(
                        req_id=item.req_id,
                        target_artifact=item.target_artifact,
                        locator=item.locator,
                        passed=True,
                        mandatory=item.mandatory,
                        detail="Optional requirement without predicate (skipped)",
                    )
                )
                continue
            ok, detail = item.predicate(artifact_bundle)
            results.append(
                VerificationResult(
                    req_id=item.req_id,
                    target_artifact=item.target_artifact,
                    locator=item.locator,
                    passed=bool(ok),
                    mandatory=item.mandatory,
                    detail=detail,
                )
            )
        return results

    @staticmethod
    def mandatory_failures(results: list[VerificationResult]) -> list[VerificationResult]:
        return [r for r in results if r.mandatory and not r.passed]
