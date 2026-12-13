"""Multi-path triggering, pseudo-independence rejection, and Path C escalation gate.

Design basis (PLE Rev 4.0 quality layer):
- Trigger multi-path verification only when risk, calculation impact, or
  explicit high-consequence flags justify the extra cost; avoid wasting
  calls on low-risk documentation work.
- Accept Path B only when it is genuinely heterogeneous from Path A
  (substantive mathematical/methodological difference plus distinct
  method_family or representation); reject prompt-only, rename-only, or
  unit-display-only "pseudo-independent" paths.
- Escalate to Path C only on material A/B disagreement with sufficient
  remaining budget, and strictly forbid majority/model voting as a
  substitute for physical evidence.

Standard library only.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "VALID_RISK_LEVELS",
    "VALID_CALCULATION_IMPACTS",
    "SUBSTANTIVE_DIFFERENCES",
    "PSEUDO_INDEPENDENT_DIFFERENCES",
    "FORBIDDEN_PATH_C_METHODS",
    "decide_multipath",
    "validate_path_b",
    "decide_path_c",
]

VALID_RISK_LEVELS: frozenset[str] = frozenset({"low", "medium", "high", "critical"})
VALID_CALCULATION_IMPACTS: frozenset[str] = frozenset({"none", "low", "medium", "high"})

SUBSTANTIVE_DIFFERENCES: frozenset[str] = frozenset(
    {
        "independent_math",
        "energy_method",
        "nodal_method",
        "numerical_integration",
        "matrix_method",
        "alternative_route",
    }
)
PSEUDO_INDEPENDENT_DIFFERENCES: frozenset[str] = frozenset(
    {
        "prompt_wording",
        "variable_names",
        "unit_display",
    }
)
FORBIDDEN_PATH_C_METHODS: frozenset[str] = frozenset(
    {
        "majority_vote",
        "model_vote",
    }
)


def decide_multipath(
    *,
    risk_level: str,
    calculation_impact: str,
    is_key_numeric: bool = False,
    is_safety_judgment: bool = False,
    has_drawing_ambiguity: bool = False,
    is_high_risk_conclusion: bool = False,
    is_low_risk_documentation: bool = False,
) -> dict[str, Any]:
    """Decide whether multi-path verification is required.

    Returns:
        ``{"required": bool, "reasons": list[str]}`` explaining every
        triggered rule or why multi-path verification is skipped.

    Raises:
        ValueError: If ``risk_level`` or ``calculation_impact`` is not
            in the allowed vocabulary.
    """
    if risk_level not in VALID_RISK_LEVELS:
        raise ValueError(
            f"Invalid risk_level {risk_level!r}; expected one of {sorted(VALID_RISK_LEVELS)}"
        )
    if calculation_impact not in VALID_CALCULATION_IMPACTS:
        raise ValueError(
            f"Invalid calculation_impact {calculation_impact!r}; "
            f"expected one of {sorted(VALID_CALCULATION_IMPACTS)}"
        )

    reasons: list[str] = []

    if is_key_numeric:
        reasons.append("key numeric output requires independent verification")
    if is_safety_judgment:
        reasons.append("safety-critical judgment requires independent verification")
    if has_drawing_ambiguity:
        reasons.append("drawing ambiguity requires independent interpretation path")
    if is_high_risk_conclusion:
        reasons.append("high-risk conclusion requires independent verification")

    if risk_level in {"high", "critical"}:
        reasons.append(f"risk_level={risk_level!r} mandates multi-path verification")
    if calculation_impact == "high":
        reasons.append("calculation_impact='high' mandates multi-path verification")

    if reasons:
        return {"required": True, "reasons": reasons}

    if (
        is_low_risk_documentation
        and risk_level == "low"
        and calculation_impact in {"none", "low"}
    ):
        return {
            "required": False,
            "reasons": [
                "low-risk documentation task with low/no calculation impact; "
                "multi-path skipped to avoid unnecessary calls and cost"
            ],
        }

    if risk_level == "medium" and calculation_impact == "medium":
        return {
            "required": True,
            "reasons": [
                "combined risk_level='medium' and calculation_impact='medium' "
                "meets multi-path threshold"
            ],
        }

    return {
        "required": False,
        "reasons": [
            f"risk_level={risk_level!r} and calculation_impact={calculation_impact!r} "
            "below multi-path threshold with no mandatory trigger flags"
        ],
    }


def validate_path_b(path_a: dict[str, Any], path_b: dict[str, Any]) -> dict[str, Any]:
    """Validate whether Path B is genuinely independent from Path A.

    Path descriptors are dicts of the form::

        {
            "method_family": str,
            "representation": str,
            "differences": list[str],
        }

    Returns:
        ``{"accepted": bool, "reasons": list[str]}``.
    """
    a = path_a or {}
    b = path_b or {}
    reasons: list[str] = []

    family_a = str(a.get("method_family") or "").strip()
    family_b = str(b.get("method_family") or "").strip()
    repr_a = str(a.get("representation") or "").strip()
    repr_b = str(b.get("representation") or "").strip()

    raw_diffs = b.get("differences") or []
    diffs = [str(item).strip() for item in raw_diffs if str(item).strip()]
    diff_set = set(diffs)

    substantive = sorted(diff_set & SUBSTANTIVE_DIFFERENCES)
    pseudo = sorted(diff_set & PSEUDO_INDEPENDENT_DIFFERENCES)
    same_structure = (family_a == family_b) and (repr_a == repr_b)

    if not diffs:
        reasons.append("pseudo-independent Path B rejected: differences list is empty")
    elif not substantive:
        if pseudo:
            reasons.append(
                "pseudo-independent Path B rejected: only superficial differences "
                f"declared ({', '.join(pseudo)})"
            )
        else:
            reasons.append(
                "pseudo-independent Path B rejected: no substantive methodological "
                f"difference declared ({', '.join(sorted(diff_set))})"
            )

    if same_structure:
        reasons.append(
            "contradictory Path B rejected: method_family and representation are "
            f"identical to Path A ({family_a!r}, {repr_a!r})"
        )

    if reasons:
        return {"accepted": False, "reasons": reasons}

    return {
        "accepted": True,
        "reasons": [
            "heterogeneous Path B accepted with substantive difference(s): "
            + ", ".join(substantive)
        ],
    }


def decide_path_c(
    *,
    verdict_ab: str,
    material_disagreement: bool,
    budget_remaining: float,
    budget_required: float = 1.0,
    resolution_method: str = "physical_evidence",
) -> dict[str, Any]:
    """Decide whether to escalate to Path C (third-path verification).

    Returns:
        ``{"enabled": bool, "reasons": list[str]}``.
    """
    reasons: list[str] = []

    if resolution_method in FORBIDDEN_PATH_C_METHODS:
        reasons.append(
            f"resolution_method={resolution_method!r} is forbidden: "
            "majority/model voting cannot replace physical evidence"
        )

    if verdict_ab != "disagree":
        reasons.append(
            f"verdict_ab={verdict_ab!r} is not 'disagree'; Path C escalation not needed"
        )

    if not material_disagreement:
        reasons.append(
            "disagreement is not material; Path C escalation not warranted"
        )

    if budget_remaining < budget_required:
        reasons.append(
            f"insufficient budget for Path C (remaining={budget_remaining}, "
            f"required={budget_required})"
        )

    if reasons:
        return {"enabled": False, "reasons": reasons}

    return {
        "enabled": True,
        "reasons": [
            "Path C enabled: material A/B disagreement with sufficient budget "
            f"using resolution_method={resolution_method!r}"
        ],
    }
