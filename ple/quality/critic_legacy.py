"""Independent critic (Rev 3.0 section 12.2, table 14; section 5.1 M-08).

The critic re-checks the ledger and the delivered files against the
plan, independently of the worker that produced them. It runs five
check classes:

- ``boundary``: boundary conditions omitted -- every scenario in the
  ledger has values for every per-scenario parameter, and every plan
  deliverable path exists in the delivered files.
- ``visual_symbol``: sign / decimal / symbol errors -- a per-scenario
  value that flips sign across scenarios without a notes
  justification, and values carrying more decimal places than the
  source data supports.
- ``units_coordinates``: unit / coordinate errors -- every ledger
  parameter unit parses, every calculation's dimensional check passed,
  and deliverable table units agree with the ledger for the same named
  quantity.
- ``standards_tables``: standard / table errors -- every register row
  cites a document and clause, every calculation cites its equations
  or reference, and every verification-plan family has at least one
  register row.
- ``format``: deliverable format errors -- the delivered path and
  format match the plan, and every required section is present.

Standard library only, no file I/O: the caller supplies the ledger
dict, already-parsed deliverable metadata, and the plan dict. The
critic never invents a PASS for something it could not check -- it
only reports findings; the absence of a finding means nothing was
flagged, not that the item was verified.
"""

from __future__ import annotations

import math
from decimal import Decimal

from ..engineering import units

__all__ = ["run_critic"]

CHECK_CLASSES = (
    "boundary",
    "visual_symbol",
    "units_coordinates",
    "standards_tables",
    "format",
)

# A value carrying more decimal places than this, while the ledger's
# source parameters carry at most two, is false precision (table 14).
_MAX_DECIMAL_PLACES = 6
_SOURCE_MAX_DECIMAL_PLACES = 2


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _decimal_places(value):
    """Counts the fractional digits of a finite number.

    Uses the shortest decimal that round-trips the float, so 28.75
    counts as 2 and 1.1234567 counts as 7. Trailing zeros do not
    count: 1.5000000 is 1.5, i.e. 1 place.
    """
    if not _is_number(value) or not math.isfinite(value):
        return 0
    dec = Decimal(str(value)).normalize()
    exponent = dec.as_tuple().exponent
    return -exponent if exponent < 0 else 0


def _finding(check_class, severity, location, evidence_id, message):
    return {
        "check_class": check_class,
        "severity": severity,
        "location": location,
        "evidence_id": evidence_id,
        "message": message,
    }


def _plan_deliverables(plan):
    """Returns the plan's deliverable list, tolerating dict or object."""
    if isinstance(plan, dict):
        return list(plan.get("deliverables") or [])
    return list(getattr(plan, "deliverables", None) or [])


def _deliverable_field(item, name):
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _verification_families(plan):
    if isinstance(plan, dict):
        return list(plan.get("verification_plan") or [])
    return list(getattr(plan, "verification_plan", None) or [])


def _family_key(family):
    if isinstance(family, dict):
        return family.get("key")
    return getattr(family, "key", None)


def _check_boundary(ledger, deliverables, plan, findings):
    """Boundary conditions omitted (table 14, class 1)."""
    scenarios = ledger.get("scenarios") or []
    scenario_ids = [
        entry.get("scenario_id") for entry in scenarios
        if isinstance(entry, dict) and entry.get("scenario_id")
    ]
    for name, param in (ledger.get("parameters") or {}).items():
        if not isinstance(param, dict):
            continue
        per_scenario = param.get("per_scenario") or {}
        if not per_scenario:
            continue
        evidence_id = (param.get("evidence_ids") or [None])[0]
        for scenario_id in scenario_ids:
            if scenario_id not in per_scenario:
                findings.append(_finding(
                    "boundary", "error", f"parameters.{name}", evidence_id,
                    f"parameter {name!r} has no value for scenario "
                    f"{scenario_id!r}",
                ))
    for item in _plan_deliverables(plan):
        path = _deliverable_field(item, "path")
        if path and path not in (deliverables or {}):
            findings.append(_finding(
                "boundary", "error", path, None,
                f"plan deliverable {path!r} was not delivered",
            ))


def _check_visual_symbol(ledger, findings):
    """Sign / decimal / symbol errors (table 14, class 2)."""
    source_places = 0
    for param in (ledger.get("parameters") or {}).values():
        if not isinstance(param, dict):
            continue
        if param.get("provenance") == "source" \
                and _is_number(param.get("value")):
            source_places = max(source_places,
                                _decimal_places(param["value"]))
    for name, param in (ledger.get("parameters") or {}).items():
        if not isinstance(param, dict):
            continue
        per_scenario = param.get("per_scenario") or {}
        numbers = {sid: value for sid, value in per_scenario.items()
                   if _is_number(value)}
        if not numbers:
            continue
        evidence_id = (param.get("evidence_ids") or [None])[0]
        location = f"parameters.{name}"
        signs = {1 if value > 0 else -1 if value < 0 else 0
                 for value in numbers.values()}
        nonzero_signs = {sign for sign in signs if sign != 0}
        if len(nonzero_signs) > 1 and not param.get("notes"):
            findings.append(_finding(
                "visual_symbol", "error", location, evidence_id,
                f"parameter {name!r} flips sign across scenarios "
                f"({sorted(numbers.values())}) with no notes "
                "justification",
            ))
        if source_places <= _SOURCE_MAX_DECIMAL_PLACES:
            for sid, value in sorted(numbers.items()):
                if _decimal_places(value) > _MAX_DECIMAL_PLACES:
                    findings.append(_finding(
                        "visual_symbol", "warning", location, evidence_id,
                        f"parameter {name!r} value for scenario {sid!r} "
                        f"({value}) carries more than "
                        f"{_MAX_DECIMAL_PLACES} decimal places while "
                        "the ledger's source parameters carry at most "
                        f"{_SOURCE_MAX_DECIMAL_PLACES}",
                    ))
    for calc in ledger.get("calculations") or []:
        if not isinstance(calc, dict):
            continue
        if source_places > _SOURCE_MAX_DECIMAL_PLACES:
            continue
        for out_name, out in (calc.get("output") or {}).items():
            if isinstance(out, dict) and _is_number(out.get("value")) \
                    and _decimal_places(out["value"]) > _MAX_DECIMAL_PLACES:
                findings.append(_finding(
                    "visual_symbol", "warning",
                    f"calculations.{calc.get('calc_id', '?')}", None,
                    f"calculation output {out_name!r} ({out['value']}) "
                    f"carries more than {_MAX_DECIMAL_PLACES} decimal "
                    "places while the ledger's source parameters carry "
                    f"at most {_SOURCE_MAX_DECIMAL_PLACES}",
                ))


def _check_units_coordinates(ledger, deliverables, findings):
    """Unit / coordinate errors (table 14, class 3)."""
    for name, param in (ledger.get("parameters") or {}).items():
        if not isinstance(param, dict):
            continue
        unit = param.get("unit")
        if not isinstance(unit, str):
            continue
        try:
            units.parse_unit(unit)
        except units.DimensionalError as exc:
            findings.append(_finding(
                "units_coordinates", "error", f"parameters.{name}",
                (param.get("evidence_ids") or [None])[0],
                f"parameter {name!r} has an unparsable unit {unit!r}: "
                f"{exc}",
            ))
    for index, row in enumerate(ledger.get("register") or []):
        if not isinstance(row, dict):
            continue
        row_unit = row.get("units")
        if isinstance(row_unit, str) and row_unit.strip():
            try:
                units.parse_unit(row_unit)
            except units.DimensionalError as exc:
                findings.append(_finding(
                    "units_coordinates", "error", f"register[{index}]",
                    None,
                    f"register row has an unparsable unit "
                    f"{row_unit!r}: {exc}",
                ))
    for calc in ledger.get("calculations") or []:
        if not isinstance(calc, dict):
            continue
        for out_name, out in (calc.get("output") or {}).items():
            if isinstance(out, dict) and isinstance(out.get("unit"), str) \
                    and out["unit"].strip():
                try:
                    units.parse_unit(out["unit"])
                except units.DimensionalError as exc:
                    findings.append(_finding(
                        "units_coordinates", "error",
                        f"calculations.{calc.get('calc_id', '?')}", None,
                        f"calculation output {out_name!r} has an "
                        f"unparsable unit {out['unit']!r}: {exc}",
                    ))
        if calc.get("unit_check") != "pass":
            findings.append(_finding(
                "units_coordinates", "error",
                f"calculations.{calc.get('calc_id', '?')}", None,
                f"calculation {calc.get('calc_id', '?')!r} unit_check is "
                f"{calc.get('unit_check')!r}, not 'pass'",
            ))
    params = ledger.get("parameters") or {}
    for path, meta in (deliverables or {}).items():
        if not isinstance(meta, dict):
            continue
        for table_name, table in (meta.get("tables") or {}).items():
            if not isinstance(table, dict):
                continue
            columns = table.get("columns") or []
            table_units = table.get("units") or []
            for index, column in enumerate(columns):
                if column not in params or index >= len(table_units):
                    continue
                param = params[column]
                if not isinstance(param, dict):
                    continue
                ledger_unit = param.get("unit") or ""
                table_unit = table_units[index] or ""
                try:
                    _, _, ledger_dims = units.parse_unit(ledger_unit)
                    _, _, table_dims = units.parse_unit(table_unit)
                except units.DimensionalError as exc:
                    findings.append(_finding(
                        "units_coordinates", "error", path, None,
                        f"table {table_name!r} in {path!r} has an "
                        f"unparsable unit {table_unit!r} for column "
                        f"{column!r}: {exc}",
                    ))
                    continue
                if ledger_dims != table_dims:
                    findings.append(_finding(
                        "units_coordinates", "error", path, None,
                        f"table {table_name!r} in {path!r} gives column "
                        f"{column!r} in {table_unit!r} but the ledger "
                        f"records it in {ledger_unit!r} (different "
                        "dimensions)",
                    ))
                elif table_unit != ledger_unit:
                    findings.append(_finding(
                        "units_coordinates", "warning", path, None,
                        f"table {table_name!r} in {path!r} gives column "
                        f"{column!r} in {table_unit!r} but the ledger "
                        f"records it in {ledger_unit!r}; values must be "
                        "in the stated unit",
                    ))


def _check_standards_tables(ledger, plan, findings):
    """Standard / table errors (table 14, class 4)."""
    covered = set()
    for index, row in enumerate(ledger.get("register") or []):
        location = f"register[{index}]"
        if not isinstance(row, dict):
            findings.append(_finding(
                "standards_tables", "error", location, None,
                "register row is not an object",
            ))
            continue
        for field in ("document", "clause"):
            if not row.get(field):
                findings.append(_finding(
                    "standards_tables", "error", location, None,
                    f"register row is missing {field}",
                ))
        covered.update(row.get("items") or [])
    for calc in ledger.get("calculations") or []:
        if not isinstance(calc, dict):
            continue
        if not calc.get("equations_or_reference"):
            findings.append(_finding(
                "standards_tables", "error",
                f"calculations.{calc.get('calc_id', '?')}", None,
                f"calculation {calc.get('calc_id', '?')!r} cites no "
                "equations or reference",
            ))
    for family in _verification_families(plan):
        key = _family_key(family)
        if key and key not in covered:
            findings.append(_finding(
                "standards_tables", "error", "register", None,
                f"verification family {key!r} has no register row",
            ))


def _check_format(deliverables, plan, findings):
    """Deliverable format errors (table 14, class 5)."""
    for item in _plan_deliverables(plan):
        path = _deliverable_field(item, "path")
        if not path or path not in (deliverables or {}):
            continue
        meta = deliverables[path]
        if not isinstance(meta, dict):
            continue
        planned_format = (_deliverable_field(item, "format") or "")
        planned_format = str(planned_format).strip().lower().lstrip(".")
        delivered_format = str(meta.get("format") or "").strip().lower() \
            .lstrip(".")
        if delivered_format and delivered_format != planned_format:
            findings.append(_finding(
                "format", "error", path, None,
                f"deliverable {path!r} is format "
                f"{delivered_format!r}, plan requires "
                f"{planned_format!r}",
            ))
        delivered_sections = meta.get("sections") or []
        for section in _deliverable_field(item, "required_sections") or []:
            if section not in delivered_sections:
                findings.append(_finding(
                    "format", "error", path, None,
                    f"deliverable {path!r} is missing required section "
                    f"{section!r}",
                ))


def run_critic(ledger, deliverables, plan):
    """Runs the five Critic check classes over a ledger and deliverables.

    Args:
        ledger: Ledger dict (see ``ple.engineering.ledger``).
        deliverables: ``{path: {"format": str, "sections": [str],
            "tables": {name: {"columns": [...], "units": [...]}}}}``
            -- already-parsed metadata supplied by the caller.
        plan: TaskPlan-like dict with ``deliverables`` (``[{path,
            format, required_sections}]``) and ``verification_plan``
            (``[{key, scope}]``).

    Returns:
        A list of findings, each ``{"check_class", "severity":
        "error"|"warning", "location", "evidence_id", "message"}``.
        Empty means nothing was flagged -- not that every item was
        verified.
    """
    from ..engineering.ledger import normalize_ledger_sections
    normalize_ledger_sections(ledger)
    ledger = ledger or {}
    deliverables = deliverables or {}
    plan = plan or {}
    findings = []
    _check_boundary(ledger, deliverables, plan, findings)
    _check_visual_symbol(ledger, findings)
    _check_units_coordinates(ledger, deliverables, findings)
    _check_standards_tables(ledger, plan, findings)
    _check_format(deliverables, plan, findings)
    return findings
