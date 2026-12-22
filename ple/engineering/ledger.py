"""Engineering ledger (Rev 3.0 section 6.3, section 15.4 Phase 3).

The ledger is the single structured state file for one task session
(``engineering_ledger.json`` in the task workspace). It replaces the
model's free-text memory between stages: every parameter carries its
value, unit, provenance and evidence; every calculation records its
inputs, code, output and independent check; every scenario carries its
own values; every check family the plan enumerates has register rows.

Provenance rule (section 6.3, updated in P3-D1): a parameter uses one of
five canonical provenance classes — ``document`` (read from an
authoritative task document, drawing, or standard), ``measured``
(empirical, test, or field measurement), ``derived`` (produced by a
recorded calculation and backed by ``calc_id``), ``assumption``
(explicitly flagged, with an uncertainty or sensitivity note), or
``model_candidate`` (model-proposed value that must never enter a formal
calculation unless backed by a valid ``confirmed_by`` record). These five
classes are the canonical standard for new code; legacy provenance values
(such as ``drawing``, ``standard``, ``solver``, ``model``, ``mcp``,
``sourced``, ``guess``, and ``constant``) are retained verbatim in
``ACCEPTED_PROVENANCE`` for backwards compatibility, while legacy aliases
``source`` and ``computed`` are normalized via :func:`normalize_provenance`
to ``document`` and ``derived`` respectively. A parameter with no source
goes to ``unresolved_questions`` or the risk register, never disguised
as a document reading.

P2-D4 additions (kept additive over the canonical schema above):
- Evidence grade field (``E1``-``E4`` / ``EX``) on every evidence
  record; ``validate_ledger`` flags an invalid grade with
  ``E_INVALID_EVIDENCE_GRADE`` but tolerates a missing grade (old
  records predate grading).
- ``record_backup_evidence`` records a pre-modification workspace
  backup as E2 evidence; ``record_parameter_guarded`` /
  ``record_solver_or_model_output`` admit solver/model outputs only
  when backed by known evidence ids, otherwise routing them to
  ``unresolved_questions`` with ``E_SOURCE_NO_EVIDENCE``.
- ``new_register_row`` additionally accepts the D4 keyword style
  (``status`` / ``evidence_ids`` / ``calc_ids``) while keeping the
  canonical positional style; the returned row carries both key sets
  so old validation still sees document/clause/requirement/value/units.
- ``register_coverage(ledger)`` with no families returns D4-style
  row statistics; with families it keeps the canonical family
  coverage dict. ``ledger_summary`` still returns the canonical
  string brief; ``ledger_summary_dict`` is the new dict form.
- ``parameters`` stays a JSON object keyed by name (canonical), but
  is a :class:`ParameterMap` (a dict subclass with ``append``) so the
  D4 list-style ``parameters.append(param)`` call also works.
- P2-D5 (D4 gap G-3): removed the duplicate ``register_rows`` alias
  from ``empty_ledger`` so serialized JSON carries ``register`` only
  once; ``_register_rows_union`` remains as a read-compatibility helper
  for legacy dicts.

Standard library only. No imports from the ``ple`` package, so this
module can also run standalone inside a task container. All values
are plain JSON types; the ledger itself is one JSON object.
"""

import json
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

LEDGER_VERSION = 1
LEDGER_FILENAME = "engineering_ledger.json"

PROVENANCE = ("document", "measured", "derived", "assumption", "model_candidate")
PROVENANCE_ALIASES: dict[str, str] = {
    "source": "document",
    "computed": "derived",
}
UNIT_SYSTEMS = ("us", "si")
CALC_STATUS = ("draft", "verified", "failed", "high_risk")
UNIT_CHECK = ("pass", "fail", "not_run")
RISK_LEVELS = ("low", "medium", "high")

# Evidence grades defined by PLE Master Plan Rev1.0 (M4 Evidence Engine).
VALID_EVIDENCE_GRADES: tuple[str, ...] = ("E1", "E2", "E3", "E4", "EX")

EVIDENCE_GRADE_DESCRIPTIONS: dict[str, str] = {
    "E1": "Primary authoritative source (governing standard, drawing, spec, original workspace file, measured data)",
    "E2": "Deterministic programmatic output (verified solver result, hash-verified backup or read-back)",
    "E3": "Secondary engineering reference (handbook, cross-referenced table, derived catalog)",
    "E4": "Model-inferred or preliminary estimate (requires verification before authoritative use)",
    "EX": "External tool / MCP / runtime observation record",
}

# Provenance values that represent sourced parameters requiring evidence backing.
# Note: "derived" (like legacy "computed") is backed by calc_id, not evidence_ids.
SOURCED_PROVENANCES: frozenset[str] = frozenset(
    {
        "source",
        "sourced",
        "document",
        "drawing",
        "standard",
        "solver",
        "model",
        "mcp",
        "measured",
        "model_candidate",
    }
)

# Provenance values validate_ledger accepts (canonical five plus legacy
# aliases/guess, extended sourced kinds, and "constant").
ACCEPTED_PROVENANCE: tuple[str, ...] = PROVENANCE + (
    "source",
    "computed",
    "guess",
    "sourced",
    "drawing",
    "standard",
    "solver",
    "model",
    "mcp",
    "constant",
)


def normalize_provenance(value: str) -> str:
    """Normalize a parameter provenance string.

    Strips surrounding whitespace and lowercases ``value``. Maps legacy
    aliases in ``PROVENANCE_ALIASES`` (``source`` -> ``document``,
    ``computed`` -> ``derived``); returns any value present in
    ``ACCEPTED_PROVENANCE`` (the five canonical classes plus legacy
    values retained for backwards compatibility) unchanged; raises
    ``ValueError`` for any other value.
    """
    if not isinstance(value, str):
        raise ValueError(
            f"Invalid provenance {value!r}; expected one of {ACCEPTED_PROVENANCE}"
        )
    cleaned = value.strip().lower()
    if cleaned in PROVENANCE_ALIASES:
        return PROVENANCE_ALIASES[cleaned]
    if cleaned in ACCEPTED_PROVENANCE:
        return cleaned
    raise ValueError(
        f"Invalid provenance {value!r}; expected one of {ACCEPTED_PROVENANCE}"
    )


class ParameterMap(dict):
    """A parameter dict keyed by name, with an ``append`` convenience.

    The canonical ledger schema stores ``parameters`` as a JSON object
    (``{name: ParameterRecord}``). D4 code appends parameter records
    list-style; :meth:`append` files a record under its ``name`` key so
    both call styles land in the same canonical mapping.
    """

    def append(self, param: Mapping[str, Any]) -> None:
        name = param.get("name")
        if not name or not str(name).strip():
            raise ValueError("appended parameter record must carry a non-empty 'name'")
        self[str(name)] = dict(param)


def _as_list(value: Any) -> list[Any]:
    """Coerce a scalar / mapping / sequence into a list of names or clauses.

    Canonical callers pass lists; D4 callers pass a dict of inputs
    (keys are the parameter names) or a scalar equation result.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set, dict)):
        return list(value)
    return [value]


def _scalar_id(value):
    """Hashable scalar id or None.

    Model-written ledgers sometimes put a dict/list where an id string
    belongs; hashing it crashed validate/merge paths (T14 2026-12-16,
    T28 2026-12-17: TypeError unhashable type 'dict'). Only scalar ids
    may enter sets / dict lookups / frozenset membership tests.
    """
    return value if isinstance(value, (str, int, float)) and value != "" else None


def _id_list(value):
    """List of scalar ids from a model-written ref field (else [])."""
    if not isinstance(value, (list, tuple)):
        return []
    return [v for v in value if _scalar_id(v) is not None]


def empty_ledger(task_id=None, unit_system=None, governing_standard=None):
    """Returns a fresh ledger skeleton for one task session.

    Args:
        task_id: Task identifier string (or ``None`` when unknown).
        unit_system: ``"us"`` (US customary) or ``"si"``; ``None`` when
            the planner has not declared the governing code's native
            system yet.
        governing_standard: Governing code or standard name, if known.

    Returns:
        A ledger dict ready to be written as JSON.
    """
    register: list[dict[str, Any]] = []
    return {
        "version": LEDGER_VERSION,
        "task_id": task_id,
        "unit_system": unit_system,
        "governing_standard": governing_standard,
        "evidence": [],
        "parameters": ParameterMap(),
        "calculations": [],
        "scenarios": [],
        "register": register,
        "deliverables": {},
        "unresolved_questions": [],
        "risks": [],
    }


def _validate_grade(grade: str) -> str:
    normalized = str(grade).strip().upper()
    if normalized not in VALID_EVIDENCE_GRADES:
        raise ValueError(
            f"Invalid evidence grade {grade!r}; expected one of {VALID_EVIDENCE_GRADES}"
        )
    return normalized


def new_evidence(evidence_id, source_path, page_or_sheet=None,
                 locator=None, excerpt_hash=None, retrieved_by="model",
                 confidence=None, grade="E1", quote="", sha256=None,
                 note="", **extra):
    """Builds an ``EvidenceRef`` dict (Rev 3.0 section 6.3).

    P2-D4: every record carries a ``grade`` (E1-E4/EX, default E1);
    ``quote`` / ``note`` / ``recorded_at`` are recorded when given and
    any further keyword fields (for example ``backup_path`` /
    ``size_bytes`` from :func:`record_backup_evidence`) are merged in.
    """
    return {
        "evidence_id": evidence_id,
        "source_path": source_path,
        "page_or_sheet": page_or_sheet,
        "locator": locator,
        "excerpt_hash": excerpt_hash,
        "retrieved_by": retrieved_by,
        "confidence": confidence,
        "grade": _validate_grade(grade),
        "quote": quote,
        "note": note,
        "recorded_at": datetime.now(UTC).isoformat(),
        **({"sha256": sha256} if sha256 is not None else {}),
        **extra,
    }


def new_parameter(name, value, unit, provenance, evidence_ids=None,
                  calc_id=None, assumption=False, uncertainty=None,
                  validation_status="unvalidated", notes=None,
                  per_scenario=None, confirmed_by=None):
    """Builds a ``ParameterRecord`` dict (Rev 3.0 section 6.3).

    Args:
        name: Parameter name (unique within the ledger).
        value: Numeric value, or a string for non-numeric parameters.
        unit: Unit string (``""`` for dimensionless). Must be parseable
            by :mod:`ple.engineering.units` when validated with a
            registry.
        provenance: One of ``PROVENANCE`` (or a legacy alias/value in
            ``PROVENANCE_ALIASES`` / ``ACCEPTED_PROVENANCE``); normalized
            before storage.
        evidence_ids: Evidence ids supporting a sourced parameter.
        calc_id: Calculation id producing a ``derived`` parameter.
        assumption: ``True`` when the value is an engineering
            assumption rather than a reading or a result.
        uncertainty: Uncertainty or sensitivity note for assumptions.
        validation_status: ``unvalidated`` / ``validated`` / ``disputed``.
        notes: Free-text note (for example why a per-scenario value is
            the same in every scenario).
        per_scenario: ``{scenario_id: value}`` when the parameter
            varies by scenario; the base ``value`` is then the
            reference or governing value.
        confirmed_by: Optional confirmation dict
            ``{"provenance": "document"|"measured"|"derived",
            "evidence_ids": [...]}`` required when a ``model_candidate``
            parameter enters a formal calculation.

    Returns:
        A parameter dict.
    """
    return {
        "name": name,
        "value": value,
        "unit": unit,
        "provenance": normalize_provenance(provenance),
        "evidence_ids": list(evidence_ids or []),
        "calc_id": calc_id,
        "assumption": bool(assumption),
        "uncertainty": uncertainty,
        "validation_status": validation_status,
        "notes": notes,
        "per_scenario": dict(per_scenario or {}),
        "confirmed_by": (
            dict(confirmed_by) if isinstance(confirmed_by, Mapping) else confirmed_by
        ),
    }


def new_calculation(calc_id, method, inputs, equations_or_reference,
                    code_path=None, runtime=None, output=None,
                    unit_check="not_run", independent_check=None,
                    tolerances=None, status="draft"):
    """Builds a ``CalculationRecord`` dict (Rev 3.0 section 6.3).

    Args:
        calc_id: Calculation identifier, unique in the ledger.
        method: Method name (for example ``"analytic-beam"``).
        inputs: Parameter names consumed (must exist in the ledger).
        equations_or_reference: Governing equations or standard
            clauses applied.
        code_path: Workspace path of the executable calculation code
            (replayable by the calc runner).
        runtime: Runtime / interpreter the code ran under.
        output: ``{name: {"value": ..., "unit": ...}}`` results.
        unit_check: ``pass`` / ``fail`` / ``not_run``.
        independent_check: ``{"method": ..., "status": ...}`` describing
            the materially different second path (Rev 3.0 section 12.1).
        tolerances: ``{"abs_tol": ..., "rel_tol": ...}`` used when the
            output is compared (Rev 3.0 section 11.5).
        status: One of ``CALC_STATUS``.

    Returns:
        A calculation dict.
    """
    return {
        "calc_id": calc_id,
        "method": method,
        "inputs": _as_list(inputs),
        "equations_or_reference": _as_list(equations_or_reference),
        "code_path": code_path,
        "runtime": runtime,
        "output": dict(output or {}),
        "unit_check": unit_check,
        "independent_check": independent_check,
        "tolerances": dict(tolerances or {}),
        "status": status,
    }


def new_register_row(document, clause=None, requirement=None, value=None,
                     units=None, items=None, **kw):
    """Builds one constraint-register row.

    Canonical style (positional): ``(document, clause, requirement,
    value, units, items)`` — a row cites the governing document and
    clause, states the requirement, and gives the value with units.
    ``items`` lists the check-family keys (from the plan's verification
    plan) this row supports; a family with no row is unscored, which is
    what left 15-18 of the wind trial's 36 families unregistered.

    D4 keyword style: ``(row_id, item, status=..., evidence_ids=...,
    calc_ids=..., deliverable=..., notes=...)``. The returned row
    carries both key sets so canonical validation still sees
    document/clause/requirement/value/units.
    """
    if any(k in kw for k in ("status", "evidence_ids", "calc_ids", "deliverable", "notes")):
        row_id = document
        item = clause
        status = kw.get("status", "pending")
        evidence_ids = [str(e).strip() for e in (kw.get("evidence_ids") or []) if str(e).strip()]
        calc_ids = [str(c).strip() for c in (kw.get("calc_ids") or []) if str(c).strip()]
        deliverable = kw.get("deliverable", "")
        notes = kw.get("notes", "")
        if not row_id or not str(row_id).strip():
            raise ValueError("row_id must be a non-empty string")
        return {
            "row_id": str(row_id).strip(),
            "item": item,
            "status": status,
            "evidence_ids": evidence_ids,
            "calc_ids": calc_ids,
            "deliverable": deliverable,
            "notes": notes,
            "document": str(row_id).strip(),
            "clause": item,
            "requirement": item,
            "value": status,
            "units": "",
            "items": [],
        }
    return {
        "document": document,
        "clause": clause,
        "requirement": requirement,
        "value": value,
        "units": units,
        "items": list(items or []),
    }


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite(value):
    return _is_number(value) and math.isfinite(value)


def _known_evidence_ids(ledger: Mapping[str, Any]) -> set[str]:
    return {
        str(ev.get("evidence_id", "")).strip()
        for ev in ledger.get("evidence", [])
        if isinstance(ev, Mapping) and str(ev.get("evidence_id", "")).strip()
    }


def _register_rows_union(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    """All register rows, reading both ``register`` and ``register_rows``.

    The two names point at the same list before serialisation; after a
    JSON round-trip they hold the same content in two lists. Dedupe by
    equality so a row is never counted twice.
    """
    rows: list[dict[str, Any]] = []
    for key in ("register", "register_rows"):
        for row in ledger.get(key) or []:
            if isinstance(row, dict) and row not in rows:
                rows.append(row)
    return rows


_LIST_SECTIONS = {"evidence": "evidence_id", "calculations": "calc_id",
                  "register": "id", "scenarios": "scenario_id"}

def normalize_ledger_sections(ledger):
    """Coerce model-written ledger sections to canonical types in place.

    Models drift: list sections arrive as dicts keyed by id (T05
    2026-12-17: calculations dict -> calcs[0] KeyError, whole task
    FAILED) and dict sections as lists. Dict -> values list (key
    injected as id when missing); list entries kept as-is; anything
    else -> empty. parameters/deliverables: list of dicts -> dict
    keyed by name/path. Idempotent; returns the ledger."""
    if not isinstance(ledger, dict):
        return ledger
    for section, id_key in _LIST_SECTIONS.items():
        value = ledger.get(section)
        if isinstance(value, dict):
            entries = []
            for key, entry in value.items():
                if isinstance(entry, dict):
                    entry = dict(entry)
                    entry.setdefault(id_key, key)
                    entries.append(entry)
            ledger[section] = entries
        elif isinstance(value, list):
            pass
        elif value is not None:
            ledger[section] = []
    for section, key_field in (("parameters", "name"),
                               ("deliverables", "path")):
        value = ledger.get(section)
        if isinstance(value, list):
            ledger[section] = {
                entry[key_field]: entry for entry in value
                if isinstance(entry, dict)
                and _scalar_id(entry.get(key_field)) is not None}
        elif value is not None and not isinstance(value, dict):
            ledger[section] = {}
    return ledger


def validate_ledger(ledger, units=None):
    """Validates a ledger dict and returns a list of issues.

    Args:
        ledger: Ledger dict (as loaded from JSON).
        units: Optional unit registry exposing ``parse_unit(unit)``
            (see :mod:`ple.engineering.units`); when given, unit
            strings are checked for parseability.

    Returns:
        A list of ``{"severity": "error"|"warning", "code": ...,
        "message": ..., "location": ...}`` dicts. Empty means valid.

    P2-D4 / P3-D1 additions: an evidence entry carrying a grade outside
    E1-E4/EX gets ``E_INVALID_EVIDENCE_GRADE`` (a missing grade is
    tolerated — pre-grading records have none); a sourced parameter
    without evidence gets ``E_SOURCE_NO_EVIDENCE``; a calculation
    consuming a sourced parameter (in ``SOURCED_PROVENANCES``) without
    valid evidence gets ``E_CALC_UNSUPPORTED_PARAM`` (except a
    ``model_candidate`` carrying a valid ``confirmed_by`` record); a
    calculation consuming a ``model_candidate`` parameter without a
    valid ``confirmed_by`` record gets ``E_MODEL_CANDIDATE_IN_CALC``; a
    register row carrying ``evidence_ids`` or ``calc_ids`` that are
    absent from the ledger gets ``E_EVIDENCE_REF_MISSING`` or
    ``E_CALC_MISSING`` respectively.
    """
    normalize_ledger_sections(ledger)
    issues = []

    def add(severity, code, message, location=""):
        issues.append({
            "severity": severity,
            "code": code,
            "message": message,
            "location": location,
        })

    def _norm_prov(value):
        if not isinstance(value, str):
            return value
        cleaned = value.strip().lower()
        return PROVENANCE_ALIASES.get(cleaned, cleaned)

    if not isinstance(ledger, dict):
        return [{
            "severity": "error", "code": "E_SCHEMA",
            "message": "ledger must be a JSON object", "location": "",
        }]
    for key in ("version", "evidence", "parameters", "calculations",
                "scenarios", "register"):
        if key not in ledger:
            add("error", "E_SCHEMA", f"ledger is missing {key!r}", key)
    if issues:
        return issues
    if ledger.get("unit_system") is not None and ledger["unit_system"]             not in UNIT_SYSTEMS:
        add("error", "E_SCHEMA",
            "unit_system must be 'us' or 'si' or null", "unit_system")

    params = ledger["parameters"]
    if not isinstance(params, dict):
        add("error", "E_SCHEMA", "parameters must be an object",
            "parameters")
        params = {}
    evidence_ids = set()
    evidence = ledger["evidence"]
    if isinstance(evidence, list):
        for idx, entry in enumerate(evidence):
            if isinstance(entry, dict) and entry.get("evidence_id"):
                _eid = _scalar_id(entry["evidence_id"])
                if _eid is None:
                    add("error", "E_SCHEMA",
                        "evidence_id must be a string id", f"evidence[{idx}]")
                else:
                    evidence_ids.add(_eid)
            if isinstance(entry, dict):
                grade = entry.get("grade")
                if grade is not None and str(grade).strip().upper() \
                        not in VALID_EVIDENCE_GRADES:
                    add("error", "E_INVALID_EVIDENCE_GRADE",
                        f"evidence grade {grade!r} is not one of "
                        f"{VALID_EVIDENCE_GRADES}",
                        f"evidence[{idx}]")

    def _valid_confirmation(confirmed_by):
        if not isinstance(confirmed_by, dict):
            return False
        if confirmed_by.get("provenance") not in ("document", "measured", "derived"):
            return False
        cb_eids = confirmed_by.get("evidence_ids")
        if not isinstance(cb_eids, (list, tuple)) or not cb_eids:
            return False
        return all(isinstance(eid, str) and eid in evidence_ids for eid in cb_eids)

    calc_ids = set()
    calcs = ledger["calculations"]
    if isinstance(calcs, list):
        for calc in calcs:
            if isinstance(calc, dict) and calc.get("calc_id"):
                _cid = _scalar_id(calc["calc_id"])
                if _cid is not None:
                    calc_ids.add(_cid)

    scenario_ids = []
    scenarios = ledger["scenarios"]
    if isinstance(scenarios, list):
        for entry in scenarios:
            if isinstance(entry, dict) and entry.get("scenario_id"):
                _sid = _scalar_id(entry["scenario_id"])
                if _sid is not None:
                    scenario_ids.append(_sid)

    for name, param in params.items():
        where = f"parameters.{name}"
        if not isinstance(param, dict):
            add("error", "E_SCHEMA", "parameter must be an object", where)
            continue
        provenance = param.get("provenance")
        if provenance not in ACCEPTED_PROVENANCE:
            add("error", "E_SCHEMA",
                f"provenance must be one of {ACCEPTED_PROVENANCE}", where)
            continue
        if _is_number(param.get("value")) and not _finite(param["value"]):
            add("error", "E_NAN", "value is not finite", where)
        if units is not None and isinstance(param.get("unit"), str):
            try:
                units.parse_unit(param["unit"])
            except ValueError as exc:
                add("error", "E_UNIT_UNKNOWN",
                    f"unit {param['unit']!r} is not known: {exc}", where)
        if _scalar_id(provenance) is not None and provenance in SOURCED_PROVENANCES and not param.get("evidence_ids"):
            add("error", "E_SOURCE_NO_EVIDENCE",
                "a source parameter needs at least one evidence id", where)
        for eid in (param.get("evidence_ids") if isinstance(param.get("evidence_ids"), (list, tuple)) else []):
            if _scalar_id(eid) is None or eid not in evidence_ids:
                add("error", "E_EVIDENCE_MISSING",
                    f"evidence {eid!r} is not in the ledger evidence list",
                    where)
        if provenance in ("computed", "derived") and not param.get("calc_id"):
            add("error", "E_COMPUTED_NO_CALC",
                "a computed parameter needs the calc_id that produced it",
                where)
        if provenance in ("computed", "derived") and param.get("calc_id") \
                and (_scalar_id(param["calc_id"]) is None
                     or param["calc_id"] not in calc_ids):
            add("error", "E_CALC_MISSING",
                f"calc {param['calc_id']!r} is not in the ledger", where)
        if provenance == "assumption" and not param.get("uncertainty")                 and not param.get("notes"):
            add("warning", "W_ASSUMPTION_NO_NOTE",
                "an assumption needs an uncertainty or sensitivity note",
                where)
        per_scenario = param.get("per_scenario") or {}
        if per_scenario:
            if not isinstance(per_scenario, dict):
                add("error", "E_SCHEMA",
                    "per_scenario must be an object", where)
            else:
                for sid in scenario_ids:
                    if sid not in per_scenario:
                        add("error", "E_SCENARIO_MISSING",
                            f"no value for scenario {sid}", where)
                for sid, value in per_scenario.items():
                    if _is_number(value) and not _finite(value):
                        add("error", "E_NAN",
                            f"scenario value for {sid} is not finite", where)
                numbers = [v for v in per_scenario.values()
                           if _is_number(v)]
                if len(numbers) > 1 and len(set(numbers)) == 1                         and not param.get("notes"):
                    add("warning", "W_SCENARIO_CONSTANT",
                        "the same value in every scenario needs a "
                        "justification note (one constant pasted across "
                        "scenarios is how the wind trial lost its "
                        "scenario families)",
                        where)

    for calc in calcs if isinstance(calcs, list) else []:
        if not isinstance(calc, dict):
            continue
        where = f"calculations.{calc.get('calc_id', '?')}"
        if calc.get("status") not in CALC_STATUS:
            add("error", "E_SCHEMA",
                f"status must be one of {CALC_STATUS}", where)
        for name in (calc.get("inputs") if isinstance(calc.get("inputs"), (list, tuple)) else []):
            if _scalar_id(name) is None or name not in params:
                add("error", "E_INPUT_MISSING",
                    f"input parameter {name!r} is not in the ledger", where)
                continue
            param = params[name]
            if not isinstance(param, dict):
                continue
            param_prov = param.get("provenance")
            norm_prov = _norm_prov(param_prov)
            if param_prov == "guess":
                add("error", "E_GUESS_IN_CALC",
                    f"a guessed parameter {name!r} must never enter a "
                    "formal calculation",
                    where)
                continue
            is_model_candidate = norm_prov == "model_candidate"
            has_valid_confirmation = (
                is_model_candidate
                and _valid_confirmation(param.get("confirmed_by"))
            )
            if is_model_candidate and not has_valid_confirmation:
                add("error", "E_MODEL_CANDIDATE_IN_CALC",
                    f"model_candidate parameter {name!r} must not enter a "
                    "formal calculation without a valid confirmed_by record",
                    where)
            if (
                ((_scalar_id(param_prov) is not None and param_prov in SOURCED_PROVENANCES) or (_scalar_id(norm_prov) is not None and norm_prov in SOURCED_PROVENANCES))
                and not has_valid_confirmation
                and (
                    not param.get("evidence_ids")
                    or any(_scalar_id(eid) is None or eid not in evidence_ids
                           for eid in (param.get("evidence_ids") if isinstance(param.get("evidence_ids"), (list, tuple)) else []))
                )
            ):
                add("error", "E_CALC_UNSUPPORTED_PARAM",
                    f"calculation uses {param_prov} "
                    f"parameter {name!r} without valid evidence backing",
                    where)
        tolerances = calc.get("tolerances") if isinstance(calc.get("tolerances"), dict) else {}
        if tolerances.get("abs_tol") is None                 and tolerances.get("rel_tol") is None:
            add("warning", "W_CALC_NO_TOLERANCE",
                "a calculation needs declared abs_tol / rel_tol "
                "(Rev 3.0 section 11.5)",
                where)
        if calc.get("unit_check") not in UNIT_CHECK:
            add("error", "E_SCHEMA",
                f"unit_check must be one of {UNIT_CHECK}", where)
        elif calc.get("unit_check") == "fail":
            add("error", "E_CALC_UNIT_FAIL",
                "the dimensional check failed for this calculation", where)
        for out_name, out in (calc.get("output") if isinstance(calc.get("output"), dict) else {}).items():
            if isinstance(out, dict) and _is_number(out.get("value"))                     and not _finite(out["value"]):
                add("error", "E_NAN",
                    f"output {out_name!r} is not finite", where)
            if units is not None and isinstance(out, dict) \
                    and isinstance(out.get("unit"), str):
                try:
                    units.parse_unit(out["unit"])
                except ValueError as exc:
                    add("error", "E_UNIT_UNKNOWN",
                        f"output {out_name!r} unit {out['unit']!r} is "
                        f"not known: {exc}", where)

    register = ledger["register"]
    if isinstance(register, list):
        for index, row in enumerate(register):
            where = f"register[{index}]"
            if not isinstance(row, dict):
                add("error", "E_SCHEMA", "register row must be an object",
                    where)
                continue
            for field in ("document", "clause", "requirement", "value"):
                if row.get(field) in (None, ""):
                    add("error", "E_REGISTER_INCOMPLETE",
                        f"register row is missing {field}", where)
            # "units" may be "" for a dimensionless value, but must be
            # present as a field.
            if "units" not in row or row.get("units") is None:
                add("error", "E_REGISTER_INCOMPLETE",
                    "register row is missing units", where)
            elif units is not None and isinstance(row.get("units"), str) \
                    and row["units"].strip():
                try:
                    units.parse_unit(row["units"])
                except ValueError as exc:
                    add("error", "E_UNIT_UNKNOWN",
                        f"register units {row['units']!r} is not known: "
                        f"{exc}", where)
            if isinstance(row.get("evidence_ids"), (list, tuple)):
                for eid in row["evidence_ids"]:
                    if _scalar_id(eid) is None or eid not in evidence_ids:
                        add("error", "E_EVIDENCE_REF_MISSING",
                            f"register row references unknown evidence {eid!r}",
                            where)
            if isinstance(row.get("calc_ids"), (list, tuple)):
                for cid in row["calc_ids"]:
                    if _scalar_id(cid) is None or cid not in calc_ids:
                        add("error", "E_CALC_MISSING",
                            f"register row references unknown calc {cid!r}",
                            where)

    deliverables = ledger.get("deliverables") or {}
    if isinstance(deliverables, dict):
        for path, names in deliverables.items():
            for name in (names if isinstance(names, (list, tuple)) else []):
                param = params.get(name) if _scalar_id(name) is not None else None
                if param is None:
                    add("error", "E_INPUT_MISSING",
                        f"deliverable {path} traces to unknown parameter "
                        f"{name!r}",
                        f"deliverables.{path}")
                elif param.get("provenance") == "guess":
                    add("error", "E_GUESS_IN_DELIVERABLE",
                        f"deliverable {path} must not use guessed "
                        f"parameter {name!r}",
                        f"deliverables.{path}")
    return issues


def register_coverage(ledger, families=None):
    """Computes register coverage.

    With ``families`` (canonical): coverage against enumerated check
    families — ``{"total": n, "covered": m, "missing": [keys],
    "coverage": m / n}``. A family with no register row is unscored
    however correct its values are.

    Without ``families`` (P2-D4): row statistics over the register —
    ``{"total_rows": n, "backed_rows": m, "passed_rows": k,
    "evidence_coverage": m / n, "pass_rate": k / n}``.
    """
    if families is None:
        rows = _register_rows_union(ledger)
        total = len(rows)
        backed = sum(
            1 for row in rows if row.get("evidence_ids")
        )
        passed = sum(
            1 for row in rows
            if str(row.get("status", "")).lower() in {"pass", "passed", "verified", "done"}
        )
        return {
            "total_rows": total,
            "backed_rows": backed,
            "passed_rows": passed,
            "evidence_coverage": (backed / total) if total else 1.0,
            "pass_rate": (passed / total) if total else 1.0,
        }
    keys = [f["key"] for f in families if isinstance(f, dict)
            and _scalar_id(f.get("key")) is not None]
    covered_rows = set()
    register = ledger.get("register") or []
    if isinstance(register, list):
        for row in register:
            if isinstance(row, dict):
                covered_rows.update(_id_list(row.get("items")))
    missing = [key for key in keys if key not in covered_rows]
    total = len(keys)
    covered = total - len(missing)
    return {
        "total": total,
        "covered": covered,
        "missing": missing,
        "coverage": (covered / total) if total else 1.0,
    }


def ledger_summary(ledger, max_chars=4000):
    """Renders a compact ledger brief for the next stage's prompt.

    The full ledger is never pasted into model context; stages read
    the file. The brief carries counts, the unit system, open risks,
    and the validation verdict so the next stage knows what to fix.
    """
    normalize_ledger_sections(ledger)
    if not isinstance(ledger, dict):
        return "(no ledger)"
    params = ledger.get("parameters") or {}
    calcs = ledger.get("calculations") or []
    scenarios = ledger.get("scenarios") or []
    register = ledger.get("register") or []
    issues = validate_ledger(ledger)
    errors = [i for i in issues if i["severity"] == "error"]
    warnings = [i for i in issues if i["severity"] == "warning"]
    lines = [
        "## Engineering ledger",
        f"- task: {ledger.get('task_id')}",
        f"- unit system: {ledger.get('unit_system') or 'not declared'}"
        f" (governing standard:"
        f" {ledger.get('governing_standard') or 'not declared'})",
        f"- parameters: {len(params)}, calculations: {len(calcs)}, "
        f"scenarios: {len(scenarios)}, register rows: {len(register)}",
        f"- validation: {len(errors)} errors, {len(warnings)} warnings",
    ]
    for issue in errors[:10]:
        lines.append(f"  - ERROR {issue['code']}: {issue['message']}"
                     f" ({issue['location']})")
    for issue in warnings[:10]:
        lines.append(f"  - WARN {issue['code']}: {issue['message']}"
                     f" ({issue['location']})")
    risks = ledger.get("risks") or []
    if risks:
        lines.append(f"- open risks: {len(risks)}")
        for risk in risks[:5]:
            if isinstance(risk, dict):
                lines.append(
                    f"  - {risk.get('level', '?')}: "
                    f"{risk.get('description', '')[:160]}")
    unresolved = ledger.get("unresolved_questions") or []
    if unresolved:
        lines.append(f"- unresolved questions: {len(unresolved)}")
        for question in unresolved[:5]:
            lines.append(f"  - {str(question)[:160]}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[... ledger brief cut]"
    return text


def ledger_summary_dict(ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Return a concise dict summary of ledger counts, grades, and validity.

    P2-D4 dict form of :func:`ledger_summary` (which keeps returning
    the canonical string brief). ``valid`` is True only when
    :func:`validate_ledger` finds no issues.
    """
    grade_counts: dict[str, int] = {g: 0 for g in VALID_EVIDENCE_GRADES}
    for ev in ledger.get("evidence", []):
        if isinstance(ev, Mapping):
            g = str(ev.get("grade", "")).strip().upper()
            if g in grade_counts:
                grade_counts[g] += 1

    params = ledger.get("parameters", {})
    param_count = len(params) if isinstance(params, (dict, list)) else 0
    issues = validate_ledger(ledger)
    return {
        "evidence_count": len(ledger.get("evidence", [])),
        "evidence_by_grade": grade_counts,
        "parameter_count": param_count,
        "calculation_count": len(ledger.get("calculations", [])),
        "register_row_count": len(_register_rows_union(ledger)),
        "unresolved_question_count": len(ledger.get("unresolved_questions", [])),
        "validation_issue_count": len(issues),
        "valid": len(issues) == 0,
    }


def record_backup_evidence(
    ledger: dict[str, Any],
    *,
    source_path: str,
    backup_path: str,
    sha256: str,
    size_bytes: int,
    evidence_id: str | None = None,
) -> dict[str, Any]:
    """Record a pre-modification workspace backup as an E2 ledger evidence item."""
    ev_list = ledger.setdefault("evidence", [])
    eid = evidence_id or f"EV-BACKUP-{len(ev_list) + 1:03d}"
    ev: dict[str, Any] = new_evidence(
        eid,
        source_path,
        page_or_sheet="backup",
        quote=f"backup_path={backup_path}; size_bytes={size_bytes}",
        grade="E2",
        sha256=sha256,
        note="Pre-modification backup of planned-edit workspace original",
        backup_path=backup_path,
        size_bytes=size_bytes,
    )
    ev_list.append(ev)
    return ev


def record_parameter_guarded(
    ledger: dict[str, Any],
    *,
    name: str,
    value: Any,
    unit: str,
    provenance: str,
    evidence_ids: Sequence[str] | None = None,
    notes: str = "",
) -> tuple[bool, dict[str, Any]]:
    """Admit a parameter into the ledger only if backed by valid evidence.

    Parameters without ``evidence_ids`` (or referencing unknown evidence IDs)
    are NOT admitted into ``ledger["parameters"]`` for calculation; instead they
    are logged into ``ledger["unresolved_questions"]``.
    """
    eids = [str(eid).strip() for eid in (evidence_ids or []) if str(eid).strip()]
    known = _known_evidence_ids(ledger)
    missing_refs = [eid for eid in eids if eid not in known]

    if not eids or missing_refs:
        reason = (
            "missing evidence_ids"
            if not eids
            else f"unknown evidence_ids: {', '.join(missing_refs)}"
        )
        question: dict[str, Any] = {
            "parameter": name,
            "proposed_value": value,
            "unit": unit,
            "provenance": provenance,
            "reason": f"Blocked from calculation ({reason})",
            "code": "E_SOURCE_NO_EVIDENCE",
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        ledger.setdefault("unresolved_questions", []).append(question)
        return False, question

    param = new_parameter(
        name=name,
        value=value,
        unit=unit,
        provenance=provenance,
        evidence_ids=eids,
        notes=notes,
    )
    params = ledger.setdefault("parameters", ParameterMap())
    params[name] = param
    return True, param


def record_solver_or_model_output(
    ledger: dict[str, Any],
    *,
    name: str,
    value: Any,
    unit: str,
    evidence_ids: Sequence[str] | None,
    is_solver: bool = True,
    notes: str = "",
) -> tuple[bool, dict[str, Any]]:
    """Enforce evidence attachment for solver or model outputs entering the ledger."""
    provenance = "solver" if is_solver else "model"
    return record_parameter_guarded(
        ledger,
        name=name,
        value=value,
        unit=unit,
        provenance=provenance,
        evidence_ids=evidence_ids,
        notes=notes,
    )


def filter_admissible_parameters(ledger: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return parameters that have at least one valid known evidence ID."""
    known = _known_evidence_ids(ledger)
    admissible: dict[str, dict[str, Any]] = {}
    params = ledger.get("parameters", {})
    items = params.values() if isinstance(params, dict) else params
    for param in items:
        if not isinstance(param, Mapping):
            continue
        eids = [str(e).strip() for e in param.get("evidence_ids", []) if str(e).strip()]
        if eids and all(eid in known for eid in eids):
            admissible[str(param["name"])] = dict(param)
    return admissible


def dumps(ledger):
    """Serializes a ledger dict to indented JSON text."""
    return json.dumps(ledger, indent=2, ensure_ascii=False)


def loads(text):
    """Parses ledger JSON text; raises ``ValueError`` on bad JSON."""
    return json.loads(text)


def audit_sourced_parameters(ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Audit sourced parameters for valid evidence backing in the ledger.

    Counts parameters whose ``provenance`` is in ``SOURCED_PROVENANCES`` and
    checks whether each has at least one ``evidence_id`` present in
    ``ledger["evidence"]``.
    """
    known = _known_evidence_ids(ledger)
    params = ledger.get("parameters") or {}
    if isinstance(params, Mapping):
        entries = [
            (str(param.get("name") or key), param)
            for key, param in params.items()
            if isinstance(param, Mapping)
        ]
    elif isinstance(params, Sequence) and not isinstance(params, (str, bytes)):
        entries = [
            (str(param.get("name", "")), param)
            for param in params
            if isinstance(param, Mapping)
        ]
    else:
        entries = []

    total_sourced = 0
    with_evidence = 0
    missing: list[str] = []

    for name, param in entries:
        if _scalar_id(param.get("provenance")) is None or param.get("provenance") not in SOURCED_PROVENANCES:
            continue
        total_sourced += 1
        eids = [
            str(eid).strip()
            for eid in (param.get("evidence_ids") or [])
            if str(eid).strip()
        ]
        if any(eid in known for eid in eids):
            with_evidence += 1
        else:
            missing.append(name)

    missing.sort()
    return {
        "total_sourced": total_sourced,
        "with_evidence": with_evidence,
        "without_evidence": len(missing),
        "missing": missing,
    }
