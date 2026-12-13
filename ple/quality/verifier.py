"""Fresh-context independent verifier (Rev 4.0 §21.5).

Aggregates four independent verification sources:
  1. Artifact Finalizer (deliverable presence, non-emptiness, honest-finalization checks)
  2. RequirementMapper.verify_all (executable requirement checks)
  3. UnifiedCritic (replaces critic_legacy in the live run path)
  4. Computation Replay & Ledger Evidence Audit (deterministic replay + EvidenceRef)

Strict epistemic rules:
  - Never copies Worker's "completed" / "done" claim as verification evidence.
  - Never treats model self-evaluation text as proof.
  - Every item receives PASS / FAIL / NOT_VERIFIABLE with an explicit evidence
    location (file + location).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from ple.quality.critic import build_default_critic


class VerificationStatus(StrEnum):
    """Per-item independent verification verdict."""

    PASS = "PASS"
    FAIL = "FAIL"
    NOT_VERIFIABLE = "NOT_VERIFIABLE"


@dataclass(frozen=True)
class EvidenceLocation:
    """Concrete file + position pointer for a verification verdict."""

    file_path: str
    location: str  # e.g., "line 42", "sheet:Summary!B12", "sha256:abc123", "replay:calc_01"

    def format(self) -> str:
        if self.location:
            return f"{self.file_path}@{self.location}"
        return self.file_path


@dataclass(frozen=True)
class VerificationItem:
    """Single audited check produced by the independent verifier."""

    item_id: str
    description: str
    mandatory: bool
    status: VerificationStatus
    source_check: str  # artifact_finalizer | requirement_mapper | unified_critic | computation_replay
    evidence: EvidenceLocation | None
    detail: str = ""


@dataclass(frozen=True)
class VerificationReport:
    """Aggregated fresh-context verification outcome."""

    overall_passed: bool
    items: tuple[VerificationItem, ...]
    mandatory_failures: tuple[VerificationItem, ...]
    not_verifiable_items: tuple[VerificationItem, ...]
    critic_findings: tuple[dict[str, Any], ...]
    replay_summary: dict[str, Any]
    repair_directives: tuple[str, ...]
    worker_self_claims_ignored: int = 0

    @property
    def pass_count(self) -> int:
        return sum(1 for i in self.items if i.status is VerificationStatus.PASS)

    @property
    def fail_count(self) -> int:
        return sum(1 for i in self.items if i.status is VerificationStatus.FAIL)

    @property
    def not_verifiable_count(self) -> int:
        return sum(1 for i in self.items if i.status is VerificationStatus.NOT_VERIFIABLE)


def _normalize_status(raw: Any, has_evidence: bool) -> VerificationStatus:
    """Convert raw check result into PASS/FAIL/NOT_VERIFIABLE; reject evidenceless PASS."""
    if raw is True or str(raw).upper() in {"PASS", "PASSED", "OK", "TRUE"}:
        return VerificationStatus.PASS if has_evidence else VerificationStatus.NOT_VERIFIABLE
    if raw is False or str(raw).upper() in {"FAIL", "FAILED", "ERROR", "FALSE"}:
        return VerificationStatus.FAIL
    return VerificationStatus.NOT_VERIFIABLE


def _is_self_report_only(record: dict[str, Any]) -> bool:
    """Detect worker self-report or model self-eval entries lacking independent evidence."""
    source = str(record.get("source", "")).lower()
    if source in {"worker_claim", "model_self_eval", "self_report"}:
        return True
    has_file = bool(record.get("file_path") or record.get("artifact_path"))
    if record.get("worker_claimed_done") and not has_file:
        return True
    return False


class IndependentVerifier:
    """Fresh-context independent auditor for PLE VERIFY stage (Rev 4.0 §21.5)."""

    def __init__(
        self,
        *,
        critic: Any | None = None,
        artifact_finalizer: Any | None = None,
        ledger_validator: Callable[[Any], Any] | None = None,
    ) -> None:
        # Always use UnifiedCritic (never critic_legacy)
        self._critic = critic if critic is not None else build_default_critic()
        self._artifact_finalizer = artifact_finalizer
        self._ledger_validator = ledger_validator

    def verify(
        self,
        *,
        workspace_root: Path | str,
        requirement_mapper: Any | None = None,
        artifact_paths: Sequence[str] = (),
        replay_results: Sequence[dict[str, Any]] = (),
        ledger: Any | None = None,
        worker_claims: Sequence[dict[str, Any]] = (),
    ) -> VerificationReport:
        """Execute independent verification without reusing Worker conversation context."""
        root = Path(workspace_root)
        items: list[VerificationItem] = []
        critic_findings: list[dict[str, Any]] = []
        repair_directives: list[str] = []
        ignored_self_claims = 0

        # Explicitly count and discard Worker self-reports / model self-evals
        for claim in worker_claims:
            if _is_self_report_only(claim):
                ignored_self_claims += 1

        # 1. Artifact Finalizer / physical artifact verification
        items.extend(self._run_artifact_checks(root, artifact_paths, repair_directives))

        # 2. RequirementMapper.verify_all (bundle contract, see below)
        bundle: dict[str, Any] = {
            "artifacts": list(artifact_paths),
            "files": {
                rel: {
                    "exists": (root / rel).is_file(),
                    "size": (root / rel).stat().st_size
                    if (root / rel).is_file()
                    else 0,
                }
                for rel in artifact_paths
            },
            "workspace_root": str(root),
            "ledger": ledger,
        }
        items.extend(
            self._run_requirement_mapper(bundle, requirement_mapper, repair_directives)
        )

        # 3. UnifiedCritic (replaces critic_legacy in live path)
        critic_items, critic_findings = self._run_unified_critic(
            root, artifact_paths, repair_directives
        )
        items.extend(critic_items)

        # 4. Computation replay + ledger evidence audit
        replay_items, replay_summary = self._run_computation_replay_summary(
            replay_results, ledger, repair_directives
        )
        items.extend(replay_items)

        mandatory_failures = tuple(
            i for i in items if i.mandatory and i.status is VerificationStatus.FAIL
        )
        not_verifiable = tuple(
            i for i in items if i.status is VerificationStatus.NOT_VERIFIABLE
        )
        # Mandatory NOT_VERIFIABLE also blocks clean PASS
        mandatory_unverified = [i for i in not_verifiable if i.mandatory]
        overall_passed = len(mandatory_failures) == 0 and len(mandatory_unverified) == 0

        return VerificationReport(
            overall_passed=overall_passed,
            items=tuple(items),
            mandatory_failures=mandatory_failures,
            not_verifiable_items=not_verifiable,
            critic_findings=tuple(critic_findings),
            replay_summary=replay_summary,
            repair_directives=tuple(dict.fromkeys(repair_directives)),
            worker_self_claims_ignored=ignored_self_claims,
        )

    def _run_artifact_checks(
        self,
        root: Path,
        artifact_paths: Sequence[str],
        repair_directives: list[str],
    ) -> list[VerificationItem]:
        out: list[VerificationItem] = []

        if self._artifact_finalizer is not None and hasattr(self._artifact_finalizer, "check"):
            raw_results = self._artifact_finalizer.check(root, list(artifact_paths))
            for idx, r in enumerate(raw_results or (), start=1):
                fpath = str(r.get("file_path", "")) if isinstance(r, dict) else str(getattr(r, "file_path", ""))
                loc = str(r.get("location", "file")) if isinstance(r, dict) else str(getattr(r, "location", "file"))
                passed = r.get("passed", False) if isinstance(r, dict) else getattr(r, "passed", False)
                detail = str(r.get("detail", "")) if isinstance(r, dict) else str(getattr(r, "detail", ""))
                ev = EvidenceLocation(file_path=fpath, location=loc) if fpath else None
                status = _normalize_status(passed, has_evidence=ev is not None)
                if status is not VerificationStatus.PASS:
                    repair_directives.append(f"Fix artifact finalizer check for {fpath or f'ART-{idx:03d}'}: {detail}")
                out.append(
                    VerificationItem(
                        item_id=f"ART-{idx:03d}",
                        description=f"Artifact finalizer check: {fpath or 'unnamed'}",
                        mandatory=True,
                        status=status,
                        source_check="artifact_finalizer",
                        evidence=ev,
                        detail=detail,
                    )
                )
            return out

        # Default physical file check when no custom finalizer object is injected
        for idx, rel_path in enumerate(artifact_paths, start=1):
            full = root / rel_path
            if full.exists() and full.is_file():
                size = full.stat().st_size
                ev = EvidenceLocation(file_path=rel_path, location=f"bytes={size}")
                if size > 0:
                    out.append(
                        VerificationItem(
                            item_id=f"ART-{idx:03d}",
                            description=f"Deliverable exists and is non-empty: {rel_path}",
                            mandatory=True,
                            status=VerificationStatus.PASS,
                            source_check="artifact_finalizer",
                            evidence=ev,
                            detail=f"Verified file size {size} bytes",
                        )
                    )
                else:
                    repair_directives.append(f"Regenerate empty artifact: {rel_path}")
                    out.append(
                        VerificationItem(
                            item_id=f"ART-{idx:03d}",
                            description=f"Deliverable exists and is non-empty: {rel_path}",
                            mandatory=True,
                            status=VerificationStatus.FAIL,
                            source_check="artifact_finalizer",
                            evidence=ev,
                            detail="Artifact file is 0 bytes",
                        )
                    )
            else:
                repair_directives.append(f"Produce missing required artifact: {rel_path}")
                out.append(
                    VerificationItem(
                        item_id=f"ART-{idx:03d}",
                        description=f"Deliverable exists and is non-empty: {rel_path}",
                        mandatory=True,
                        status=VerificationStatus.FAIL,
                        source_check="artifact_finalizer",
                        evidence=EvidenceLocation(file_path=rel_path, location="missing"),
                        detail="Artifact file does not exist in workspace",
                    )
                )
        return out

    def _run_requirement_mapper(
        self,
        bundle: dict[str, Any],
        requirement_mapper: Any | None,
        repair_directives: list[str],
    ) -> list[VerificationItem]:
        if requirement_mapper is None or not hasattr(requirement_mapper, "verify_all"):
            return []

        # FIX (local verification): canonical RequirementMapper.verify_all
        # takes an artifact-bundle DICT (see ple/engineering/mep/
        # mep_workflow.py: verify_all({"solution": solution})), not a
        # filesystem path. The bundle is built in verify() above.
        out: list[VerificationItem] = []
        try:
            results = requirement_mapper.verify_all(bundle)
        except TypeError:
            results = requirement_mapper.verify_all()

        for idx, res in enumerate(results or (), start=1):
            if isinstance(res, dict):
                req_id = str(res.get("req_id", f"REQ-{idx:03d}"))
                desc = str(res.get("description", req_id))
                mandatory = bool(res.get("mandatory", True))
                raw_status = res.get("status", res.get("passed"))
                # FIX (local verification): canonical VerificationResult
                # carries target_artifact/locator, not file_path/location.
                fpath = str(
                    res.get(
                        "file_path",
                        res.get("evidence_file", res.get("target_artifact", "")),
                    )
                )
                loc = str(
                    res.get(
                        "location", res.get("evidence_location", res.get("locator", ""))
                    )
                )
                detail = str(res.get("detail", res.get("message", "")))
            else:
                req_id = str(getattr(res, "req_id", getattr(res, "id", f"REQ-{idx:03d}")))
                desc = str(getattr(res, "description", req_id))
                mandatory = bool(getattr(res, "mandatory", True))
                raw_status = getattr(res, "status", getattr(res, "passed", None))
                fpath = str(
                    getattr(
                        res,
                        "file_path",
                        getattr(res, "evidence_file", getattr(res, "target_artifact", "")),
                    )
                )
                loc = str(
                    getattr(
                        res,
                        "location",
                        getattr(res, "evidence_location", getattr(res, "locator", "")),
                    )
                )
                detail = str(getattr(res, "detail", getattr(res, "message", "")))

            ev = EvidenceLocation(file_path=fpath, location=loc) if fpath else None
            status = _normalize_status(raw_status, has_evidence=ev is not None)
            if status is VerificationStatus.FAIL and mandatory:
                repair_directives.append(f"Satisfy mandatory requirement {req_id}: {desc} ({detail})")
            elif status is VerificationStatus.NOT_VERIFIABLE and mandatory:
                repair_directives.append(f"Provide verifiable file evidence for {req_id}: {desc}")

            out.append(
                VerificationItem(
                    item_id=req_id,
                    description=desc,
                    mandatory=mandatory,
                    status=status,
                    source_check="requirement_mapper",
                    evidence=ev,
                    detail=detail,
                )
            )
        return out

    def _run_unified_critic(
        self,
        root: Path,
        artifact_paths: Sequence[str],
        repair_directives: list[str],
    ) -> tuple[list[VerificationItem], list[dict[str, Any]]]:
        items: list[VerificationItem] = []
        findings: list[dict[str, Any]] = []
        if self._critic is None:
            return items, findings

        # FIX (local verification): the canonical UnifiedCritic has no
        # `evaluate(path)` / `check(path)` method; its only entry point
        # is `inspect(payload: dict) -> list[str]` (ple/quality/critic.py).
        # Calling it with a Path raised AttributeError (Path has no .get).
        # `inspect` is preferred; `evaluate`/`check` remain as fallback
        # for test doubles and legacy critics that take a file path.
        inspect_fn = getattr(self._critic, "inspect", None)
        evaluate_fn = None
        if inspect_fn is None:
            evaluate_fn = getattr(self._critic, "evaluate", None) or getattr(
                self._critic, "check", None
            )
        if inspect_fn is None and evaluate_fn is None:
            return items, findings

        for rel_path in artifact_paths:
            full = root / rel_path
            if not full.exists() or not full.is_file():
                continue
            if inspect_fn is not None:
                # Generic file-metadata payload. LIMITATION (recorded in
                # the D1 test report): the domain detectors need per-task
                # payload keys (t24_*, t25_*, t27_*, t29_*); building
                # those from artifact content is D2/P5 work, not D1.
                # With this payload the detectors return no flags, so the
                # critic runs clean.
                try:
                    size = full.stat().st_size
                except OSError:
                    size = 0
                line_count = 0
                try:
                    line_count = len(
                        full.read_text(encoding="utf-8", errors="ignore").splitlines()
                    )
                except OSError:
                    line_count = 0
                payload = {
                    "file_path": rel_path,
                    "size_bytes": size,
                    "line_count": line_count,
                }
                raw = inspect_fn(payload)
            else:
                assert evaluate_fn is not None
                try:
                    raw = evaluate_fn(full)
                except TypeError:
                    raw = evaluate_fn(str(full))

            raw_list = raw if isinstance(raw, list) else ([raw] if raw else [])
            for idx, f in enumerate(raw_list, start=1):
                if isinstance(f, str):
                    # inspect() returns bare flag strings; any flag is a
                    # detected defect, hence blocking.
                    severity = "error"
                    rule_id = f
                    msg = f"UnifiedCritic flag {f} on {rel_path}"
                    loc = "artifact"
                elif isinstance(f, dict):
                    severity = str(f.get("severity", "warning")).lower()
                    rule_id = str(f.get("rule_id", f.get("code", f"CRITIC-{idx:03d}")))
                    msg = str(f.get("message", f.get("detail", "")))
                    loc = str(f.get("location", "artifact"))
                else:
                    severity = str(getattr(f, "severity", "warning")).lower()
                    rule_id = str(getattr(f, "rule_id", getattr(f, "code", f"CRITIC-{idx:03d}")))
                    msg = str(getattr(f, "message", getattr(f, "detail", "")))
                    loc = str(getattr(f, "location", "artifact"))

                is_blocking = severity in {"error", "critical", "blocker", "fail"}
                finding_dict = {
                    "rule_id": rule_id,
                    "severity": severity,
                    "file_path": rel_path,
                    "location": loc,
                    "message": msg,
                }
                findings.append(finding_dict)
                if is_blocking:
                    repair_directives.append(f"Resolve UnifiedCritic defect [{rule_id}] at {rel_path}@{loc}: {msg}")

                items.append(
                    VerificationItem(
                        item_id=f"CRITIC-{rule_id}",
                        description=f"UnifiedCritic check [{rule_id}] on {rel_path}",
                        mandatory=is_blocking,
                        status=VerificationStatus.FAIL if is_blocking else VerificationStatus.PASS,
                        source_check="unified_critic",
                        evidence=EvidenceLocation(file_path=rel_path, location=loc),
                        detail=msg,
                    )
                )

        return items, findings

    def _run_computation_replay_summary(
        self,
        replay_results: Sequence[dict[str, Any]],
        ledger: Any | None,
        repair_directives: list[str],
    ) -> tuple[list[VerificationItem], dict[str, Any]]:
        items: list[VerificationItem] = []
        passed_count = 0
        failed_count = 0
        unverifiable_count = 0

        for idx, rec in enumerate(replay_results, start=1):
            calc_id = str(rec.get("calc_id", f"REPLAY-{idx:03d}"))
            fpath = str(rec.get("file_path", ""))
            loc = str(rec.get("location", "replay"))
            detail = str(rec.get("detail", ""))
            mandatory = bool(rec.get("mandatory", True))
            ev = EvidenceLocation(file_path=fpath, location=loc) if fpath else None

            if _is_self_report_only(rec):
                status = VerificationStatus.NOT_VERIFIABLE
                detail = f"Rejected self-report without replay evidence. {detail}".strip()
            else:
                status = _normalize_status(rec.get("passed"), has_evidence=ev is not None)

            if status is VerificationStatus.PASS:
                passed_count += 1
            elif status is VerificationStatus.FAIL:
                failed_count += 1
                repair_directives.append(f"Fix failed computation replay {calc_id}: {detail}")
            else:
                unverifiable_count += 1
                if mandatory:
                    repair_directives.append(f"Attach replay script/evidence for {calc_id}")

            items.append(
                VerificationItem(
                    item_id=calc_id,
                    description=f"Computation replay: {calc_id}",
                    mandatory=mandatory,
                    status=status,
                    source_check="computation_replay",
                    evidence=ev,
                    detail=detail,
                )
            )

        ledger_errors: list[str] = []
        if ledger is not None and self._ledger_validator is not None:
            errs = self._ledger_validator(ledger)
            for err in errs or ():
                err_str = str(err)
                ledger_errors.append(err_str)
                repair_directives.append(f"Fix ledger evidence violation: {err_str}")
                items.append(
                    VerificationItem(
                        item_id=f"LEDGER-{len(ledger_errors):03d}",
                        description="Ledger evidence traceability check",
                        mandatory=True,
                        status=VerificationStatus.FAIL,
                        source_check="computation_replay",
                        evidence=EvidenceLocation(file_path="ledger", location="validate_ledger"),
                        detail=err_str,
                    )
                )

        summary = {
            "total": len(replay_results),
            "passed": passed_count,
            "failed": failed_count,
            "not_verifiable": unverifiable_count,
            "ledger_error_count": len(ledger_errors),
        }
        return items, summary