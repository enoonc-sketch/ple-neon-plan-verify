"""Generic validators over plain ledger / deliverable data
(Rev 3.0 section 11.4, section 15.4 Phase 3).

These checks catch the failure modes of the wind trial without
knowing anything about any one task: one constant pasted across all
scenarios, the same quantity reported differently in two places, part
quantities that do not add up to their stated total, and a value that
disagrees with the catalogue it cites. They run over plain dicts and
lists, so they can validate a ledger, a deliverable table, or any
other structured record the harness produces.

Every check returns issue dicts of the form
``{"severity": "error"|"warning", "code": ..., "message": ...,
"location": ...}``, matching :func:`ple.engineering.ledger.
validate_ledger`. Standard library only; imports ``ledger`` and
``units`` from this package.
"""

try:
    from . import ledger, units
except ImportError:  # pragma: no cover - standalone import
    import ledger  # type: ignore
    import units  # type: ignore

DEFAULT_ABS_TOL = 0.0
DEFAULT_REL_TOL = 1e-9


def _issue(severity, code, message, location=""):
    return {
        "severity": severity,
        "code": code,
        "message": message,
        "location": location,
    }


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _within_tol(a, b, abs_tol, rel_tol):
    """Mixed tolerance of Rev 3.0 section 11.5."""
    return abs(a - b) <= abs_tol + rel_tol * max(abs(a), abs(b))


def _scenario_ids(ledger_dict):
    ids = []
    for entry in ledger_dict.get("scenarios") or []:
        if isinstance(entry, str):
            ids.append(entry)
        elif isinstance(entry, dict) and isinstance(
                entry.get("scenario_id"), (str, int, float)):
            ids.append(entry["scenario_id"])
    return ids


def check_scenarios_complete(ledger_dict):
    """Checks per-scenario parameters against the scenario list.

    A parameter is per-scenario when it carries a non-empty
    ``per_scenario`` map. Every scenario id must have a value
    (``V_SCENARIO_MISSING``, error), and a value that is identical
    across every scenario without a justification in ``notes`` is
    flagged (``V_SCENARIO_CONSTANT``, warning) -- one constant pasted
    across 12 scenarios is how the wind trial lost its scenario
    families.
    """
    ledger.normalize_ledger_sections(ledger_dict)
    issues = []
    if not isinstance(ledger_dict, dict):
        return [_issue("error", "V_SCHEMA",
                       "ledger must be a JSON object", "")]
    scenario_ids = _scenario_ids(ledger_dict)
    params = ledger_dict.get("parameters")
    if not isinstance(params, dict):
        params = {}
    for name, param in params.items():
        if not isinstance(param, dict):
            continue
        where = f"parameters.{name}"
        per_scenario = param.get("per_scenario") or {}
        if not isinstance(per_scenario, dict) or not per_scenario:
            continue
        for sid in scenario_ids:
            if sid not in per_scenario:
                issues.append(_issue(
                    "error", "V_SCENARIO_MISSING",
                    f"no value for scenario {sid}", where))
        values = [per_scenario[sid] for sid in scenario_ids
                  if sid in per_scenario]
        if len(values) > 1 and all(v == values[0] for v in values) \
                and not param.get("notes"):
            issues.append(_issue(
                "warning", "V_SCENARIO_CONSTANT",
                "the same value in every scenario needs a "
                "justification note",
                where))
    return issues


def check_cross_table(entries, abs_tol=DEFAULT_ABS_TOL,
                      rel_tol=DEFAULT_REL_TOL):
    """Checks that several reports of one quantity agree.

    Args:
        entries: ``[(label, value, unit), ...]`` reporting the SAME
            quantity from different places (different tables, the
            narrative, the register). Units are converted to the first
            entry's unit when they differ; incompatible units are a
            mismatch.
        abs_tol, rel_tol: Mixed tolerance (Rev 3.0 section 11.5).

    Returns:
        One ``V_CROSS_TABLE_MISMATCH`` issue per disagreeing pair.
    """
    issues = []
    entries = list(entries or [])
    if len(entries) < 2:
        return issues
    base_label, base_value, base_unit = entries[0]
    if not _is_number(base_value):
        return [_issue("error", "V_CROSS_TABLE_MISMATCH",
                       f"{base_label!r} reports a non-numeric value",
                       str(base_label))]
    for label, value, unit in entries[1:]:
        where = str(label)
        if not _is_number(value):
            issues.append(_issue(
                "error", "V_CROSS_TABLE_MISMATCH",
                f"{label!r} reports a non-numeric value", where))
            continue
        converted = value
        if (unit is None) != (base_unit is None) \
                or (unit is not None and base_unit is not None
                    and (str(unit) == "") != (str(base_unit) == "")):
            issues.append(_issue(
                "error", "V_CROSS_TABLE_MISMATCH",
                f"{label!r} unit {unit!r} cannot be compared with "
                f"{base_label!r} unit {base_unit!r}: one side states "
                "no unit", where))
            continue
        if unit is not None and base_unit is not None \
                and str(unit) != str(base_unit):
            try:
                converted = units.convert(value, str(unit),
                                          str(base_unit))
            except Exception as exc:
                issues.append(_issue(
                    "error", "V_CROSS_TABLE_MISMATCH",
                    f"{label!r} unit {unit!r} cannot be compared with "
                    f"{base_label!r} unit {base_unit!r}: {exc}",
                    where))
                continue
        if not _is_number(converted) or converted != converted \
                or converted in (float("inf"), float("-inf")):
            issues.append(_issue(
                "error", "V_CROSS_TABLE_MISMATCH",
                f"{label!r} reports a non-finite value", where))
            continue
        if not _within_tol(base_value, converted, abs_tol, rel_tol):
            issues.append(_issue(
                "error", "V_CROSS_TABLE_MISMATCH",
                f"{base_label!r} reports {base_value} {base_unit or ''}"
                f" but {label!r} reports {value} {unit or ''} "
                f"(beyond abs_tol={abs_tol}, rel_tol={rel_tol})",
                where))
    return issues


def check_parts_sum(parts, total, abs_tol=DEFAULT_ABS_TOL,
                    rel_tol=DEFAULT_REL_TOL):
    """Checks that part quantities add up to their stated total.

    Args:
        parts: ``[(label, value), ...]``.
        total: The stated total the parts must sum to.
        abs_tol, rel_tol: Mixed tolerance (Rev 3.0 section 11.5).

    Returns:
        A single ``V_PARTS_SUM_MISMATCH`` issue when
        ``sum(parts) != total`` beyond tolerance, else ``[]``.
    """
    parts = list(parts or [])
    if not _is_number(total):
        return [_issue("error", "V_PARTS_SUM_MISMATCH",
                       "total is not a number", "")]
    for label, value in parts:
        if not _is_number(value):
            return [_issue("error", "V_PARTS_SUM_MISMATCH",
                           f"part {label!r} is not a number",
                           str(label))]
    summed = sum(value for _, value in parts)
    if not _within_tol(summed, total, abs_tol, rel_tol):
        return [_issue(
            "error", "V_PARTS_SUM_MISMATCH",
            f"parts sum to {summed} but the stated total is {total} "
            f"(beyond abs_tol={abs_tol}, rel_tol={rel_tol})",
            "")]
    return []


def check_catalogue(ledger_dict, catalogue, abs_tol=DEFAULT_ABS_TOL,
                    rel_tol=DEFAULT_REL_TOL):
    """Checks ledger parameters against a supplied catalogue.

    Args:
        ledger_dict: Ledger whose parameters may carry
            ``catalogue_ref``: ``{"code": ..., "field": ...}``.
        catalogue: ``{code: {field: value}}`` supplied by the caller
            (read from the task files); the harness never embeds
            catalogue data itself.
        abs_tol, rel_tol: Mixed tolerance for numeric comparison.

    Returns:
        One ``V_CATALOGUE_MISMATCH`` issue per parameter whose value
        disagrees with its catalogue entry, or whose catalogue entry
        is missing.
    """
    issues = []
    if not isinstance(ledger_dict, dict):
        return [_issue("error", "V_SCHEMA",
                       "ledger must be a JSON object", "")]
    catalogue = catalogue or {}
    params = ledger_dict.get("parameters")
    if not isinstance(params, dict):
        params = {}
    for name, param in params.items():
        if not isinstance(param, dict):
            continue
        ref = param.get("catalogue_ref")
        if not isinstance(ref, dict):
            continue
        where = f"parameters.{name}"
        code = ref.get("code")
        field = ref.get("field")
        entry = catalogue.get(code) if isinstance(catalogue, dict) \
            and isinstance(code, (str, int, float)) else None
        if not isinstance(entry, dict) or not isinstance(
                field, (str, int, float)) or field not in entry:
            issues.append(_issue(
                "error", "V_CATALOGUE_MISMATCH",
                f"catalogue has no entry for {code!r} / {field!r}",
                where))
            continue
        expected = entry[field]
        value = param.get("value")
        if _is_number(value) and _is_number(expected):
            if not _within_tol(value, expected, abs_tol, rel_tol):
                issues.append(_issue(
                    "error", "V_CATALOGUE_MISMATCH",
                    f"value {value} disagrees with catalogue "
                    f"{code!r} / {field!r} value {expected}",
                    where))
        elif value != expected:
            issues.append(_issue(
                "error", "V_CATALOGUE_MISMATCH",
                f"value {value!r} disagrees with catalogue "
                f"{code!r} / {field!r} value {expected!r}",
                where))
    return issues


def _normalise_cross_tables(cross_tables):
    """Normalises a cross-table spec to (entries, abs_tol, rel_tol)."""
    for spec in cross_tables or []:
        if isinstance(spec, dict):
            yield (spec.get("entries") or [],
                   spec.get("abs_tol", DEFAULT_ABS_TOL),
                   spec.get("rel_tol", DEFAULT_REL_TOL))
        else:
            yield (spec, DEFAULT_ABS_TOL, DEFAULT_REL_TOL)


def _normalise_sums(sums):
    """Normalises a parts-sum spec to (parts, total, abs_tol, rel_tol)."""
    for spec in sums or []:
        if isinstance(spec, dict):
            yield (spec.get("parts") or [],
                   spec.get("total"),
                   spec.get("abs_tol", DEFAULT_ABS_TOL),
                   spec.get("rel_tol", DEFAULT_REL_TOL))
        else:
            parts, total = spec
            yield (parts, total, DEFAULT_ABS_TOL, DEFAULT_REL_TOL)


def validate_all(ledger_dict, families=None, cross_tables=None,
                 sums=None, catalogue=None, units=None):
    """Runs every validator over a ledger and returns all issues.

    Runs :func:`ledger.validate_ledger` (with the given unit registry
    when supplied), the scenario checks, register coverage against the
    enumerated ``families`` (each missing family becomes a
    ``V_REGISTER_COVERAGE`` issue), and the supplied cross-table,
    parts-sum and catalogue checks.

    Args:
        ledger_dict: Ledger dict.
        families: Enumerated check families, each ``{"key": ...}``
            (see :func:`ledger.register_coverage`).
        cross_tables: List of cross-table specs: either a list of
            ``(label, value, unit)`` entries, or a dict with
            ``entries`` / ``abs_tol`` / ``rel_tol``.
        sums: List of parts-sum specs: either ``(parts, total)`` or a
            dict with ``parts`` / ``total`` / ``abs_tol`` /
            ``rel_tol``.
        catalogue: ``{code: {field: value}}`` for
            :func:`check_catalogue`.
        units: Optional unit registry passed to
            ``ledger.validate_ledger``.
    """
    issues = list(ledger.validate_ledger(ledger_dict, units=units))
    issues.extend(check_scenarios_complete(ledger_dict))
    if families:
        coverage = ledger.register_coverage(ledger_dict, families)
        for key in coverage["missing"]:
            issues.append(_issue(
                "error", "V_REGISTER_COVERAGE",
                f"check family {key!r} has no register row "
                "(unscored however correct its values are)",
                "register"))
    for entries, abs_tol, rel_tol in _normalise_cross_tables(cross_tables):
        issues.extend(check_cross_table(entries, abs_tol, rel_tol))
    for parts, total, abs_tol, rel_tol in _normalise_sums(sums):
        issues.extend(check_parts_sum(parts, total, abs_tol, rel_tol))
    if catalogue is not None:
        issues.extend(check_catalogue(ledger_dict, catalogue))
    return issues
