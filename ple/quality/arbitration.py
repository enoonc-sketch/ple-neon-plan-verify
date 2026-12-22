"""Multi-path arbitration, algorithm F1 (Rev 3.0 section 12.3; M-08).

Two materially different calculation paths are compared value by
value under the mixed tolerance of section 11.5. Agreement means the
paths corroborate each other; disagreement means the value is
unresolved and the finalize gate must block -- there is no majority
vote, no averaging, and no "two out of three wins". An unresolved
conflict stays HIGH_RISK until a human or a corrected path resolves
it.

At the calculation-record layer (``arbitrate_calculations``), pairwise
arbitration compares only the SAME quantity (shared parameter name,
compatible context, and checked unit dimensions). Unshared quantities
or calculations from different contexts are recorded as
``not_comparable`` rather than false disagreements, while conflicts on
shared quantities are localized into input/evidence, unit/context,
formula/method, or unresolved escalation layers.

Standard library only. The ``units`` registry is used only to parse
dimensions and convert a second path's output into the first path's
units when the two paths state the same quantity in different
(convertible) units.
"""

from __future__ import annotations

import math

from ..engineering import units

__all__ = [
    "compare_values",
    "arbitrate",
    "arbitrate_calculations",
    "finalize_gate",
]

# Fallback tolerances when neither calculation declares any
# (section 11.5): exact agreement to within floating-point noise.
_DEFAULT_ABS_TOL = 0.0
_DEFAULT_REL_TOL = 1e-9

_CONTEXT_KEYS = ("context", "task_id", "scenario")
_STANDARD_KEYS = ("standard", "code_edition", "governing_standard")

_LAYER_NEXT_STEPS = {
    "input_evidence": (
        "Compare raw input parameters and source evidence locations "
        "between both calculation paths."
    ),
    "unit_context": (
        "Verify unit conversions, dimensional consistency, coordinate "
        "systems, governing standard edition, and boundary/scenario context."
    ),
    "formula_method": (
        "Audit governing equations, solution method, initial assumptions, "
        "convergence criteria, and numerical tolerances."
    ),
    "unresolved": (
        "Escalate to Path C physical-evidence verification or human "
        "engineering review; do not resolve by majority vote."
    ),
}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def compare_values(a, b, abs_tol, rel_tol):
    """Compares two numbers under the mixed tolerance (section 11.5).

    ``|a - b| <= abs_tol + rel_tol * max(|a|, |b|)``. Near-zero values
    rely on ``abs_tol`` because the relative term vanishes there.
    Non-finite values never agree.
    """
    if not _is_number(a) or not _is_number(b):
        return False
    if not (math.isfinite(a) and math.isfinite(b)):
        return False
    return abs(a - b) <= abs_tol + rel_tol * max(abs(a), abs(b))


def _rel_diff(a, b):
    """Relative difference against the larger magnitude (0 when both 0)."""
    scale = max(abs(a), abs(b))
    if scale == 0:
        return 0.0
    return abs(a - b) / scale


def arbitrate(path_a, path_b, abs_tol, rel_tol):
    """Compares two paths' ``{name: value}`` dicts under one tolerance.

    Returns ``{"verdict": "agree"|"disagree", "compared": [{name, a,
    b, passed}], "max_rel_diff": float}``. A name present in only one
    path cannot be corroborated and fails. ``max_rel_diff`` is the
    largest relative difference over the compared names (0.0 when
    there is nothing to compare).
    """
    path_a = path_a or {}
    path_b = path_b or {}
    compared = []
    max_rel_diff = 0.0
    for name in sorted(set(path_a) | set(path_b)):
        a = path_a.get(name)
        b = path_b.get(name)
        if not _is_number(a) or not _is_number(b):
            compared.append({
                "name": name, "a": a, "b": b, "passed": False,
            })
            continue
        passed = compare_values(a, b, abs_tol, rel_tol)
        max_rel_diff = max(max_rel_diff, _rel_diff(a, b))
        compared.append({"name": name, "a": a, "b": b, "passed": passed})
    verdict = "agree" if all(entry["passed"] for entry in compared) \
        and compared else "disagree"
    return {
        "verdict": verdict,
        "compared": compared,
        "max_rel_diff": max_rel_diff,
    }


def _calc_output_values(calc):
    """Extracts ``{name: (value, unit)}`` from a calculation record."""
    values = {}
    for name, out in (calc.get("output") or {}).items():
        if isinstance(out, dict) and _is_number(out.get("value")):
            values[name] = (out["value"], out.get("unit") or "")
        elif _is_number(out):
            values[name] = (out, "")
    return values


def _tolerances(calc_a, calc_b):
    """Tolerances from calc_a, falling back to calc_b, then defaults."""
    for calc in (calc_a, calc_b):
        tolerances = (calc or {}).get("tolerances") or {}
        abs_tol = tolerances.get("abs_tol")
        rel_tol = tolerances.get("rel_tol")
        if abs_tol is not None or rel_tol is not None:
            return (
                float(abs_tol) if abs_tol is not None
                else _DEFAULT_ABS_TOL,
                float(rel_tol) if rel_tol is not None
                else _DEFAULT_REL_TOL,
            )
    return _DEFAULT_ABS_TOL, _DEFAULT_REL_TOL


def _contexts_conflict(calc_a, calc_b):
    """Returns True when any context key is declared on both sides and differs."""
    for key in _CONTEXT_KEYS:
        val_a = calc_a.get(key)
        val_b = calc_b.get(key)
        if val_a is not None and val_a != "" and val_b is not None and val_b != "":
            if val_a != val_b:
                return True
    return False


def _inputs_differ(calc_a, calc_b):
    """Returns True when the two calculation records declare different inputs."""
    inputs_a = calc_a.get("inputs")
    inputs_b = calc_b.get("inputs")
    if isinstance(inputs_a, dict) and isinstance(inputs_b, dict):
        return inputs_a != inputs_b
    if isinstance(inputs_a, dict) or isinstance(inputs_b, dict):
        return True
    def _scalar_set(v):
        if not isinstance(v, (list, tuple, set)):
            return set()
        return {x for x in v if isinstance(x, (str, int, float))}
    set_a = _scalar_set(inputs_a)
    set_b = _scalar_set(inputs_b)
    return set_a != set_b


def _standards_differ(calc_a, calc_b):
    """Returns True when any standard/code-edition key is declared on both sides and differs."""
    for key in _STANDARD_KEYS:
        val_a = calc_a.get(key)
        val_b = calc_b.get(key)
        if val_a is not None and val_a != "" and val_b is not None and val_b != "":
            if val_a != val_b:
                return True
    return False


def _formulas_differ(calc_a, calc_b):
    """Returns True when method or equations_or_reference differ between paths."""
    if calc_a.get("method") != calc_b.get("method"):
        return True
    eq_a = list(calc_a.get("equations_or_reference") or [])
    eq_b = list(calc_b.get("equations_or_reference") or [])
    return eq_a != eq_b


def _localize_disagreement(calc_a, calc_b, unit_a, unit_b, is_unconvertible):
    """Classifies a disagreement into input/unit/formula/unresolved layers."""
    if _inputs_differ(calc_a, calc_b):
        return "input_evidence", _LAYER_NEXT_STEPS["input_evidence"]
    if is_unconvertible or unit_a != unit_b or _standards_differ(calc_a, calc_b):
        return "unit_context", _LAYER_NEXT_STEPS["unit_context"]
    if _formulas_differ(calc_a, calc_b):
        return "formula_method", _LAYER_NEXT_STEPS["formula_method"]
    return "unresolved", _LAYER_NEXT_STEPS["unresolved"]


def _affected_deliverables(ledger, failed_names):
    """Lists sorted deliverable paths whose parameter list intersects failed_names."""
    if not failed_names:
        return []
    deliverables = (ledger or {}).get("deliverables") or {}
    if not isinstance(deliverables, dict):
        return []
    failed_set = set(failed_names)
    affected = []
    for path, params in deliverables.items():
        if isinstance(params, (list, tuple, set)) and ({p for p in params if isinstance(p, (str, int, float))} & failed_set):
            affected.append(path)
    return sorted(affected)


def arbitrate_calculations(calc_a, calc_b, ledger):
    """Arbitrates two calculation records from the ledger.

    Only quantities with the same name and compatible context are
    compared. Unshared names or records with conflicting context keys
    (``context``, ``task_id``, ``scenario``) are reported in
    ``not_comparable_names`` and do not cause a ``disagree`` verdict.
    Shared names with inconvertible dimensions remain ``disagree``.

    Returns a dict containing:
        - ``verdict``: ``"agree"`` | ``"disagree"`` | ``"not_comparable"``
        - ``compared``: list of compared entries with ``unit_a``/``unit_b``
          (and ``layer`` for failed entries)
        - ``max_rel_diff``: float
        - ``not_comparable_names``: sorted list of unshared/context-mismatched names
        - ``unresolved``: list of dicts detailing each failed shared quantity
        - ``affected_deliverables``: sorted list of impacted deliverable paths
        - ``forbidden_parameters``: sorted list of failed parameter names
    """
    calc_a = calc_a or {}
    calc_b = calc_b or {}
    abs_tol, rel_tol = _tolerances(calc_a, calc_b)
    values_a = _calc_output_values(calc_a)
    values_b = _calc_output_values(calc_b)

    all_names = sorted(set(values_a) | set(values_b))
    if _contexts_conflict(calc_a, calc_b):
        return {
            "verdict": "not_comparable",
            "compared": [],
            "max_rel_diff": 0.0,
            "not_comparable_names": all_names,
            "unresolved": [],
            "affected_deliverables": [],
            "forbidden_parameters": [],
        }

    shared_names = sorted(set(values_a) & set(values_b))
    not_comparable_names = sorted(set(values_a) ^ set(values_b))

    if not shared_names:
        return {
            "verdict": "not_comparable",
            "compared": [],
            "max_rel_diff": 0.0,
            "not_comparable_names": not_comparable_names,
            "unresolved": [],
            "affected_deliverables": [],
            "forbidden_parameters": [],
        }

    path_a = {}
    path_b = {}
    unconvertible = set()
    unit_pairs = {}

    for name in shared_names:
        value_a, unit_a = values_a[name]
        value_b, unit_b = values_b[name]
        unit_pairs[name] = (unit_a, unit_b)
        path_a[name] = value_a

        try:
            dims_a = units.parse_unit(unit_a)[2]
            dims_b = units.parse_unit(unit_b)[2]
        except units.DimensionalError:
            if unit_a == unit_b:
                path_b[name] = value_b
            else:
                unconvertible.add(name)
                path_b[name] = value_b
            continue

        if dims_a != dims_b:
            unconvertible.add(name)
            path_b[name] = value_b
        elif unit_a == unit_b:
            path_b[name] = value_b
        else:
            try:
                path_b[name] = units.convert(value_b, unit_b, unit_a)
            except units.DimensionalError:
                unconvertible.add(name)
                path_b[name] = value_b

    result = arbitrate(path_a, path_b, abs_tol, rel_tol)
    unresolved = []
    failed_names = []

    for entry in result["compared"]:
        name = entry["name"]
        unit_a, unit_b = unit_pairs[name]
        entry["unit_a"] = unit_a
        entry["unit_b"] = unit_b
        is_unconv = name in unconvertible
        if is_unconv:
            entry["passed"] = False
        if not entry["passed"]:
            layer, next_step = _localize_disagreement(
                calc_a, calc_b, unit_a, unit_b, is_unconv
            )
            entry["layer"] = layer
            failed_names.append(name)
            unresolved.append({
                "name": name,
                "layer": layer,
                "a": entry["a"],
                "b": entry["b"],
                "unit_a": unit_a,
                "unit_b": unit_b,
                "next_step": next_step,
            })

    if failed_names:
        result["verdict"] = "disagree"
    else:
        result["verdict"] = "agree"

    forbidden_parameters = sorted(failed_names)
    result["not_comparable_names"] = not_comparable_names
    result["unresolved"] = unresolved
    result["affected_deliverables"] = _affected_deliverables(
        ledger, forbidden_parameters
    )
    result["forbidden_parameters"] = forbidden_parameters
    return result


def finalize_gate(ledger, critic_findings, arbitration_results):
    """Decides whether a task may finalize (Rev 3.0 sections 12.3, 13.3).

    ``allow`` is False when any of these hold:

    - any critic finding has severity ``"error"``;
    - any arbitration result has verdict ``"disagree"``;
    - any ledger risk with level ``"high"`` is unresolved.

    There is no majority vote: an unresolved conflict stays HIGH_RISK
    and blocks finalizing until it is resolved. ``not_comparable``
    arbitration pairs do not block finalizing and are disclosed in
    ``limitations``. ``limitations`` lists everything the final message
    must disclose: critic warnings, unresolved risks and questions,
    arbitration outcomes, and the absence of arbitration evidence when
    no arbitration was run.
    """
    ledger = ledger or {}
    critic_findings = critic_findings or []
    arbitration_results = arbitration_results or []
    blockers = []
    limitations = []

    for finding in critic_findings:
        message = finding.get("message", "")
        if finding.get("severity") == "error":
            blockers.append(f"critic error: {message}")
        elif finding.get("severity") == "warning":
            limitations.append(f"critic warning: {message}")

    for result in arbitration_results:
        if not isinstance(result, dict):
            continue
        verdict = result.get("verdict")
        if verdict == "disagree":
            failed = [entry["name"] for entry in
                      result.get("compared") or []
                      if not entry.get("passed")]
            detail = ", ".join(failed) if failed else "values differ"
            layers = sorted({
                entry["layer"] for entry in result.get("compared") or []
                if not entry.get("passed") and entry.get("layer")
            })
            forbidden = result.get("forbidden_parameters") or []
            extra = []
            if layers:
                extra.append(f"layer={','.join(layers)}")
            if forbidden:
                extra.append(f"forbidden={','.join(forbidden)}")
            suffix = f" [{'; '.join(extra)}]" if extra else ""
            blockers.append(
                "arbitration disagree: independent calculation paths "
                f"conflict on {detail} (max rel diff "
                f"{result.get('max_rel_diff')}){suffix}"
            )
            limitations.append(
                "independent calculation paths disagree on "
                f"{detail}; the conflict is unresolved"
            )
        elif verdict == "not_comparable":
            limitations.append(
                "calculation pair not comparable: no shared quantities "
                "under a common context for pairwise arbitration"
            )
        elif verdict == "agree":
            limitations.append(
                "independent calculation paths agree within tolerance "
                f"(max rel diff {result.get('max_rel_diff')})"
            )

    if not arbitration_results:
        limitations.append(
            "no arbitration evidence: final values rest on a single "
            "calculation path"
        )

    for risk in ledger.get("risks") or []:
        if not isinstance(risk, dict):
            continue
        level = risk.get("level", "?")
        description = risk.get("description", "")
        if risk.get("resolved"):
            limitations.append(
                f"risk ({level}, resolved): {description}"
            )
        else:
            limitations.append(f"risk ({level}, unresolved): {description}")
            if level == "high":
                blockers.append(
                    f"unresolved high risk: {description}"
                )

    for question in ledger.get("unresolved_questions") or []:
        limitations.append(f"unresolved question: {question}")

    return {
        "allow": not blockers,
        "blockers": blockers,
        "limitations": limitations,
    }
