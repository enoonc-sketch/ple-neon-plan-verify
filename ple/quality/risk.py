"""Risk register and failure grading (Rev 3.0 section 4.3; M-08).

Failure grades:

- ``F0`` auto-recoverable -- model 429 / 5xx, transient tool timeout,
  single parse failure. Retry with backoff; no replan needed.
- ``F1`` needs replanning -- tool unavailable, unsupported format,
  missing key column. The plan or the tooling must change.
- ``F2`` engineering high-risk -- key parameter unconfirmed, two
  calculations conflict, ambiguous drawing reading, uncertain
  standard version. Goes to the risk register as high risk and blocks
  finalizing until resolved.
- ``F3`` unrecoverable -- protocol failure, task cancelled, budget
  exhausted, cannot write the target directory. Stop and report.

Unknown failure kinds map to F1 with an explicit note: replanning is
the safe default, and the note keeps the guess visible instead of
silently filing it under a grade it does not belong to.

Standard library only.
"""

from __future__ import annotations

__all__ = ["new_risk", "grade_failure", "risk_summary"]

RISK_LEVELS = ("low", "medium", "high")

_GRADES = ("F0", "F1", "F2", "F3")

# kind substrings (normalised: lower case, spaces/hyphens -> "_") ->
# grade. Checked in F0, F1, F2, F3 order; the first match wins.
_F0_KINDS = (
    "429", "rate_limit", "rate_limited", "5xx", "server_error",
    "transient_timeout", "transient_tool_timeout", "parse_failure",
    "single_parse_failure",
)
_F1_KINDS = (
    "tool_unavailable", "unsupported_format", "missing_key_column",
    "missing_column", "missing_key", "unsupported", "unavailable",
)
_F2_KINDS = (
    "key_parameter_unconfirmed", "unconfirmed_parameter",
    "parameter_unconfirmed", "calculations_conflict",
    "calculation_conflict", "conflicting_calculations",
    "ambiguous_drawing", "uncertain_standard",
    "standard_version", "uncertain_standard_version",
)
_F3_KINDS = (
    "protocol_failure", "task_cancelled", "budget_exhausted",
    "cannot_write", "cannot_write_target", "cannot_write_target_dir",
    "write_target",
)

_ACTIONS = {
    "F0": "auto-recoverable: retry with backoff, no replan needed",
    "F1": "needs replanning: change the plan or the tooling and retry",
    "F2": "engineering high-risk: record as a high risk and do not "
          "finalize until resolved",
    "F3": "unrecoverable: stop and report the failure",
}


def new_risk(level, description, evidence_id=None, mitigation=None,
             resolved=False):
    """Builds a risk-register entry (ledger ``risks`` item).

    Args:
        level: ``"low"``, ``"medium"`` or ``"high"``.
        description: What could go wrong, in plain words.
        evidence_id: Ledger evidence id supporting the risk, if any.
        mitigation: What was done (or is planned) to reduce it.
        resolved: ``True`` only once the risk is actually closed.

    Raises:
        ValueError: When ``level`` is not a known risk level.
    """
    if level not in RISK_LEVELS:
        raise ValueError(
            f"risk level must be one of {RISK_LEVELS}: {level!r}")
    return {
        "level": level,
        "description": description,
        "evidence_id": evidence_id,
        "mitigation": mitigation,
        "resolved": bool(resolved),
    }


def _normalize_kind(kind):
    return str(kind or "").strip().lower().replace("-", "_") \
        .replace(" ", "_")


def grade_failure(kind, detail):
    """Grades a failure kind as F0-F3 (Rev 3.0 section 4.3).

    Args:
        kind: Short failure-kind string (for example
            ``"rate_limit"``, ``"tool_unavailable"``,
            ``"calculations_conflict"``, ``"budget_exhausted"``).
        detail: Free-text detail about what happened; carried into
            the action note for the operator.

    Returns:
        ``{"grade": "F0"|"F1"|"F2"|"F3", "action": str}``. An unknown
        kind maps to F1 with an explicit note saying so.
    """
    normalized = _normalize_kind(kind)
    for grade, kinds in (
        ("F0", _F0_KINDS),
        ("F1", _F1_KINDS),
        ("F2", _F2_KINDS),
        ("F3", _F3_KINDS),
    ):
        if any(key in normalized for key in kinds):
            action = _ACTIONS[grade]
            if detail:
                action = f"{action} ({detail})"
            return {"grade": grade, "action": action}
    action = (
        f"unknown failure kind {kind!r}; treated as F1 (needs "
        f"replanning) -- {_ACTIONS['F1'].lower()}"
    )
    if detail:
        action = f"{action} ({detail})"
    return {"grade": "F1", "action": action}


def risk_summary(risks):
    """Renders the risk register as one line per risk.

    Each line carries the level, the description, whether the risk is
    resolved, and its mitigation when one is recorded. An empty
    register renders as a single ``(no risks registered)`` line.
    """
    risks = list(risks or [])
    if not risks:
        return "(no risks registered)"
    lines = []
    for risk in risks:
        if not isinstance(risk, dict):
            lines.append(f"- [?] {risk}")
            continue
        level = risk.get("level", "?")
        description = risk.get("description", "")
        state = "resolved" if risk.get("resolved") else "unresolved"
        line = f"- [{level}] {description} ({state})"
        if risk.get("mitigation"):
            line += f" -- mitigation: {risk['mitigation']}"
        if risk.get("evidence_id"):
            line += f" [evidence: {risk['evidence_id']}]"
        lines.append(line)
    return "\n".join(lines)
