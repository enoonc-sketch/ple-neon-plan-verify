"""Pre-delivery execution gate checks over TaskPlan and engineering ledger.

This module implements six deterministic, task-agnostic delivery gates
that run before final deliverable sign-off:

1. **Branch / terminal coverage** (:func:`check_branch_terminal_coverage`):
   Derives required terminal types and expected counts directly from the
   plan text (``constraints``, ``objective``, ``deliverables.verification``,
   ``verification_plan``) without hardcoding domain equipment names, and
   verifies that the ledger (``parameters``, ``register``, ``calculations``)
   records numeric connection evidence (a connected count or an ``a/b``
   coverage ratio) meeting the required count.
2. **Collision / clearance self-check** (:func:`check_collision_self_check`):
   Activates when the plan text mentions routing, collision, clash,
   clearance, or keep-out requirements; requires numeric ``collision count``
   or ``minimum clearance`` records in the ledger and rejects any non-zero
   collision count (or negative clearance). Remains inactive when neither
   routing language nor a populated ledger is present.
3. **Ledger completeness** (:func:`check_ledger_completeness`):
   Enforces a minimum ledger entry count (``parameters + register +
   calculations``) scaled to the plan's constraint count.

   Empirical rationale (probe measurements on constraint-heavy tasks):
   强模型在约束重题上的台账条目数实测为 31 条，弱模型为 15 条；门槛取保守
   中间值——当 ``len(constraints) >= 10`` 时，要求台账总条目数
   ``>= len(constraints)``，低于则报 ``error``；当 ``5 <= len(constraints) <= 9``
   时，低于仅报 ``warning``；当 ``len(constraints) < 5`` 时门禁不激活。
4. **Ledger constraint recall** (:func:`check_ledger_recall`):
   Reconciles each plan constraint against ledger entries using numeric
   anchors (with adjacent unit tokens) and salient-word overlap. Activates
   when ``len(constraints) >= 5``; reports ``error`` when recall < 0.8 and
   ``warning`` when 0.8 <= recall < 1.0, listing uncovered constraints.
5. **Hard compliance numeric evidence** (:func:`check_hard_compliance_evidence`):
   Identifies plan constraints with hard numeric limits (e.g. ``<=``, ``>=``,
   ``max``, ``min``, ``not exceed``, ``at least``, ``limit``, ``shall not``)
   and requires a matching ledger entry that hits the constraint's anchor,
   contains a numeric value, and states a compliance conclusion.
6. **Deliverable landing** (:func:`check_deliverable_landing`):
   Verifies that deliverables exist and are non-empty on disk (or notes
   remote-only MCP landing as a warning when corroborated by
   ``mcp_write_log``) and flags any missing rubric sections. Inactive when
   ``deliverable_states`` is ``None``.

Every check returns issue dicts of the form
``{"severity": "error"|"warning", "code": ..., "message": ...,
"location": ...}``, matching :mod:`ple.engineering.validators`.
Standard library only.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

# ---------------------------------------------------------------------------
# Generic topology / distribution nouns (no domain-specific equipment names)
# ---------------------------------------------------------------------------

GENERIC_TERMINAL_NOUNS: frozenset[str] = frozenset({
    "bank",
    "bay",
    "branch",
    "circuit",
    "connection",
    "drop",
    "endpoint",
    "feeder",
    "header",
    "lateral",
    "leg",
    "line",
    "load",
    "loop",
    "manifold",
    "module",
    "node",
    "outlet",
    "point",
    "port",
    "riser",
    "row",
    "segment",
    "station",
    "string",
    "stub",
    "subbranch",
    "tap",
    "terminal",
    "trunk",
    "unit",
    "zone",
})

# Words that never represent physical branch/terminal entities when parsed
# from "each/every/per X" or "all N X".
_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "both", "but", "by", "can", "could", "do", "does", "done", "each",
    "either", "every", "for", "from", "had", "has", "have", "if", "in",
    "into", "is", "it", "its", "may", "might", "must", "neither", "no",
    "nor", "not", "of", "on", "one", "only", "or", "other", "our", "out",
    "per", "shall", "should", "so", "some", "such", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "to", "under", "up", "use", "using", "was", "we", "were",
    "what", "when", "where", "which", "while", "who", "will", "with",
    "within", "without", "would",
})

_NON_TERMINAL_WORDS: frozenset[str] = frozenset({
    "alternative", "amp", "area", "assumption", "average", "btu", "budget",
    "calc", "calculation", "case", "cfm", "check", "cm", "code", "column",
    "condition", "constraint", "cost", "criteria", "criterion", "day",
    "deliverable", "design", "dimension", "document", "drawing", "entry",
    "equation", "error", "factor", "family", "field", "figure", "file",
    "foot", "formula", "ft", "gpm", "height", "hour", "inch", "input",
    "item", "iteration", "kg", "kip", "kpa", "kw", "lb", "length", "level",
    "limit", "lps", "margin", "mass", "max", "maximum", "mean", "meter",
    "method", "min", "minimum", "minute", "mm", "mode", "model", "month",
    "mw", "note", "number", "objective", "option", "output", "page",
    "parameter", "pass", "pcf", "percent", "percentage", "phase", "plan",
    "plf", "price", "psf", "psi", "rate", "ratio", "record", "register",
    "report", "requirement", "result", "rule", "run", "sample", "scenario",
    "second", "section", "sheet", "stage", "standard", "step", "sum",
    "summary", "tab", "table", "test", "threshold", "time", "tolerance",
    "total", "trial", "value", "variable", "version", "view", "volt",
    "volume", "watt", "weight", "width", "work", "year",
})

# Common adjectives/modifiers that may precede a generic terminal noun
# (e.g., "all 4 supply headers", "12 secondary branches").
_MODIFIER_WORDS: frozenset[str] = frozenset({
    "active", "auxiliary", "backup", "branch", "chilled", "cold", "common",
    "cooling", "data", "dedicated", "distribution", "downstream", "east",
    "electrical", "end", "exhaust", "external", "final", "heating", "hot",
    "individual", "inner", "internal", "local", "lower", "main", "north",
    "outer", "power", "primary", "redundant", "return", "secondary",
    "service", "signal", "south", "sub", "supply", "terminal", "upper",
    "upstream", "west",
})

# Verbs/nouns indicating a connection/coverage obligation for dynamically
# discovered terminal types in "each/every/per <X>".
_CONNECTION_CONTEXT_RE = re.compile(
    r"\b(?:connect(?:ed|ing|ion|ions)?|serv(?:e|ed|ing)|fe(?:ed|d|eding)|"
    r"suppl(?:y|ied|ying)|rout(?:e|ed|ing)|terminat(?:e|ed|ing|ion)|"
    r"tap(?:ped|ping)?|drop(?:ped|s)?|reach(?:ed|ing)?|ti(?:e|ed|ying)|"
    r"cover(?:ed|age|ing)?|link(?:ed|ing)?|attach(?:ed|ing)?|hook(?:ed)?|"
    r"branch(?:ed|ing|es)?|header(?:s)?|manifold(?:s)?|distribution)\b",
    re.IGNORECASE,
)

# Ledger tokens signalling that a numeric value represents connection or
# coverage rather than a physical dimension (e.g., spacing, pressure drop).
_CONNECTION_EVIDENCE_TOKENS: frozenset[str] = frozenset({
    "active", "attach", "attached", "connect", "connected", "connection",
    "connections", "count", "cover", "coverage", "covered", "fed", "feed",
    "hooked", "link", "linked", "reach", "reached", "route", "routed",
    "serve", "served", "supplied", "supply", "terminate", "terminated",
    "tied", "total", "verified",
})

_CONNECTED_FIELD_KEYS: frozenset[str] = frozenset({
    "connected", "connected_count", "covered", "covered_count",
    "served", "served_count", "routed", "routed_count",
    "fed", "fed_count", "terminated", "terminated_count",
    "linked", "linked_count", "reached", "reached_count",
})

_DENOM_FIELD_KEYS: frozenset[str] = frozenset({
    "total", "total_count", "expected", "expected_count",
    "required", "required_count", "target", "target_count",
})

_VALUE_FIELD_KEYS: frozenset[str] = frozenset({
    "value", "count", "actual", "measured", "result", "num", "number",
})

_NON_COUNT_UNITS: frozenset[str] = frozenset({
    "%", "a", "amp", "amps", "bar", "btu", "btuh", "c", "cfm", "cm", "db",
    "deg", "f", "ft", "ft2", "ft3", "g", "gal", "gpm", "hp", "hr", "hz",
    "in", "in2", "in3", "k", "kg", "kip", "kips", "km", "kn", "kpa", "kv",
    "kva", "kw", "kwh", "l", "lb", "lbs", "lpm", "lps", "m", "m2", "m3",
    "mm", "mm2", "mpa", "ms", "mw", "n", "nm", "ohm", "pa", "pcf",
    "t", "tonne", "tonnes", "mva", "gva", "gpa", "mbar", "mn", "mwh",
    "ka", "ma", "mv", "khz", "mhz", "kg/m3", "m/s", "l/s", "m3/h",
    "percent", "plf", "psf", "psi", "rpm", "s", "sec", "v", "va", "volt",
    "volts", "w", "watt", "watts",
})

# Regexes for Check 1 (branch / terminal coverage)
_ALL_N_RE = re.compile(
    r"\ball\s+(\d+)\s+([a-z][a-z0-9_-]*)(?:\s+([a-z][a-z0-9_-]*))?\b",
    re.IGNORECASE,
)
_EACH_PER_RE = re.compile(
    r"\b(?:each|every|per)\s+([a-z][a-z0-9_-]*)(?:\s+([a-z][a-z0-9_-]*))?\b",
    re.IGNORECASE,
)
_PER_UNIT_MEASURE_RE = re.compile(
    r"\bper\s+unit\s+(?:area|length|volume|weight|mass|time|width|height)\b",
    re.IGNORECASE,
)
_GENERIC_NOUN_ALT = "|".join(
    sorted(
        {n for n in GENERIC_TERMINAL_NOUNS}
        | {n + "s" for n in GENERIC_TERMINAL_NOUNS}
        | {n + "es" for n in GENERIC_TERMINAL_NOUNS if n.endswith(("ch", "sh", "x", "z", "s"))},
        key=len,
        reverse=True,
    )
)
_N_GENERIC_RE = re.compile(
    rf"\b(\d+)\s+(?:([a-z][a-z0-9_-]*)\s+)?({_GENERIC_NOUN_ALT})\b",
    re.IGNORECASE,
)
_RATIO_RE = re.compile(
    r"(?<![/\d.])(\d+)\s*/\s*(\d+)(?![/\d.])"
    r"(?!\s*(?:in(?:ch(?:es)?)?|ft|mm|cm|m|psi|kpa|hp|kw|v|a)\b)",
    re.IGNORECASE,
)

# Regexes for Check 2 (collision / clearance self-check)
_ROUTING_COLLISION_RE = re.compile(
    r"\b(routing|collisions?|clash(?:es)?|clearances?|keep[\s-]?outs?)\b",
    re.IGNORECASE,
)
_COLLISION_TOKENS: frozenset[str] = frozenset({
    "clash", "clashes", "collision", "collisions", "interference",
    "interferences",
})
_CLEARANCE_TOKENS: frozenset[str] = frozenset({
    "clearance", "clearances",
})
_TEXT_COLLISION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:collision|clash|interference)s?\s*(?:count|num|number|total)?\s*"
        r"(?:[:=]|is|are|=)\s*(\d+(?:\.\d+)?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d+)\s+(?:collisions?|clash(?:es)?|interferences?)\b",
        re.IGNORECASE,
    ),
)
_TEXT_CLEARANCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:min(?:imum)?\s+)?clearance\s*(?:[:=]|is|=)?\s*"
        r"([-+]?\d+(?:\.\d+)?)\b",
        re.IGNORECASE,
    ),
)

# Thresholds for Check 3 (ledger completeness)
# Probe evidence: strong model ~31 ledger entries vs weak model ~15 entries
# on constraint-heavy tasks; conservative middle threshold = constraint count
# when constraints >= 10 (error), 5..9 (warning), <5 (inactive).
LEDGER_ERROR_CONSTRAINT_THRESHOLD = 10
LEDGER_WARNING_CONSTRAINT_THRESHOLD = 5

# Thresholds & patterns for Check 4 (ledger recall) and Check 5 (hard compliance)
LEDGER_RECALL_MIN_CONSTRAINTS = 5
LEDGER_RECALL_ERROR_THRESHOLD = 0.8
LEDGER_RECALL_MAX_LISTED = 10
LEDGER_RECALL_TRUNCATE_LEN = 120

_NUM_WITH_UNIT_RE = re.compile(
    r"(?<![a-zA-Z0-9_.])([-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"(%|°[CFcf]?|[a-zA-Z][a-zA-Z0-9/^²³°_-]{0,11})?",
)
_NON_UNIT_ADJACENT: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "if", "is", "it", "of", "on", "or", "per", "shall", "should", "than",
    "that", "the", "then", "this", "to", "was", "were", "will", "with",
})

_HARD_LIMIT_EXPR_RE = re.compile(
    r"(?:<=|>=|≤|≥|<|>|"
    r"\b(?:max(?:imum)?|min(?:imum)?|not\s+exceed|must\s+not\s+exceed|"
    r"shall\s+not(?:\s+exceed)?|cannot\s+exceed|no\s+more\s+than|"
    r"no\s+less\s+than|at\s+least|at\s+most|limit(?:ed)?(?:\s+to)?)\b)",
    re.IGNORECASE,
)

_CONCLUSION_RE = re.compile(
    r"\b(?:pass(?:ed|es|ing)?|fail(?:ed|s|ing|ure)?|"
    r"non[-_\s]?compliant|compliant|compliance|"
    r"ok|okay|exceed(?:s|ed|ing)?|within|met|unmet|"
    r"satisf(?:y|ied|ies)|violat(?:e|ed|es|ion)|"
    r"verified|confirmed|approved|rejected)\b",
    re.IGNORECASE,
)
_CONCLUSION_BOOL_KEYS: frozenset[str] = frozenset({
    "pass", "passed", "ok", "compliant", "compliance", "satisfied", "met",
    "verified", "status", "verdict", "result",
})

_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_SPLIT_RE = re.compile(r"[^a-zA-Z0-9]+")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _issue(severity: str, code: str, message: str, location: str = "") -> dict[str, str]:
    return {
        "severity": severity,
        "code": code,
        "message": message,
        "location": location,
    }


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _parse_number(value: Any) -> float | int | None:
    if _is_number(value):
        return value
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[-+]?\d+", text):
            return int(text)
        if re.fullmatch(r"[-+]?\d+\.\d+", text):
            parsed = float(text)
            return parsed if math.isfinite(parsed) else None
    return None


def _parse_ratios(text: str) -> list[tuple[int, int]]:
    results: list[tuple[int, int]] = []
    for match in _RATIO_RE.finditer(text):
        num = int(match.group(1))
        den = int(match.group(2))
        if den > 0:
            results.append((num, den))
    return results


def _singularize(word: str) -> str:
    w = word.strip().lower().strip(".,;:!?()[]{}\"'")
    if len(w) <= 2:
        return w
    if w.endswith("ies") and len(w) > 3:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "xes", "zes", "ses")) and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _tokenize(text: str) -> list[str]:
    if not isinstance(text, str) or not text:
        return []
    expanded = _CAMEL_SPLIT_RE.sub(" ", text)
    return [tok.lower() for tok in _TOKEN_SPLIT_RE.split(expanded) if tok]


def _singular_tokens(text: str) -> set[str]:
    tokens = _tokenize(text)
    return set(tokens) | {_singularize(t) for t in tokens}


def _term_token_seq(term: str) -> list[str]:
    """Singularized token sequence of a terminal term.

    Terminal terms are extracted from plan text with hyphens/underscores
    intact (e.g. ``tie-in``), while ledger text is tokenized on every
    non-alphanumeric character, so ``tie-in`` becomes ``{tie, in}`` and a
    plain ``term in tokens`` check can never match -- no ledger record
    shape could ever satisfy a hyphenated term (T25 ple-batch-1225:
    DG_TERMINAL_COVERAGE_MISSING 1->1 across both repair rounds).
    Matching therefore compares token sequences, not raw strings.
    """
    return [_singularize(t) for t in _tokenize(term)]


def _text_matches_term(text: Any, term: str) -> bool:
    """True when ``term``'s token sequence appears contiguously in text.

    ``tie-in``, ``tie_in`` and ``tie in`` all match term ``tie-in``;
    scattered tokens (``tie`` ... ``in`` far apart) do not.
    """
    if not isinstance(text, str) or not text:
        return False
    needle = _term_token_seq(term)
    if not needle:
        return False
    haystack = [_singularize(t) for t in _tokenize(text)]
    n = len(needle)
    return any(haystack[i:i + n] == needle for i in range(len(haystack) - n + 1))


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _collect_plan_texts(plan: Any) -> list[tuple[str, str]]:
    """Extracts ``(location, text)`` pairs from plan fields."""
    if plan is None:
        return []
    texts: list[tuple[str, str]] = []

    objective = _get_field(plan, "objective", "")
    if isinstance(objective, str) and objective.strip():
        texts.append(("plan.objective", objective))

    constraints = _get_field(plan, "constraints", None) or []
    if isinstance(constraints, list):
        for idx, item in enumerate(constraints):
            if isinstance(item, str) and item.strip():
                texts.append((f"plan.constraints[{idx}]", item))

    deliverables = _get_field(plan, "deliverables", None) or []
    if isinstance(deliverables, list):
        for idx, item in enumerate(deliverables):
            verification = _get_field(item, "verification", "")
            if isinstance(verification, str) and verification.strip():
                texts.append((f"plan.deliverables[{idx}].verification", verification))

    verification_plan = _get_field(plan, "verification_plan", None) or []
    if isinstance(verification_plan, list):
        for idx, item in enumerate(verification_plan):
            if isinstance(item, str) and item.strip():
                texts.append((f"plan.verification_plan[{idx}]", item))
            elif isinstance(item, dict):
                parts = [
                    str(item.get(k))
                    for k in ("key", "scope", "description", "notes")
                    if isinstance(item.get(k), str) and item.get(k).strip()
                ]
                if parts:
                    texts.append((f"plan.verification_plan[{idx}]", " ".join(parts)))
    return texts


def _iter_ledger_entries(ledger: Any) -> list[tuple[str, str, Any]]:
    """Returns ``(location, entry_name, entry_value)`` across ledger sections."""
    if not isinstance(ledger, dict):
        return []
    entries: list[tuple[str, str, Any]] = []

    params = ledger.get("parameters")
    if isinstance(params, dict):
        for name, val in params.items():
            entries.append((f"parameters.{name}", str(name), val))
    elif isinstance(params, list):
        for idx, val in enumerate(params):
            name = str(val.get("name") or val.get("id") or "") if isinstance(val, dict) else ""
            entries.append((f"parameters[{idx}]", name, val))

    register = ledger.get("register")
    if isinstance(register, list):
        for idx, val in enumerate(register):
            name = ""
            if isinstance(val, dict):
                name = str(val.get("key") or val.get("id") or val.get("name") or val.get("check") or "")
            entries.append((f"register[{idx}]", name, val))
    elif isinstance(register, dict):
        for name, val in register.items():
            entries.append((f"register.{name}", str(name), val))

    calculations = ledger.get("calculations")
    if isinstance(calculations, list):
        for idx, val in enumerate(calculations):
            name = ""
            if isinstance(val, dict):
                name = str(val.get("id") or val.get("name") or val.get("title") or "")
            entries.append((f"calculations[{idx}]", name, val))
    elif isinstance(calculations, dict):
        for name, val in calculations.items():
            entries.append((f"calculations.{name}", str(name), val))

    return entries


def _count_ledger_entries(ledger: Any) -> tuple[int, int, int, int]:
    """Counts entries in ``parameters``, ``register``, and ``calculations``."""
    if not isinstance(ledger, dict):
        return 0, 0, 0, 0

    def _section_len(val: Any) -> int:
        if isinstance(val, (dict, list)):
            return len(val)
        return 0

    n_params = _section_len(ledger.get("parameters"))
    n_reg = _section_len(ledger.get("register"))
    n_calc = _section_len(ledger.get("calculations"))
    return n_params + n_reg + n_calc, n_params, n_reg, n_calc


def _flatten_strings(obj: Any, prefix: str = "") -> list[tuple[str, str]]:
    """Collects ``(subpath, text)`` from strings inside a dict/list entry."""
    found: list[tuple[str, str]] = []
    if isinstance(obj, str):
        found.append((prefix, obj))
    elif isinstance(obj, dict):
        for key, val in obj.items():
            sub = f"{prefix}.{key}" if prefix else str(key)
            found.extend(_flatten_strings(val, sub))
    elif isinstance(obj, list):
        for idx, val in enumerate(obj):
            sub = f"{prefix}[{idx}]"
            found.extend(_flatten_strings(val, sub))
    return found


def _flatten_numbers(obj: Any) -> list[float]:
    """Collects numeric values from scalar fields and strings inside an entry."""
    nums: list[float] = []
    if _is_number(obj):
        nums.append(float(obj))
    elif isinstance(obj, str):
        for match in _NUM_WITH_UNIT_RE.finditer(obj):
            raw = match.group(1).replace(",", "")
            try:
                val = float(raw)
            except ValueError:
                continue
            if math.isfinite(val):
                nums.append(val)
    elif isinstance(obj, dict):
        for val in obj.values():
            nums.extend(_flatten_numbers(val))
    elif isinstance(obj, list):
        for val in obj:
            nums.extend(_flatten_numbers(val))
    return nums


def _extract_constraints(plan: Any) -> list[tuple[int, str]]:
    """Returns ``(index, text)`` for non-empty string constraints in ``plan``."""
    raw = _get_field(plan, "constraints", None) or []
    if not isinstance(raw, list):
        return []
    return [
        (idx, item.strip())
        for idx, item in enumerate(raw)
        if isinstance(item, str) and item.strip()
    ]


def _truncate(text: str, limit: int = LEDGER_RECALL_TRUNCATE_LEN) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 3)] + "..."


def _salient_words(text: str) -> set[str]:
    """Extracts normalized salient words (len >= 4, non-stopword, singularized)."""
    words: set[str] = set()
    for tok in _tokenize(text):
        if tok.isdigit() or tok in _STOPWORDS:
            continue
        norm = _singularize(tok)
        if len(norm) >= 4 and norm not in _STOPWORDS and not norm.isdigit():
            words.add(norm)
    return words


# ---------------------------------------------------------------------------
# Unit canonicalisation / equivalence (unit audit, fix6 follow-up)
#
# Anchors keep their original case: SI prefixes are case-sensitive
# (MW != mW, MA != mA, Pa != pA), so lower-casing everything both
# invented collisions and, via camel-case token splitting, broke exact
# matches for kW/kPa/kV/kA/degC unit fields. Synonyms and spelled-out
# forms map to one canonical name, and equivalent quantities in
# different units of one dimension (500 mm == 0.5 m == 50 cm,
# 1500 kW == 1.5 MW, 313.15 K == 40 degC) count as the same anchor,
# while the same raw number in a different unit (5 cm vs 5 mm) is a
# conflict that salient-word overlap must not paper over.
# ---------------------------------------------------------------------------

_UNIT_CANON_EXACT: dict[str, str] = {
    "A": "A", "V": "V", "W": "W", "K": "K", "N": "N", "L": "L",
    "Pa": "Pa", "kPa": "kPa", "MPa": "MPa", "GPa": "GPa", "mPa": "mPa",
    "Hz": "Hz", "kHz": "kHz", "MHz": "MHz", "GHz": "GHz",
    "kW": "kW", "MW": "MW", "GW": "GW", "mW": "mW",
    "VA": "VA", "kVA": "kVA", "MVA": "MVA",
    "mA": "mA", "kA": "kA", "MA": "MA",
    "mV": "mV", "kV": "kV", "MV": "MV",
    "kN": "kN", "MN": "MN", "J": "J", "kJ": "kJ", "MJ": "MJ",
    "BTU": "BTU", "BTUh": "BTUh", "degC": "degC", "degF": "degF",
    "°C": "degC", "°F": "degF", "Ω": "ohm", "kWh": "kWh",
    "MWh": "MWh", "Wh": "Wh", "Nm": "Nm",
}

_UNIT_CANON_LOWER: dict[str, str] = {
    "mm": "mm", "millimeter": "mm", "millimeters": "mm",
    "millimetre": "mm", "millimetres": "mm",
    "cm": "cm", "centimeter": "cm", "centimeters": "cm",
    "centimetre": "cm", "centimetres": "cm",
    "m": "m", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "km": "km", "kilometer": "km", "kilometers": "km",
    "kilometre": "km", "kilometres": "km",
    "in": "in", "inch": "in", "inches": "in",
    "ft": "ft", "foot": "ft", "feet": "ft",
    "yd": "yd", "yard": "yd", "yards": "yd",
    "mi": "mi", "mile": "mi", "miles": "mi",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "g": "g", "gram": "g", "grams": "g",
    "t": "t", "tonne": "t", "tonnes": "t",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "n": "N", "newton": "N", "newtons": "N",
    "kn": "kN", "kilonewton": "kN", "kilonewtons": "kN",
    "kip": "kip", "kips": "kip", "lbf": "lbf",
    "pa": "Pa", "pascal": "Pa", "pascals": "Pa",
    "kpa": "kPa", "kilopascal": "kPa", "kilopascals": "kPa",
    "mpa": "MPa", "megapascal": "MPa", "megapascals": "MPa",
    "gpa": "GPa", "bar": "bar", "bars": "bar",
    "mbar": "mbar", "millibar": "mbar", "millibars": "mbar",
    "psi": "psi", "ksi": "ksi", "psf": "psf", "ksf": "ksf",
    "plf": "plf", "klf": "klf", "atm": "atm",
    "w": "W", "watt": "W", "watts": "W",
    "kw": "kW", "kilowatt": "kW", "kilowatts": "kW",
    "mw": "MW", "megawatt": "MW", "megawatts": "MW",
    "gw": "GW", "va": "VA", "kva": "kVA", "mva": "MVA",
    "var": "var", "kvar": "kvar", "mvar": "Mvar", "hp": "hp",
    "a": "A", "amp": "A", "amps": "A", "ampere": "A", "amperes": "A",
    "ma": "mA", "ka": "kA", "kiloamp": "kA", "kiloamps": "kA",
    "v": "V", "volt": "V", "volts": "V",
    "kv": "kV", "kilovolt": "kV", "kilovolts": "kV", "mv": "mV",
    "hz": "Hz", "hertz": "Hz", "khz": "kHz", "mhz": "MHz",
    "ohm": "ohm", "ohms": "ohm", "kohm": "kohm",
    "kelvin": "K", "celsius": "degC", "fahrenheit": "degF",
    "degc": "degC", "degf": "degF",
    "%": "%", "percent": "%", "percentage": "%", "pct": "%",
    "ppm": "ppm",
    "s": "s", "sec": "s", "secs": "s", "second": "s", "seconds": "s",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "hr": "hr", "hrs": "hr", "hour": "hr", "hours": "hr", "h": "hr",
    "day": "day", "days": "day",
    "l": "L", "liter": "L", "liters": "L", "litre": "L", "litres": "L",
    "gal": "gal", "gallon": "gal", "gallons": "gal",
    "cfm": "cfm", "gpm": "gpm", "lps": "lps",
    "j": "J", "kj": "kJ", "mj": "MJ", "btu": "BTU", "btuh": "BTUh",
    "kwh": "kWh", "mwh": "MWh", "wh": "Wh",
    "m2": "m2", "cm2": "cm2", "mm2": "mm2", "ft2": "ft2", "in2": "in2",
    "m3": "m3", "ft3": "ft3", "in3": "in3", "acre": "acre",
    "mph": "mph", "knot": "knot", "knots": "knot",
    "rad": "rad", "deg": "deg", "degree": "deg", "degrees": "deg",
    "rpm": "rpm", "db": "db",
}

# canonical unit -> (factor to SI, dimension key, offset to SI)
_UNIT_SI: dict[str, tuple[float, str, float]] = {
    "mm": (0.001, "length", 0.0), "cm": (0.01, "length", 0.0),
    "m": (1.0, "length", 0.0), "km": (1000.0, "length", 0.0),
    "in": (0.0254, "length", 0.0), "ft": (0.3048, "length", 0.0),
    "yd": (0.9144, "length", 0.0), "mi": (1609.344, "length", 0.0),
    "g": (0.001, "mass", 0.0), "kg": (1.0, "mass", 0.0),
    "t": (1000.0, "mass", 0.0), "lb": (0.45359237, "mass", 0.0),
    "N": (1.0, "force", 0.0), "kN": (1000.0, "force", 0.0),
    "MN": (1e6, "force", 0.0), "lbf": (4.4482216152605, "force", 0.0),
    "kip": (4448.2216152605, "force", 0.0),
    "Pa": (1.0, "pressure", 0.0), "kPa": (1000.0, "pressure", 0.0),
    "MPa": (1e6, "pressure", 0.0), "GPa": (1e9, "pressure", 0.0),
    "mPa": (0.001, "pressure", 0.0), "bar": (1e5, "pressure", 0.0),
    "mbar": (100.0, "pressure", 0.0), "atm": (101325.0, "pressure", 0.0),
    "psi": (6894.757293168, "pressure", 0.0),
    "ksi": (6894757.293168, "pressure", 0.0),
    "psf": (47.88025898, "pressure", 0.0),
    "ksf": (47880.25898, "pressure", 0.0),
    "plf": (14.59390294, "line_load", 0.0),
    "klf": (14593.90294, "line_load", 0.0),
    "mW": (0.001, "power", 0.0), "W": (1.0, "power", 0.0),
    "kW": (1000.0, "power", 0.0), "MW": (1e6, "power", 0.0),
    "GW": (1e9, "power", 0.0), "hp": (745.699872, "power", 0.0),
    "VA": (1.0, "power", 0.0), "kVA": (1000.0, "power", 0.0),
    "MVA": (1e6, "power", 0.0), "var": (1.0, "power", 0.0),
    "kvar": (1000.0, "power", 0.0), "Mvar": (1e6, "power", 0.0),
    "BTUh": (1055.05585262 / 3600.0, "power", 0.0),
    "mA": (0.001, "current", 0.0), "A": (1.0, "current", 0.0),
    "kA": (1000.0, "current", 0.0), "MA": (1e6, "current", 0.0),
    "mV": (0.001, "voltage", 0.0), "V": (1.0, "voltage", 0.0),
    "kV": (1000.0, "voltage", 0.0), "MV": (1e6, "voltage", 0.0),
    "ohm": (1.0, "resistance", 0.0), "kohm": (1000.0, "resistance", 0.0),
    "Hz": (1.0, "frequency", 0.0), "kHz": (1000.0, "frequency", 0.0),
    "MHz": (1e6, "frequency", 0.0), "GHz": (1e9, "frequency", 0.0),
    "K": (1.0, "temperature", 0.0),
    "degC": (1.0, "temperature", 273.15),
    "degF": (5.0 / 9.0, "temperature", 255.3722222222222),
    "%": (0.01, "dimless", 0.0), "ppm": (1e-6, "dimless", 0.0),
    "rad": (1.0, "angle", 0.0), "deg": (math.pi / 180.0, "angle", 0.0),
    "s": (1.0, "time", 0.0), "min": (60.0, "time", 0.0),
    "hr": (3600.0, "time", 0.0), "day": (86400.0, "time", 0.0),
    "J": (1.0, "energy", 0.0), "kJ": (1000.0, "energy", 0.0),
    "MJ": (1e6, "energy", 0.0), "BTU": (1055.05585262, "energy", 0.0),
    "Wh": (3600.0, "energy", 0.0), "kWh": (3.6e6, "energy", 0.0),
    "MWh": (3.6e9, "energy", 0.0), "Nm": (1.0, "energy", 0.0),
    "mm2": (1e-6, "area", 0.0), "cm2": (1e-4, "area", 0.0),
    "m2": (1.0, "area", 0.0), "in2": (0.00064516, "area", 0.0),
    "ft2": (0.09290304, "area", 0.0), "acre": (4046.8564224, "area", 0.0),
    "L": (0.001, "volume", 0.0), "m3": (1.0, "volume", 0.0),
    "in3": (1.6387064e-5, "volume", 0.0),
    "ft3": (0.028316846592, "volume", 0.0),
    "gal": (0.003785411784, "volume", 0.0),
    "cfm": (0.028316846592 / 60.0, "flow", 0.0),
    "gpm": (0.003785411784 / 60.0, "flow", 0.0),
    "lps": (0.001, "flow", 0.0),
    "mph": (0.44704, "velocity", 0.0), "knot": (0.514444, "velocity", 0.0),
}


def _canonical_unit(raw: Any) -> str | None:
    """Canonicalises a unit token, preserving SI case distinctions.

    Compound units (``kg/m3``, ``m/s``, ``kW/m2``) canonicalise part by
    part. Unknown words fall back to lower-case singular so equality
    still works for exotic units.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip().strip(".,;:!?()[]{}\"'")
    text = text.replace("²", "2").replace("³", "3").replace(" ", "")
    if not text:
        return None
    if "/" in text or "*" in text:
        parts = re.split(r"([/*])", text)
        canon_parts = []
        for part in parts:
            if part in ("/", "*"):
                canon_parts.append(part)
            elif part:
                canon = _canonical_unit(part)
                if canon is None:
                    return None
                canon_parts.append(canon)
        return "".join(canon_parts)
    if text in _UNIT_CANON_EXACT:
        return _UNIT_CANON_EXACT[text]
    lowered = text.lower()
    if lowered in _UNIT_CANON_LOWER:
        return _UNIT_CANON_LOWER[lowered]
    return _singularize(lowered)


def _unit_si(unit: str | None) -> tuple[float, str, float] | None:
    """Returns ``(factor, dimension, offset)`` for a canonical unit.

    Compound units compose multiplicatively when every part is known
    (``kg/m3`` -> mass/length^3 style dimension key).
    """
    if not unit:
        return None
    if unit in _UNIT_SI:
        return _UNIT_SI[unit]
    if "/" in unit or "*" in unit:
        factor, dims = 1.0, []
        sign = 1
        for part in re.split(r"([/*])", unit):
            if part == "/":
                sign = -1
                continue
            if part == "*":
                sign = 1
                continue
            if not part:
                continue
            match = re.fullmatch(r"(.+?)([23])?", part)
            base, exp = match.group(1), int(match.group(2) or 1)
            # m2/m3 style parts are registry units themselves; only
            # split the exponent when the whole part is unknown.
            if part in _UNIT_SI:
                base, exp = part, 1
            entry = _UNIT_SI.get(base)
            if entry is None or entry[2] != 0.0:
                return None
            factor *= entry[0] ** (sign * exp)
            dims.append(f"{entry[1]}^{sign * exp}")
        return factor, "*".join(sorted(dims)), 0.0
    return None


def _quantities_equivalent(val_a: float, unit_a: str | None,
                           val_b: float, unit_b: str | None) -> bool:
    """True when two quantities are the same physical amount."""
    if unit_a is None or unit_b is None:
        return False
    if unit_a == unit_b:
        return math.isclose(val_a, val_b, rel_tol=1e-6, abs_tol=1e-9)
    si_a, si_b = _unit_si(unit_a), _unit_si(unit_b)
    if si_a is None or si_b is None or si_a[1] != si_b[1]:
        return False
    amount_a = val_a * si_a[0] + si_a[2]
    amount_b = val_b * si_b[0] + si_b[2]
    return math.isclose(amount_a, amount_b, rel_tol=1e-3, abs_tol=1e-9)


def _extract_numeric_anchors(text: str) -> list[tuple[float, str | None]]:
    """Extracts ``(number, canonical_adjacent_unit_or_none)`` anchors."""
    anchors: list[tuple[float, str | None]] = []
    for match in _NUM_WITH_UNIT_RE.finditer(text):
        raw_num = match.group(1).replace(",", "")
        try:
            val = float(raw_num)
        except ValueError:
            continue
        if not math.isfinite(val):
            continue
        raw_unit = match.group(2)
        unit: str | None = None
        if raw_unit:
            stripped = raw_unit.strip()
            lowered = stripped.lower().rstrip(".,;:!?")
            # Uppercase single-letter units (A/V/W/K) are units, not
            # the article "a"; lowercase "a"/"k" stay non-units
            # ("5 a ..." article, "5k" count shorthand).
            if lowered and stripped not in ("a", "k") and (
                    lowered not in _NON_UNIT_ADJACENT
                    or stripped in ("A", "V", "W", "K")):
                unit = _canonical_unit(stripped)
        anchors.append((val, unit))
    return anchors


_VALUE_QTY_KEYS = ("value", "actual", "measured", "result", "reading",
                   "limit", "required", "target")


def _entry_quantities(entry: Any, combined_text: str,
                      unit_field: str | None) -> list[tuple[float, str]]:
    """Collects ``(value, canonical_unit)`` quantities an entry states.

    Sources: numeric anchors in the entry text (``"0.5 m"``) and
    value-like fields paired with the entry's unit/units field.
    """
    quantities: list[tuple[float, str]] = [
        (v, u) for v, u in _extract_numeric_anchors(combined_text) if u
    ]
    if unit_field and isinstance(entry, dict):
        for key in _VALUE_QTY_KEYS:
            raw = entry.get(key)
            num = _parse_number(raw) if isinstance(raw, (int, float, str)) \
                else None
            if num is not None and math.isfinite(float(num)):
                quantities.append((float(num), unit_field))
    return quantities



def _build_ledger_index(ledger: Any) -> list[dict[str, Any]]:
    """Pre-indexes ledger entries for anchor, numeric, and conclusion matching."""
    indexed: list[dict[str, Any]] = []
    for location, name, entry in _iter_ledger_entries(ledger):
        strings = [name] if name else []
        if isinstance(entry, dict):
            strings.extend(str(k) for k in entry.keys())
        strings.extend(text for _, text in _flatten_strings(entry))
        combined_text = " ".join(s for s in strings if s)

        tokens = _singular_tokens(combined_text)
        # Preserve symbol-like unit tokens such as "%" or "°c"
        for s in strings:
            if "%" in s:
                tokens.add("%")
            for deg_match in re.finditer(r"°[cf]?", s, re.IGNORECASE):
                tokens.add(deg_match.group(0).lower())

        for _v, _u in _extract_numeric_anchors(combined_text):
            if _u:
                tokens.add(_u.lower())
        salient = _salient_words(combined_text)
        numbers = _flatten_numbers(entry)

        has_unit_field = False
        unit_field = None
        if isinstance(entry, dict):
            # Register rows spell it "units", parameters "unit"; both
            # must feed the conflict guard (unit audit).
            for key in ("unit", "units", "unit_of_measure"):
                u_val = entry.get(key)
                if isinstance(u_val, str) and u_val.strip():
                    has_unit_field = True
                    unit_field = _canonical_unit(u_val)
                    break

        has_conclusion = bool(_CONCLUSION_RE.search(combined_text))
        if not has_conclusion and isinstance(entry, dict):
            for k, v in entry.items():
                if str(k).lower() in _CONCLUSION_BOOL_KEYS and isinstance(v, bool):
                    has_conclusion = True
                    break

        indexed.append({
            "location": location,
            "name": name,
            "entry": entry,
            "tokens": tokens,
            "salient": salient,
            "numbers": numbers,
            "has_unit_field": has_unit_field,
            "unit_field": unit_field,
            "anchors": _extract_numeric_anchors(combined_text),
            "quantities": _entry_quantities(entry, combined_text,
                                            unit_field),
            "has_conclusion": has_conclusion,
        })
    return indexed


def _entry_hits_constraint_anchor(
    c_anchors: list[tuple[float, str | None]],
    c_salient: set[str],
    entry_info: dict[str, Any],
) -> bool:
    """Returns True if a ledger entry hits a constraint's numeric anchor or
    salient-word overlap (>= 2 words and >= 40% of constraint salient words).

    Unit audit rules: an anchor is hit by an equivalent quantity in any
    unit of the same dimension (500 mm == 0.5 m); the same raw number
    in a different, non-equivalent unit (5 cm vs 5 mm, 10 psf vs
    10 kip, 5 mW vs 5 MW) is a conflict that also blocks the
    salient-word fallback for that entry.
    """
    e_nums: list[float] = entry_info["numbers"]
    e_tokens: set[str] = entry_info["tokens"]
    e_salient: set[str] = entry_info["salient"]
    quantities: list[tuple[float, str]] = entry_info.get("quantities", [])
    overlap = len(c_salient & e_salient)

    unit_anchors = [(v, u) for v, u in c_anchors if u is not None]
    bare_anchors = [(v, u) for v, u in c_anchors if u is None]

    def _equivalent_hit(val, unit):
        return any(_quantities_equivalent(val, unit, qv, qu)
                   for qv, qu in quantities)

    def _conflict(val, unit):
        # Same raw number, different unit, not the same amount.
        if any(qu != unit
               and math.isclose(val, qv, rel_tol=1e-6, abs_tol=1e-9)
               and not _quantities_equivalent(val, unit, qv, qu)
               for qv, qu in quantities):
            return True
        unit_field = entry_info.get("unit_field")
        return bool(
            unit_field and unit_field != unit
            and any(math.isclose(val, n, rel_tol=1e-6, abs_tol=1e-9)
                    for n in e_nums)
            and not _equivalent_hit(val, unit))

    def _anchor_hit(val, unit):
        if unit is None:
            return (any(math.isclose(val, n, rel_tol=1e-6, abs_tol=1e-9)
                        for n in e_nums) and overlap >= 1)
        if _equivalent_hit(val, unit):
            return True
        if _conflict(val, unit):
            return False
        # Number present, unit stated as the entry's unit field or as a
        # token, but no paired quantity was extracted.
        if any(math.isclose(val, n, rel_tol=1e-6, abs_tol=1e-9)
               for n in e_nums):
            if entry_info.get("unit_field") == unit:
                return True
            if unit.lower() in e_tokens:
                return True
            return not entry_info["has_unit_field"] and overlap >= 1
        return False

    if unit_anchors:
        if all(_anchor_hit(v, u) for v, u in unit_anchors):
            return True
        # A unit conflict on any anchor blocks salient-word cover:
        # "clearance 5 cm between cable trays" does not cover a
        # "minimum clearance 5 mm between cable trays" constraint.
        if any(_conflict(v, u) and not _equivalent_hit(v, u)
               for v, u in unit_anchors):
            return False
    elif bare_anchors and any(_anchor_hit(v, u) for v, u in bare_anchors):
        return True

    # Salient-word overlap match
    if c_salient and overlap >= 2 and (overlap / len(c_salient)) >= 0.4:
        return True

    return False


# ---------------------------------------------------------------------------
# Check 1: Branch / terminal coverage
# ---------------------------------------------------------------------------

def _resolve_noun_pair(w1: str, w2: str | None, *, require_generic: bool = False) -> str | None:
    """Resolves a 1- or 2-word noun phrase to a canonical singular noun."""
    s1 = _singularize(w1)
    s2 = _singularize(w2) if w2 else None

    if s1 in _STOPWORDS:
        return None

    # Prefer second word when it is a generic terminal noun preceded by a
    # modifier (e.g. "supply headers", "branch lines", "cooling loops").
    if s2 and s2 not in _STOPWORDS and s2 in GENERIC_TERMINAL_NOUNS:
        if s1 in _MODIFIER_WORDS or s1 not in GENERIC_TERMINAL_NOUNS:
            return s2

    if s1 in GENERIC_TERMINAL_NOUNS:
        return s1

    if require_generic:
        return None

    if s1 in _NON_TERMINAL_WORDS or len(s1) < 2 or s1.isdigit():
        return None
    return s1


# A count stated as a cap ("Laydown area limit 16 units", "maximum of
# 8 branch lines", "16 units maximum") is an upper bound, not a
# connection-coverage obligation: the honest connected count may be
# below the cap forever, so treating the cap as the required count
# makes DG_TERMINAL_COVERAGE_SHORTFALL unfixable (ple-batch-1226b T15:
# limit 16 units vs measured 8, repair 1->1). The cap itself is still
# policed by hard-compliance evidence, not by terminal coverage.
_LIMIT_WORDS: frozenset[str] = frozenset({
    "limit", "limits", "limited", "maximum", "max", "cap", "capped",
    "ceiling", "exceed", "exceeds", "exceeding",
})
_LIMIT_PHRASES: tuple[str, ...] = (
    "at most", "no more than", "not more than", "up to", "not exceed",
    "shall not exceed", "must not exceed",
)


def _count_is_cap(text: str, start: int, end: int) -> bool:
    """True when the ``N <noun>`` match at [start, end) is stated as a cap.

    Only limit wording close to the count counts: within the four words
    before the number or the two words after the noun phrase, inside the
    same clause, so an unrelated limit elsewhere in the sentence does
    not suppress a real coverage requirement.
    """
    clause_start = max(
        text.rfind(sep, 0, start) for sep in (";", ".", "\n")
    ) + 1
    before = text[clause_start:start].lower()
    after_end = len(text)
    for sep in (";", ".", "\n"):
        pos = text.find(sep, end)
        if pos != -1:
            after_end = min(after_end, pos)
    after = text[end:after_end].lower()
    before_words = re.findall(r"[a-z]+", before)[-4:]
    after_words = re.findall(r"[a-z]+", after)[:2]
    if _LIMIT_WORDS & set(before_words + after_words):
        return True
    window = " ".join(before_words) + " " + " ".join(after_words)
    return any(phrase in window for phrase in _LIMIT_PHRASES)


def extract_terminal_requirements(plan: Any) -> dict[str, dict[str, Any]]:
    """Derives required terminal types and expected counts from plan text.

    Inspects ``constraints``, ``objective``, ``deliverables.verification``,
    and ``verification_plan`` for phrases such as ``all N X``,
    ``N rows/headers/branches``, and ``each/every/per X``.

    Returns:
        Mapping ``{terminal_type: {"expected_count": int | None,
        "sources": list[str]}}``.
    """
    texts = _collect_plan_texts(plan)
    requirements: dict[str, dict[str, Any]] = {}

    def _record(term: str, count: int | None, location: str) -> None:
        entry = requirements.setdefault(
            term, {"expected_count": None, "sources": []}
        )
        if count is not None and count > 0:
            prev = entry["expected_count"]
            if prev is None or count > prev:
                entry["expected_count"] = count
        if location not in entry["sources"]:
            entry["sources"].append(location)

    for location, text in texts:
        # 1) "all N [modifier] <noun>"
        for match in _ALL_N_RE.finditer(text):
            count = int(match.group(1))
            if count <= 0 or _count_is_cap(text, match.start(), match.end()):
                continue
            noun = _resolve_noun_pair(match.group(2), match.group(3), require_generic=False)
            if noun:
                _record(noun, count, location)

        # 2) "N [modifier] <generic_noun>"
        for match in _N_GENERIC_RE.finditer(text):
            count = int(match.group(1))
            if count <= 0 or _count_is_cap(text, match.start(), match.end()):
                continue
            noun = _singularize(match.group(3))
            if noun in GENERIC_TERMINAL_NOUNS:
                _record(noun, count, location)

        # 3) "each / every / per [modifier] <noun>"
        cleaned = _PER_UNIT_MEASURE_RE.sub("", text)
        has_conn_context = bool(_CONNECTION_CONTEXT_RE.search(cleaned))
        for match in _EACH_PER_RE.finditer(cleaned):
            w1, w2 = match.group(1), match.group(2)
            noun = _resolve_noun_pair(w1, w2, require_generic=not has_conn_context)
            if noun:
                _record(noun, None, location)

    # Secondary pass: if a terminal type was discovered without a count (e.g.
    # via "each <X>"), look for an explicit "<N> <X>(s|es)" count in plan text.
    for term, info in requirements.items():
        if info["expected_count"] is not None:
            continue
        plural_pat = rf"\b(\d+)\s+{re.escape(term)}(?:e?s)?\b"
        term_re = re.compile(plural_pat, re.IGNORECASE)
        for location, text in texts:
            for match in term_re.finditer(text):
                count = int(match.group(1))
                if count > 0 and not _count_is_cap(
                    text, match.start(), match.end()
                ):
                    prev = info["expected_count"]
                    if prev is None or count > prev:
                        info["expected_count"] = count
                    if location not in info["sources"]:
                        info["sources"].append(location)

    return requirements


def _is_count_unit(unit: Any, term: str) -> bool:
    if unit is None:
        return True
    if not isinstance(unit, str):
        return False
    u = unit.strip().lower()
    if u == "":
        return True
    if _singularize(u) == term or _term_token_seq(u) == _term_token_seq(term):
        return True
    return u not in _NON_COUNT_UNITS


def _extract_terminal_evidence_from_dict(
    data: dict[str, Any],
    term: str,
    entry_matches_term: bool,
    entry_has_conn: bool,
    location: str,
) -> list[tuple[float, float | None, str]]:
    """Extracts ``(connected_count, denominator_or_none, location)`` tuples."""
    evidence: list[tuple[float, float | None, str]] = []
    unit = data.get("unit")

    # 1) Explicit connected / denominator keys on the dict itself
    direct_conn: float | None = None
    direct_denom: float | None = None
    for key, val in data.items():
        k_low = str(key).lower()
        k_tokens = _singular_tokens(k_low)
        num = _parse_number(val)
        if num is None:
            continue
        if k_low in _CONNECTED_FIELD_KEYS:
            if entry_matches_term or _text_matches_term(str(key), term):
                direct_conn = float(num)
        elif k_low in _DENOM_FIELD_KEYS:
            if entry_matches_term or _text_matches_term(str(key), term):
                direct_denom = float(num)
        elif _text_matches_term(str(key), term) and (k_tokens & _CONNECTION_EVIDENCE_TOKENS):
            if "total" in k_tokens or "expected" in k_tokens or "required" in k_tokens:
                if direct_denom is None:
                    direct_denom = float(num)
            else:
                evidence.append((float(num), None, f"{location}.{key}"))

    if direct_conn is not None:
        evidence.append((direct_conn, direct_denom, location))

    # Attach sibling denominator if we found a term-specific connected key
    if direct_denom is not None and evidence:
        evidence = [
            (c, direct_denom if d is None else d, loc)
            for c, d, loc in evidence
        ]

    # 2) Generic value/count field when the entry itself matches term + conn
    if not evidence and entry_matches_term and entry_has_conn and _is_count_unit(unit, term):
        for key in _VALUE_FIELD_KEYS:
            if key in data:
                num = _parse_number(data[key])
                if num is not None:
                    evidence.append((float(num), direct_denom, f"{location}.{key}"))
                    break

    # 3) Ratio strings ("a/b") on string fields when entry matches term
    if entry_matches_term:
        for key, val in data.items():
            if isinstance(val, str):
                ratios = _parse_ratios(val)
                if ratios and (
                    entry_has_conn
                    or bool(_singular_tokens(str(key)) & _CONNECTION_EVIDENCE_TOKENS)
                    or bool(_CONNECTION_CONTEXT_RE.search(val))
                    or _text_matches_term(val, term)
                ):
                    for num, den in ratios:
                        evidence.append((float(num), float(den), f"{location}.{key}"))

    # 4) Recurse into nested calculation/result dicts (e.g. output/outputs/results/metrics)
    for subkey in ("output", "outputs", "results", "metrics", "coverage", "summary"):
        subval = data.get(subkey)
        if isinstance(subval, dict):
            sub_tokens = _singular_tokens(" ".join(str(k) for k in subval.keys()))
            sub_matches = entry_matches_term or any(
                _text_matches_term(str(k), term) for k in subval.keys()
            )
            sub_conn = entry_has_conn or bool(sub_tokens & _CONNECTION_EVIDENCE_TOKENS)
            evidence.extend(
                _extract_terminal_evidence_from_dict(
                    subval,
                    term,
                    sub_matches,
                    sub_conn,
                    f"{location}.{subkey}",
                )
            )

    return evidence


def _find_terminal_evidence(
    ledger: Any, term: str
) -> list[tuple[float, float | None, str]]:
    """Searches ledger parameters, register, and calculations for evidence."""
    evidence: list[tuple[float, float | None, str]] = []
    for location, name, entry in _iter_ledger_entries(ledger):
        name_tokens = _singular_tokens(name)
        all_strings = _flatten_strings(entry)
        text_tokens = set(name_tokens)
        for _, text in all_strings:
            text_tokens.update(_singular_tokens(text))

        entry_matches_term = (
            _text_matches_term(name, term)
            or any(_text_matches_term(text, term) for _, text in all_strings)
            or any(_text_matches_term(path, term) for path, _ in all_strings)
        )
        entry_has_conn = bool(text_tokens & _CONNECTION_EVIDENCE_TOKENS)

        if isinstance(entry, dict):
            evidence.extend(
                _extract_terminal_evidence_from_dict(
                    entry, term, entry_matches_term, entry_has_conn, location
                )
            )
        elif isinstance(entry, str) and entry_matches_term:
            for num, den in _parse_ratios(entry):
                evidence.append((float(num), float(den), location))
        elif _is_number(entry) and entry_matches_term and entry_has_conn:
            evidence.append((float(entry), None, location))
    return evidence


def _fmt_num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def check_branch_terminal_coverage(plan: Any, ledger: Any) -> list[dict[str, str]]:
    """Checks that every branch/terminal type required by the plan has
    numeric connection evidence in the ledger.

    Args:
        plan: A :class:`TaskPlan` or equivalent plan dict.
        ledger: The engineering ledger dict (``parameters``, ``register``,
            ``calculations``).

    Returns:
        List of issue dicts (``DG_TERMINAL_COVERAGE_MISSING`` or
        ``DG_TERMINAL_COVERAGE_SHORTFALL``).
    """
    requirements = extract_terminal_requirements(plan)
    if not requirements:
        return []

    issues: list[dict[str, str]] = []
    for term in sorted(requirements):
        req = requirements[term]
        expected: int | None = req["expected_count"]
        sources = ", ".join(req["sources"])
        evidence = _find_terminal_evidence(ledger, term)

        if not evidence:
            if expected is not None:
                msg = (
                    f"terminal type {term!r} requires {expected} connected "
                    f"(from {sources}), but ledger has 0 numeric connection "
                    f"records (0/{expected})"
                )
            else:
                msg = (
                    f"terminal type {term!r} requires per-item connection "
                    f"coverage (from {sources}), but ledger has 0 numeric "
                    f"connection records"
                )
            issues.append(_issue("error", "DG_TERMINAL_COVERAGE_MISSING", msg, "ledger"))
            continue

        # Conservative (worst-case) evaluation across all evidence records so a
        # high/optimistic record never masks a shortfall, and require explicit
        # denominator evidence (a/b with a >= b > 0) before allowing sign-off.
        zero_records = [item for item in evidence if item[0] <= 0]
        incomplete_ratios = [
            item for item in evidence
            if item[1] is not None and (item[1] <= 0 or item[0] < item[1])
        ]
        below_expected = (
            [item for item in evidence if item[0] < expected]
            if expected is not None
            else []
        )
        valid_denom_records = [
            item for item in evidence
            if item[1] is not None and item[1] > 0
        ]

        if zero_records:
            conn, denom, loc = zero_records[0]
            ratio_note = (
                f" ({_fmt_num(conn)}/{_fmt_num(denom)})"
                if denom is not None
                else ""
            )
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} connected count is {_fmt_num(conn)}"
                f"{ratio_note} (zero/non-positive coverage, from {sources})",
                loc,
            ))
        elif incomplete_ratios:
            # Pick the most conservative shortfall (lowest ratio / lowest conn).
            conn, denom, loc = min(
                incomplete_ratios,
                key=lambda item: (item[0] / item[1] if item[1] and item[1] > 0 else -1.0, item[0]),
            )
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} coverage "
                f"{_fmt_num(conn)}/{_fmt_num(denom)} is incomplete "
                f"(conservative check, from {sources})",
                loc,
            ))
        elif below_expected:
            conn, denom, loc = min(below_expected, key=lambda item: item[0])
            ratio_note = (
                f" ({_fmt_num(conn)}/{_fmt_num(denom)})"
                if denom is not None
                else ""
            )
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} connected count {_fmt_num(conn)}"
                f"{ratio_note} is below plan requirement {expected} "
                f"(conservative check, from {sources})",
                loc,
            ))
        elif not valid_denom_records:
            conn, _, loc = min(evidence, key=lambda item: item[0])
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_NO_DENOMINATOR",
                f"terminal type {term!r} reports bare count {_fmt_num(conn)} "
                f"without a denominator (a/b with a=b required to prove full "
                f"coverage, from {sources})",
                loc,
            ))

    return issues


# ---------------------------------------------------------------------------
# Check 2: Collision / clearance self-check
# ---------------------------------------------------------------------------

def has_routing_language(plan: Any) -> list[str]:
    """Returns deduplicated routing/collision keywords found in plan text."""
    matched: list[str] = []
    seen: set[str] = set()
    for _, text in _collect_plan_texts(plan):
        for match in _ROUTING_COLLISION_RE.finditer(text):
            word = match.group(1).lower()
            if word not in seen:
                seen.add(word)
                matched.append(word)
    return matched


def _extract_collision_and_clearance(
    ledger: Any,
) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
    """Extracts numeric collision counts and minimum clearance records."""
    collision_counts: list[tuple[float, str]] = []
    clearances: list[tuple[float, str]] = []
    seen_collisions: set[tuple[str, float]] = set()
    seen_clearances: set[tuple[str, float]] = set()

    def _add_collision(val: float, loc: str) -> None:
        key = (loc, val)
        if key not in seen_collisions:
            seen_collisions.add(key)
            collision_counts.append((val, loc))

    def _add_clearance(val: float, loc: str) -> None:
        key = (loc, val)
        if key not in seen_clearances:
            seen_clearances.add(key)
            clearances.append((val, loc))

    def _scan_dict(data: dict[str, Any], parent_tokens: set[str], loc: str) -> None:
        # 1) Inspect key/value pairs directly
        for key, val in data.items():
            k_str = str(key)
            k_tokens = _singular_tokens(k_str)
            sub_loc = f"{loc}.{k_str}"

            if isinstance(val, dict):
                _scan_dict(val, parent_tokens | k_tokens, sub_loc)
                continue

            num = _parse_number(val)
            if num is not None:
                is_coll_key = bool(k_tokens & _COLLISION_TOKENS)
                is_clear_key = bool(k_tokens & _CLEARANCE_TOKENS)
                is_val_key = k_str.lower() in _VALUE_FIELD_KEYS

                if is_coll_key or (is_val_key and bool(parent_tokens & _COLLISION_TOKENS)):
                    _add_collision(float(num), sub_loc)
                if is_clear_key or (is_val_key and bool(parent_tokens & _CLEARANCE_TOKENS)):
                    _add_clearance(float(num), sub_loc)
            elif isinstance(val, str):
                for pat in _TEXT_COLLISION_PATTERNS:
                    for match in pat.finditer(val):
                        _add_collision(float(match.group(1)), sub_loc)
                for pat in _TEXT_CLEARANCE_PATTERNS:
                    for match in pat.finditer(val):
                        _add_clearance(float(match.group(1)), sub_loc)

    for location, name, entry in _iter_ledger_entries(ledger):
        name_tokens = _singular_tokens(name)
        if isinstance(entry, dict):
            # Include entry title/check/key text in parent_tokens so a
            # register row like {"key": "clash_check", "value": 0} is caught.
            extra_tokens = set(name_tokens)
            for meta_key in ("key", "id", "name", "title", "check", "metric"):
                meta_val = entry.get(meta_key)
                if isinstance(meta_val, str):
                    extra_tokens.update(_singular_tokens(meta_val))
            _scan_dict(entry, extra_tokens, location)
        elif _is_number(entry):
            if name_tokens & _COLLISION_TOKENS:
                _add_collision(float(entry), location)
            if name_tokens & _CLEARANCE_TOKENS:
                _add_clearance(float(entry), location)
        elif isinstance(entry, str):
            for pat in _TEXT_COLLISION_PATTERNS:
                for match in pat.finditer(entry):
                    _add_collision(float(match.group(1)), location)
            for pat in _TEXT_CLEARANCE_PATTERNS:
                for match in pat.finditer(entry):
                    _add_clearance(float(match.group(1)), location)

    return collision_counts, clearances


def check_collision_self_check(plan: Any, ledger: Any) -> list[dict[str, str]]:
    """Checks routing/collision/clearance self-verification in the ledger.

    When plan text contains routing, collision, clash, clearance, or
    keep-out language, the ledger must record at least one numeric
    ``collision count`` or ``minimum clearance`` value, and any
    ``collision count > 0`` (or negative clearance) is an error.
    When there is no routing language and no populated ledger, the gate
    remains inactive.
    """
    keywords = has_routing_language(plan)
    total_entries, _, _, _ = _count_ledger_entries(ledger)

    if not keywords and total_entries == 0:
        return []

    collision_counts, clearances = _extract_collision_and_clearance(ledger)
    issues: list[dict[str, str]] = []

    if keywords and not collision_counts and not clearances:
        kw_list = ", ".join(keywords)
        issues.append(_issue(
            "error",
            "DG_COLLISION_CHECK_MISSING",
            f"plan mentions routing/clearance ({kw_list}) but ledger has no "
            f"numeric collision count or minimum clearance record",
            "ledger",
        ))
        return issues

    for count, loc in collision_counts:
        if count > 0:
            issues.append(_issue(
                "error",
                "DG_COLLISION_NONZERO",
                f"collision count is {_fmt_num(count)} (> 0); all collisions "
                f"must be resolved before delivery",
                loc,
            ))

    for clearance, loc in clearances:
        if clearance < 0:
            issues.append(_issue(
                "error",
                "DG_CLEARANCE_NEGATIVE",
                f"minimum clearance is {_fmt_num(clearance)} (< 0), "
                f"indicating a physical overlap/clash",
                loc,
            ))

    return issues



def uncovered_register_constraints(plan: Any, ledger: Any) -> list[tuple[int, str]]:
    """Plan constraints with no matching register row (2026-12-18 fix 1).

    Text-matches each plan constraint against register rows only (same
    numeric-anchor / salient-word logic as ledger recall) and returns
    the difference as ``(index, verbatim_text)`` pairs. Repair prompts
    list these verbatim so the worker adds one row per listed
    constraint instead of hunting the gap from a bare count difference
    (the non-convergence root cause on T25 17/57, T29 25/28).
    """
    constraints = _extract_constraints(plan)
    if not constraints:
        return []
    register_index = [
        e for e in _build_ledger_index(ledger)
        if str(e.get("location", "")).startswith("register")
    ]
    uncovered: list[tuple[int, str]] = []
    for idx, c_text in constraints:
        c_anchors = _extract_numeric_anchors(c_text)
        c_salient = _distinctive_salient(constraints, _salient_words(c_text))
        if not any(
            _entry_hits_constraint_anchor(c_anchors, c_salient, e_info)
            for e_info in register_index
        ):
            uncovered.append((idx, c_text))
    return uncovered


def _format_uncovered_constraints(plan: Any, ledger: Any) -> str:
    """Verbatim uncovered-constraint list for repair prompts.

    Falls back to listing every plan constraint verbatim when text
    matching finds no gap (e.g. rows merged several constraints into
    one row, so the count is short but every constraint text-matches
    some row) -- the worker still gets the full checklist to split
    merged rows against, never just a count difference.
    """
    constraints = _extract_constraints(plan)
    if not constraints:
        return ""
    uncovered = uncovered_register_constraints(plan, ledger)
    if uncovered:
        lines = [
            "Uncovered constraints (add ONE register row for EACH of "
            "these, in the ledger AND the constraint_register file; "
            "quote the constraint text in the row):"
        ]
        lines.extend(f"  [C{idx + 1}] {text}" for idx, text in uncovered)
        return "\n".join(lines)
    lines = [
        "Text matching could not identify which constraints lack a "
        "register row (rows may merge several constraints). Check EACH "
        "plan constraint below verbatim and add/split rows so every "
        "one has its own register row:"
    ]
    lines.extend(f"  [C{idx + 1}] {text}" for idx, text in constraints)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Check 3: Ledger completeness
# ---------------------------------------------------------------------------

def check_ledger_completeness(plan: Any, ledger: Any) -> list[dict[str, str]]:
    """Checks that ledger entry count scales with plan constraint count.

    Empirical rationale:
        探针实测约束重题强模型台账 31 条、弱模型 15 条，门槛取保守中间值：
        - ``constraints >= 10``: ``parameters + register + calculations``
          must be ``>= len(constraints)``; below reports ``error``.
        - ``5 <= constraints <= 9``: below ``len(constraints)`` reports
          ``warning``.
        - ``constraints < 5``: inactive (returns ``[]``).
    """
    raw_constraints = _get_field(plan, "constraints", None) or []
    constraints = [
        c for c in raw_constraints
        if isinstance(c, str) and c.strip()
    ] if isinstance(raw_constraints, list) else []

    n_constraints = len(constraints)
    if n_constraints < LEDGER_WARNING_CONSTRAINT_THRESHOLD:
        return []

    total, n_params, n_reg, n_calc = _count_ledger_entries(ledger)
    # 2026-12-17: completed tasks shipped constraint_register files with
    # far fewer rows than constraints (T25 17/57, T29 25/28) while the
    # params+register+calc total passed. Register rows alone must cover
    # constraints: one register row per constraint.
    if n_reg < n_constraints:
        sev = ("error" if n_constraints >= LEDGER_ERROR_CONSTRAINT_THRESHOLD
               else "warning")
        gap_list = _format_uncovered_constraints(plan, ledger)
        return [_issue(
            sev,
            "DG_REGISTER_ROWS_SHORT",
            f"register has {n_reg} rows for {n_constraints} plan "
            f"constraints; add one register row per constraint (and the "
            f"same rows in the constraint_register deliverable file), "
            f"missing {n_constraints - n_reg} row(s)"
            + (f"\n{gap_list}" if gap_list else ""),
            "ledger.register",
        )]
    if total >= n_constraints:
        return []

    breakdown = (
        f"parameters={n_params}, register={n_reg}, calculations={n_calc}"
    )
    if n_constraints >= LEDGER_ERROR_CONSTRAINT_THRESHOLD:
        return [_issue(
            "error",
            "DG_LEDGER_INCOMPLETE",
            f"ledger has {total} entries ({breakdown}) for {n_constraints} "
            f"plan constraints (minimum required: {n_constraints})",
            "ledger",
        )]

    return [_issue(
        "warning",
        "DG_LEDGER_SPARSE",
        f"ledger has {total} entries ({breakdown}) for {n_constraints} "
        f"plan constraints (recommended minimum: {n_constraints})",
        "ledger",
    )]


# ---------------------------------------------------------------------------
# Check 4: Ledger constraint recall
# ---------------------------------------------------------------------------

def _distinctive_salient(constraints, salient):
    """Drop salient words shared by >half the constraints (fix6 review).

    Generic family words (circuit/voltage/drop in every T09 constraint)
    must not let one register row cover every sibling constraint.
    """
    if len(constraints) < 5:
        return salient
    df = {}
    for _, text in constraints:
        for w in _salient_words(text):
            df[w] = df.get(w, 0) + 1
    generic = {w for w, n in df.items() if n * 2 > len(constraints)}
    return salient - generic


def check_ledger_recall(plan: Any, ledger: Any) -> list[dict[str, str]]:
    """Reconciles each plan constraint against ledger entries.

    A constraint is considered covered when any ledger entry
    (``parameters``, ``register``, or ``calculations``) hits one of its
    numeric anchors (with adjacent unit awareness) OR overlaps at least 2
    salient words covering at least 40% of the constraint's salient words.

    Activates when ``len(constraints) >= 5``:
    - recall < 0.8 -> ``error`` (``DG_LEDGER_RECALL_LOW``)
    - 0.8 <= recall < 1.0 -> ``warning`` (``DG_LEDGER_RECALL_LOW``)
    """
    constraints = _extract_constraints(plan)
    total = len(constraints)
    if total < LEDGER_RECALL_MIN_CONSTRAINTS:
        return []

    ledger_index = _build_ledger_index(ledger)
    covered = 0
    uncovered: list[tuple[int, str]] = []

    for c_idx, c_text in constraints:
        c_anchors = _extract_numeric_anchors(c_text)
        c_salient = _distinctive_salient(constraints, _salient_words(c_text))
        if any(
            _entry_hits_constraint_anchor(c_anchors, c_salient, e_info)
            for e_info in ledger_index
        ):
            covered += 1
        else:
            uncovered.append((c_idx, c_text))

    recall = covered / total
    if recall >= 1.0:
        return []

    severity = "error" if recall < LEDGER_RECALL_ERROR_THRESHOLD else "warning"
    # 2026-12-18 fix 1: list EVERY uncovered constraint verbatim (no
    # 10-item cap, no truncation) so repair rounds can close the gap
    # item by item instead of rediscovering it each round.
    uncovered_str = "; ".join(
        f"[C{idx + 1}] {text}" for idx, text in uncovered
    )

    msg = (
        f"ledger constraint recall is {covered}/{total}={recall:.2f} "
        f"(uncovered constraints: {uncovered_str})"
    )
    return [_issue(severity, "DG_LEDGER_RECALL_LOW", msg, "ledger")]


# ---------------------------------------------------------------------------
# Check 5: Hard compliance numeric evidence
# ---------------------------------------------------------------------------

def check_hard_compliance_evidence(plan: Any, ledger: Any) -> list[dict[str, str]]:
    """Checks that every hard-limit plan constraint has a ledger entry with
    anchor match, numeric value, and compliance conclusion.

    A hard-limit constraint contains both a limit expression (e.g. ``<=``,
    ``>=``, ``<``, ``>``, ``max``/``min``, ``maximum``/``minimum``,
    ``not exceed``, ``at least``/``at most``, ``limit``, ``shall not``)
    and at least one numeric value. Inactive when no such constraints exist.
    """
    constraints = _extract_constraints(plan)
    hard_constraints: list[tuple[int, str, list[tuple[float, str | None]], set[str]]] = []

    for idx, c_text in constraints:
        if not _HARD_LIMIT_EXPR_RE.search(c_text):
            continue
        c_anchors = _extract_numeric_anchors(c_text)
        if not c_anchors:
            continue
        hard_constraints.append((
            idx, c_text, c_anchors,
            _distinctive_salient(constraints, _salient_words(c_text))))

    if not hard_constraints:
        return []

    ledger_index = _build_ledger_index(ledger)
    issues: list[dict[str, str]] = []

    for idx, c_text, c_anchors, c_salient in hard_constraints:
        matched_entries = [
            e_info for e_info in ledger_index
            if _entry_hits_constraint_anchor(c_anchors, c_salient, e_info)
        ]

        if any(e["numbers"] and e["has_conclusion"] for e in matched_entries):
            continue

        if not matched_entries:
            missing_reason = "无对应条目"
        else:
            has_num = any(bool(e["numbers"]) for e in matched_entries)
            has_conc = any(bool(e["has_conclusion"]) for e in matched_entries)
            missing_parts: list[str] = []
            if not has_num:
                missing_parts.append("无数值")
            if not has_conc:
                missing_parts.append("无结论")
            if not missing_parts:
                missing_reason = "数值与结论未在同一台账条目中同时提供"
            else:
                missing_reason = "、".join(missing_parts)

        issues.append(_issue(
            "error",
            "DG_HARD_COMPLIANCE_NO_EVIDENCE",
            f"hard-limit constraint lacks full ledger evidence "
            f"({missing_reason}): {c_text}",
            f"plan.constraints[{idx}]",
        ))

    return issues


# ---------------------------------------------------------------------------
# Check 6: Deliverable landing
# ---------------------------------------------------------------------------

def _has_mcp_remote_landing(
    path: str, mcp_write_log: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """Returns the matching successful MCP write record for ``path``, if any."""
    if not mcp_write_log or not path:
        return None
    norm_path = path.replace("\\", "/")
    basename = os.path.basename(norm_path).lower()
    if not basename:
        return None

    for rec in mcp_write_log:
        if not isinstance(rec, dict) or not bool(rec.get("ok")):
            continue
        target = str(rec.get("target") or "").replace("\\", "/").lower()
        if basename in target:
            return rec
    return None



# ---------------------------------------------------------------------------
# Format recognition, section inspection, and cost consistency helpers
# ---------------------------------------------------------------------------

_TEXT_SECTION_EXTS: frozenset[str] = frozenset({
    ".md", ".markdown", ".txt", ".rst", ".csv", ".tsv",
    ".html", ".htm", ".xml", ".yaml", ".yml", ".tex",
})
_COL_NORM_RE = re.compile(r"[\s\-_]+")
_CELL_REF_COL_RE = re.compile(r"^([A-Za-z]+)")
_COST_NUM_RE = re.compile(r"[-+]?\d+(?:,\d{3})*(?:\.\d+)?")

_SUBTOTAL_ROW_RE = re.compile(
    r"(?:\bsub[\s\-_]*total\b|小计|分计|部分合计)",
    re.IGNORECASE,
)
_GRAND_TOTAL_ROW_RE = re.compile(
    r"(?:\b(?:grand\s+total|overall\s+total|project\s+total|"
    r"total\s+(?:cost|capex|opex|budget|price|amount|bom(?:\s+cost)?|labor(?:\s+cost)?)|"
    r"total)\b|总计|合计|总造价|总成本|总费用|总投资)",
    re.IGNORECASE,
)
_COST_LINE_RE = re.compile(
    r"(?P<label>"
    r"(?:grand\s+total|overall\s+total|project\s+total|"
    r"total\s+(?:project\s+)?(?:capex|opex|bom(?:\s+cost)?|material(?:\s+cost)?|"
    r"labor(?:\s+cost)?|capital(?:\s+cost)?|operating(?:\s+cost)?|"
    r"cost|budget|price|amount)|"
    r"总成本|总造价|总费用|总投资|总计|合计)"
    r")\s*(?:[:=\|]|is|are)?\s*"
    r"(?:(?:US\$|USD|RMB|CNY|EUR|GBP|[$¥€£])\s*)?"
    r"(?P<num>[-+]?\d+(?:,\d{3})*(?:\.\d+)?)",
    re.IGNORECASE,
)


def _normalize_col_name(name: Any) -> str:
    """Normalizes a column header by case and whitespace/hyphen/underscore only."""
    if name is None:
        return ""
    return _COL_NORM_RE.sub("_", str(name).strip().lower()).strip("_")


def _normalize_section_text(text: str) -> str:
    return re.sub(r"[\s_\-:]+", " ", text.strip().lower())


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_xlsx_sheets(path: str) -> tuple[list[tuple[str, list[list[str]]]] | None, str | None]:
    """Reads an ``.xlsx`` workbook via stdlib ``zipfile`` + ``ElementTree``.

    Returns ``(sheets, error_reason)`` where ``sheets`` is a list of
    ``(sheet_name, rows)`` preserving workbook sheet order.
    """
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                return None, "missing xl/workbook.xml"

            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in names:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        parts = [
                            t.text or ""
                            for t in si.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ]
                        shared_strings.append("".join(parts))

            rel_map: dict[str, str] = {}
            rels_path = "xl/_rels/workbook.xml.rels"
            if rels_path in names:
                rels_root = ET.fromstring(zf.read(rels_path))
                for rel in rels_root.iter():
                    if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                        rid = rel.attrib.get("Id")
                        target = rel.attrib.get("Target")
                        if rid and target:
                            norm = target.lstrip("/")
                            if not norm.startswith("xl/"):
                                norm = "xl/" + norm
                            rel_map[rid] = norm

            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            sheet_entries: list[tuple[str, str]] = []
            for elem in wb_root.iter():
                if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                    sname = elem.attrib.get("name") or ""
                    rid = None
                    for k, v in elem.attrib.items():
                        if k.endswith("}id") or k == "r:id":
                            rid = v
                            break
                    target = rel_map.get(rid or "")
                    if target and target in names:
                        sheet_entries.append((sname, target))

            if not sheet_entries:
                return None, "no worksheets found in workbook"

            sheets: list[tuple[str, list[list[str]]]] = []
            for sname, target in sheet_entries:
                s_root = ET.fromstring(zf.read(target))
                rows: list[list[str]] = []
                for row_el in s_root.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    row_cells: dict[int, str] = {}
                    fallback_col = 0
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        ref = c_el.attrib.get("r") or ""
                        m_col = _CELL_REF_COL_RE.match(ref)
                        col_idx = _col_letters_to_index(m_col.group(1)) if m_col else fallback_col
                        fallback_col = col_idx + 1
                        ctype = c_el.attrib.get("t", "")
                        val_text = ""
                        if ctype == "s":
                            v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                try:
                                    val_text = shared_strings[int(v_el.text.strip())]
                                except (ValueError, IndexError):
                                    val_text = ""
                        elif ctype == "inlineStr":
                            val_text = "".join(
                                t.text or ""
                                for t in c_el.iter()
                                if t.tag.endswith("}t") or t.tag == "t"
                            )
                        else:
                            v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                val_text = v_el.text
                        row_cells[col_idx] = val_text
                    if row_cells:
                        width = max(row_cells) + 1
                        row_list = [row_cells.get(i, "") for i in range(width)]
                        if any(cell.strip() for cell in row_list):
                            rows.append(row_list)
                sheets.append((sname, rows))
            return sheets, None
    except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
        return None, f"unreadable xlsx ({exc})"


def _read_csv_rows(path: str) -> tuple[list[list[str]] | None, str | None]:
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            rows = [
                row for row in csv.reader(fh)
                if any(cell.strip() for cell in row)
            ]
        return rows, None
    except (OSError, UnicodeError, csv.Error) as exc:
        return None, f"unreadable csv ({exc})"


def _read_docx_text(path: str) -> tuple[str | None, str | None]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_targets = [
                n for n in zf.namelist()
                if n == "word/document.xml"
                or (n.startswith("word/header") and n.endswith(".xml"))
                or (n.startswith("word/footer") and n.endswith(".xml"))
            ]
            if not xml_targets:
                return None, "missing word/document.xml"
            chunks: list[str] = []
            for target in sorted(xml_targets):
                root = ET.fromstring(zf.read(target))
                for p in root.iter():
                    if p.tag.endswith("}p") or p.tag == "p":
                        p_text = "".join(
                            t.text or ""
                            for t in p.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        )
                        if p_text.strip():
                            chunks.append(p_text)
            return "\n".join(chunks), None
    except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
        return None, f"unreadable docx ({exc})"


def _read_pdf_text(path: str) -> tuple[str | None, str | None]:
    try:
        import pypdf  # type: ignore
    except ImportError:
        return None, "PDF text parser (pypdf) is not available"
    try:
        reader = pypdf.PdfReader(path)
        pages = [page.extract_text() or "" for page in reader.pages]
        combined = "\n".join(pages).strip()
        if not combined:
            return None, "PDF contains no extractable text layer"
        return combined, None
    except Exception as exc:  # pragma: no cover - defensive
        return None, f"unreadable pdf ({exc})"


def _extract_deliverable_text(
    path: str,
    xlsx_cache: dict[str, tuple[list[tuple[str, list[list[str]]]] | None, str | None]],
) -> tuple[str | None, str | None]:
    """Extracts searchable text from a deliverable file, or returns a reason why
    it cannot be verified."""
    ext = os.path.splitext(path)[1].lower()
    if ext in _TEXT_SECTION_EXTS:
        try:
            with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
                return fh.read(), None
        except OSError as exc:
            return None, f"unreadable text file ({exc})"
    if ext == ".json":
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
            parts: list[str] = []
            def _walk(obj: Any) -> None:
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        parts.append(str(k))
                        _walk(v)
                elif isinstance(obj, list):
                    for item in obj:
                        _walk(item)
                elif obj is not None:
                    parts.append(str(obj))
            _walk(data)
            return "\n".join(parts), None
        except (OSError, json.JSONDecodeError, UnicodeError) as exc:
            return None, f"unreadable json ({exc})"
    if ext == ".docx":
        return _read_docx_text(path)
    if ext == ".xlsx":
        if path not in xlsx_cache:
            xlsx_cache[path] = _read_xlsx_sheets(path)
        sheets, err = xlsx_cache[path]
        if err or sheets is None:
            return None, err or "unreadable xlsx"
        parts = []
        for sname, rows in sheets:
            parts.append(sname)
            for row in rows:
                parts.append(" ".join(c for c in row if c))
        return "\n".join(parts), None
    if ext == ".pdf":
        return _read_pdf_text(path)
    if ext == ".dxf":
        # ASCII DXF carries layer names and TEXT/MTEXT wording as plain
        # lines; without this the gate could only warn "unverifiable"
        # while the final check reported the sections missing.
        try:
            with open(path, "r", encoding="utf-8-sig",
                      errors="replace") as fh:
                return fh.read(), None
        except OSError as exc:
            return None, f"unreadable dxf ({exc})"
    return None, f"unsupported format {ext or '(no extension)'} for automated inspection"


def _match_plan_deliverable(plan: Any, path: str) -> Any:
    deliverables = _get_field(plan, "deliverables", None) or []
    if not isinstance(deliverables, list) or not path:
        return None
    norm_path = path.replace("\\", "/").lower()
    base = os.path.basename(norm_path)
    for item in deliverables:
        for key in ("path", "file", "filename", "name"):
            val = _get_field(item, key, None)
            if isinstance(val, str) and val.strip():
                cand = val.strip().replace("\\", "/").lower()
                if cand == norm_path or os.path.basename(cand) == base:
                    return item
    return None


def _collect_declared_list(state: dict[str, Any], plan_item: Any, keys: tuple[str, ...]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for source in (plan_item, state):
        if source is None:
            continue
        for key in keys:
            raw = _get_field(source, key, None)
            if isinstance(raw, list):
                for val in raw:
                    if isinstance(val, str) and val.strip():
                        s = val.strip()
                        if s not in seen:
                            seen.add(s)
                            result.append(s)
    return result


def _collect_declared_sheet(state: dict[str, Any], plan_item: Any) -> str | None:
    for source in (state, plan_item):
        if source is None:
            continue
        for key in ("sheet", "sheet_name"):
            val = _get_field(source, key, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _parse_cost_cell(raw: str) -> float | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Strip leading currency markers/codes
    cleaned = re.sub(r"^(?:US\$|USD|RMB|CNY|EUR|GBP|[$¥€£])\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace(",", "").strip()
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", cleaned):
        val = float(cleaned)
        return val if math.isfinite(val) else None
    return None


def _normalize_cost_basis(raw_label: str) -> str:
    norm = _normalize_col_name(raw_label)
    if any(k in norm for k in ("capex", "capital", "总投资", "资本")):
        return "total_capex"
    if any(k in norm for k in ("opex", "operating", "运营")):
        return "total_opex"
    if any(k in norm for k in ("bom", "material", "材料")):
        return "total_bom_cost"
    if any(k in norm for k in ("labor", "labour", "人工")):
        return "total_labor_cost"
    if norm in (
        "total", "grand_total", "overall_total", "project_total",
        "total_cost", "total_price", "total_amount", "total_budget",
        "project_cost", "总成本", "总造价", "总费用", "总计", "合计",
    ):
        return "total_cost"
    return norm or "total_cost"


def _select_cost_column(headers: list[str]) -> tuple[int | None, str]:
    """Selects the extended/total cost column index and its normalized basis."""
    norm_headers = [_normalize_col_name(h) for h in headers]
    # Tier 1: explicit line-total / extended cost columns
    tier1_keys = (
        "total_cost", "extended_cost", "line_total", "total_price",
        "total_amount", "subtotal", "amount", "合价", "总价", "金额",
    )
    for idx, nh in enumerate(norm_headers):
        if any(k == nh or nh.endswith("_" + k) or k in nh for k in tier1_keys):
            if "unit" not in nh and "单价" not in nh:
                return idx, _normalize_cost_basis(nh)
    # Tier 2: generic cost/price/total column (excluding unit_price/unit_cost)
    tier2_keys = ("cost", "price", "total", "造价", "成本", "费用")
    for idx, nh in enumerate(norm_headers):
        if any(k in nh for k in tier2_keys) and "unit" not in nh and "单价" not in nh:
            return idx, _normalize_cost_basis(nh)
    return None, "total_cost"


def _analyze_tabular_costs(
    rows: list[list[str]],
    loc: str,
) -> tuple[list[dict[str, str]], list[tuple[str, float, str]]]:
    """Checks subtotal/total consistency within a table and extracts totals.

    Subtotal / 小计 rows are excluded from line-item sums so they are never
    double-counted.
    """
    issues: list[dict[str, str]] = []
    totals: list[tuple[str, float, str]] = []
    if len(rows) < 2:
        return issues, totals

    # Locate the first row that looks like a header with a cost column (top 10 rows).
    header_idx: int | None = None
    cost_col: int | None = None
    col_basis = "total_cost"
    for r_idx, row in enumerate(rows[:10]):
        c_idx, basis = _select_cost_column(row)
        if c_idx is not None:
            header_idx = r_idx
            cost_col = c_idx
            col_basis = basis
            break
    if header_idx is None or cost_col is None:
        return issues, totals

    item_values: list[float] = []
    grand_totals: list[tuple[str, float, int]] = []
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if cost_col >= len(row):
            continue
        val = _parse_cost_cell(row[cost_col])
        if val is None:
            continue
        label_text = " ".join(
            cell.strip() for i, cell in enumerate(row)
            if i != cost_col and cell.strip()
        )
        if _SUBTOTAL_ROW_RE.search(label_text):
            # Subtotal / 小计 row: never add into line-item sum.
            continue
        if _GRAND_TOTAL_ROW_RE.search(label_text):
            basis = _normalize_cost_basis(label_text)
            if basis == "total_cost" and col_basis != "total_cost":
                basis = col_basis
            grand_totals.append((basis, val, offset))
            continue
        item_values.append(val)

    if grand_totals:
        # Use the last grand total row as the table's declared total.
        gt_basis, gt_val, gt_row = grand_totals[-1]
        if item_values:
            item_sum = sum(item_values)
            if not math.isclose(item_sum, gt_val, rel_tol=1e-3, abs_tol=0.05):
                issues.append(_issue(
                    "error",
                    "DG_COST_CONSISTENCY_GAP",
                    f"cost total mismatch in {loc!r} (row {gt_row}): sum of "
                    f"line items excluding subtotals is {item_sum:.2f}, but "
                    f"total row reports {gt_val:.2f}",
                    loc,
                ))
        totals.append((gt_basis, gt_val, loc))
    elif item_values:
        totals.append((col_basis, sum(item_values), loc))

    return issues, totals


def _extract_non_tabular_cost_totals(
    path: str,
    text: str | None,
) -> list[tuple[str, float, str]]:
    """Extracts labeled cost totals from JSON or text-based deliverables."""
    totals: list[tuple[str, float, str]] = []
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError, UnicodeError):
            return totals

        def _walk_json(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    k_str = str(k)
                    if _SUBTOTAL_ROW_RE.search(k_str):
                        continue
                    if _is_number(v) and _GRAND_TOTAL_ROW_RE.search(k_str):
                        totals.append((_normalize_cost_basis(k_str), float(v), path))
                    else:
                        _walk_json(v)
            elif isinstance(obj, list):
                for item in obj:
                    _walk_json(item)

        _walk_json(data)
        return totals

    if not text:
        return totals
    for line in text.splitlines():
        if _SUBTOTAL_ROW_RE.search(line):
            continue
        for match in _COST_LINE_RE.finditer(line):
            label = match.group("label")
            num_raw = match.group("num").replace(",", "")
            try:
                val = float(num_raw)
            except ValueError:
                continue
            if math.isfinite(val):
                totals.append((_normalize_cost_basis(label), val, path))
    return totals


def _check_deliverable_formats_and_costs(
    plan: Any,
    deliverable_states: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Inspects landed deliverables on disk for declared columns, required
    sections across formats, and within/cross-file cost consistency."""
    issues: list[dict[str, str]] = []
    xlsx_cache: dict[str, tuple[list[tuple[str, list[list[str]]]] | None, str | None]] = {}
    cross_file_totals: dict[str, list[tuple[str, float]]] = {}

    for state in deliverable_states:
        if not isinstance(state, dict):
            continue
        path = str(state.get("path") or "")
        exists = bool(state.get("exists", False))
        non_empty = bool(state.get("non_empty", False))
        if not path or not (exists and non_empty):
            continue

        plan_item = _match_plan_deliverable(plan, path)
        declared_cols = _collect_declared_list(
            state, plan_item, ("required_columns", "columns")
        )
        declared_sections = _collect_declared_list(
            state, plan_item, ("required_sections", "sections")
        )
        target_sheet = _collect_declared_sheet(state, plan_item)

        on_disk = os.path.isfile(path)
        if not on_disk:
            if declared_cols or declared_sections:
                issues.append(_issue(
                    "warning",
                    "DG_FORMAT_UNVERIFIABLE",
                    f"cannot verify declared format/sections for {path!r}: "
                    f"file is not accessible on local disk",
                    path,
                ))
            continue

        ext = os.path.splitext(path)[1].lower()
        file_totals: list[tuple[str, float, str]] = []

        # 1) Declared columns check (XLSX / CSV / unverifiable otherwise)
        if declared_cols:
            norm_required = [(_normalize_col_name(c), c) for c in declared_cols]
            if ext == ".xlsx":
                if path not in xlsx_cache:
                    xlsx_cache[path] = _read_xlsx_sheets(path)
                sheets, err = xlsx_cache[path]
                if err or sheets is None:
                    issues.append(_issue(
                        "warning",
                        "DG_FORMAT_UNVERIFIABLE",
                        f"cannot verify required columns in {path!r}: {err}",
                        path,
                    ))
                else:
                    sheet_names = [s[0] for s in sheets]
                    if target_sheet:
                        selected = [
                            s for s in sheets
                            if s[0] == target_sheet or s[0].lower() == target_sheet.lower()
                        ]
                        if not selected:
                            issues.append(_issue(
                                "error",
                                "DG_FORMAT_SHEET_MISSING",
                                f"deliverable {path!r} is missing declared sheet "
                                f"{target_sheet!r} (available sheets: {sheet_names})",
                                path,
                            ))
                        else:
                            sname, rows = selected[0]
                            best_row_num = 1
                            best_headers: list[str] = []
                            best_missing = [orig for _, orig in norm_required]
                            for r_idx, row in enumerate(rows[:10], start=1):
                                row_norm = {_normalize_col_name(c) for c in row if c.strip()}
                                missing = [orig for nc, orig in norm_required if nc not in row_norm]
                                if len(missing) < len(best_missing) or (r_idx == 1 and not best_headers):
                                    best_row_num = r_idx
                                    best_headers = [c.strip() for c in row if c.strip()]
                                    best_missing = missing
                                if not missing:
                                    break
                            if best_missing:
                                issues.append(_issue(
                                    "error",
                                    "DG_FORMAT_COLUMN_MISSING",
                                    f"xlsx {path!r} sheet {sname!r} (header row {best_row_num}) "
                                    f"is missing required columns: {', '.join(best_missing)} "
                                    f"(found headers: {best_headers})",
                                    f"{path}::{sname}",
                                ))
                    else:
                        matched_all = False
                        best_sheet = sheet_names[0] if sheet_names else ""
                        best_row_num = 1
                        best_headers = []
                        best_missing = [orig for _, orig in norm_required]
                        for sname, rows in sheets:
                            for r_idx, row in enumerate(rows[:10], start=1):
                                row_norm = {_normalize_col_name(c) for c in row if c.strip()}
                                missing = [orig for nc, orig in norm_required if nc not in row_norm]
                                if not missing:
                                    matched_all = True
                                    best_missing = []
                                    break
                                if len(missing) < len(best_missing) or (not best_headers and row):
                                    best_sheet = sname
                                    best_row_num = r_idx
                                    best_headers = [c.strip() for c in row if c.strip()]
                                    best_missing = missing
                            if matched_all:
                                break
                        if not matched_all:
                            issues.append(_issue(
                                "error",
                                "DG_FORMAT_COLUMN_MISSING",
                                f"xlsx {path!r} checked sheets {sheet_names} "
                                f"(best match: sheet {best_sheet!r} row {best_row_num}) "
                                f"is missing required columns: {', '.join(best_missing)} "
                                f"(found headers: {best_headers})",
                                f"{path}::{best_sheet}" if best_sheet else path,
                            ))
            elif ext == ".csv":
                rows, err = _read_csv_rows(path)
                if err or rows is None:
                    issues.append(_issue(
                        "warning",
                        "DG_FORMAT_UNVERIFIABLE",
                        f"cannot verify required columns in {path!r}: {err}",
                        path,
                    ))
                else:
                    header_row = rows[0] if rows else []
                    header_norm = {_normalize_col_name(c) for c in header_row if c.strip()}
                    missing = [orig for nc, orig in norm_required if nc not in header_norm]
                    if missing:
                        issues.append(_issue(
                            "error",
                            "DG_FORMAT_COLUMN_MISSING",
                            f"csv {path!r} header is missing required columns "
                            f"(exact match after case/underscore normalization, "
                            f"renaming not allowed): {', '.join(missing)} "
                            f"(found headers: {[c.strip() for c in header_row if c.strip()]})",
                            path,
                        ))
            else:
                issues.append(_issue(
                    "warning",
                    "DG_FORMAT_UNVERIFIABLE",
                    f"cannot verify required columns for {path!r}: "
                    f"format {ext or '(no extension)'} does not support tabular header inspection",
                    path,
                ))

        # 2) Declared required_sections check across formats
        extracted_text: str | None = None
        if declared_sections:
            raw_existing_missing = state.get("sections_missing") or []
            already_missing = {
                _normalize_section_text(str(s))
                for s in raw_existing_missing
                if isinstance(s, str) and s.strip()
            } if isinstance(raw_existing_missing, list) else set()
            extracted_text, text_err = _extract_deliverable_text(path, xlsx_cache)
            if text_err or extracted_text is None:
                issues.append(_issue(
                    "warning",
                    "DG_FORMAT_UNVERIFIABLE",
                    f"cannot verify required_sections in {path!r}: {text_err}",
                    path,
                ))
            else:
                norm_body = _normalize_section_text(extracted_text)
                missing_secs = [
                    sec for sec in declared_sections
                    if _normalize_section_text(sec) not in norm_body
                    and _normalize_section_text(sec) not in already_missing
                ]
                if missing_secs:
                    issues.append(_issue(
                        "error",
                        "DG_RUBRIC_SECTION_MISSING",
                        f"deliverable {path!r} is missing required rubric sections: "
                        f"{', '.join(missing_secs)}",
                        path,
                    ))

                # Memo/docx content-volume hard gate: catch title+one-sentence
                # hollow shells and heading-only stubs when rubric sections are declared.
                if ext in (".md", ".markdown", ".txt", ".docx"):
                    non_ws_total = sum(1 for ch in extracted_text if not ch.isspace())
                    min_total_chars = max(200, 40 * len(declared_sections))
                    if non_ws_total < min_total_chars:
                        issues.append(_issue(
                            "error",
                            "DG_DELIVERABLE_CONTENT_TOO_SHORT",
                            f"deliverable {path!r} content is too short "
                            f"({non_ws_total} non-whitespace chars; minimum "
                            f"{min_total_chars} required for {len(declared_sections)} "
                            f"declared rubric sections)",
                            path,
                        ))

                    min_section_chars = 20
                    present_secs = [
                        sec for sec in declared_sections
                        if _normalize_section_text(sec) in norm_body
                    ]
                    if present_secs:
                        text_lines = extracted_text.splitlines()
                        sec_line_hits: list[tuple[int, str]] = []
                        for idx_ln, ln in enumerate(text_lines):
                            norm_ln = _normalize_section_text(ln)
                            if not norm_ln:
                                continue
                            for sec in present_secs:
                                norm_sec = _normalize_section_text(sec)
                                if norm_sec and norm_sec in norm_ln:
                                    sec_line_hits.append((idx_ln, sec))
                                    break
                        # Measure body non-whitespace chars between consecutive section headings
                        sec_body_chars: dict[str, int] = {}
                        for hit_idx, (start_ln, sec_name) in enumerate(sec_line_hits):
                            end_ln = (
                                sec_line_hits[hit_idx + 1][0]
                                if hit_idx + 1 < len(sec_line_hits)
                                else len(text_lines)
                            )
                            body_slice = "\n".join(text_lines[start_ln + 1:end_ln])
                            body_len = sum(1 for ch in body_slice if not ch.isspace())
                            if sec_name not in sec_body_chars or body_len > sec_body_chars[sec_name]:
                                sec_body_chars[sec_name] = body_len
                        empty_secs = [
                            sec for sec in present_secs
                            if sec in sec_body_chars and sec_body_chars[sec] < min_section_chars
                        ]
                        if empty_secs:
                            issues.append(_issue(
                                "error",
                                "DG_RUBRIC_SECTION_EMPTY",
                                f"deliverable {path!r} has empty or stub rubric "
                                f"sections (< {min_section_chars} non-whitespace chars): "
                                f"{', '.join(empty_secs)}",
                                path,
                            ))

        # 3) Cost consistency (within-file subtotal exclusion + cross-file totals)
        if ext == ".xlsx":
            if path not in xlsx_cache:
                xlsx_cache[path] = _read_xlsx_sheets(path)
            sheets, err = xlsx_cache[path]
            if not err and sheets:
                for sname, rows in sheets:
                    c_issues, c_totals = _analyze_tabular_costs(rows, f"{path}::{sname}")
                    issues.extend(c_issues)
                    file_totals.extend(c_totals)
        elif ext == ".csv":
            rows, err = _read_csv_rows(path)
            if not err and rows:
                c_issues, c_totals = _analyze_tabular_costs(rows, path)
                issues.extend(c_issues)
                file_totals.extend(c_totals)
        elif ext in _TEXT_SECTION_EXTS or ext in (".json", ".docx", ".pdf"):
            if extracted_text is None and ext != ".json":
                extracted_text, _ = _extract_deliverable_text(path, xlsx_cache)
            file_totals.extend(_extract_non_tabular_cost_totals(path, extracted_text))

        # Record one representative total per (file, cost_basis) for cross-file check
        seen_file_basis: dict[str, float] = {}
        for basis, val, _loc in file_totals:
            seen_file_basis[basis] = val
        for basis, val in seen_file_basis.items():
            cross_file_totals.setdefault(basis, []).append((path, val))

    # Cross-file total consistency for identical cost basis (口径)
    for basis in sorted(cross_file_totals):
        entries = cross_file_totals[basis]
        if len(entries) < 2:
            continue
        vals = [v for _, v in entries]
        if not math.isclose(min(vals), max(vals), rel_tol=1e-3, abs_tol=0.05):
            detail = ", ".join(f"{os.path.basename(p)}={v:.2f}" for p, v in entries)
            issues.append(_issue(
                "error",
                "DG_COST_CROSS_FILE_MISMATCH",
                f"cross-file cost total mismatch for basis {basis!r}: {detail}",
                "deliverables",
            ))

    return issues


def check_deliverable_landing(
    plan: Any,
    deliverable_states: list[dict[str, Any]] | None,
    mcp_write_log: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Checks that deliverables landed on disk (or remotely via MCP) and
    contain all required rubric sections.

    Inactive when ``deliverable_states`` is ``None`` (backward-compatible).
    """
    if deliverable_states is None:
        return []

    issues: list[dict[str, str]] = []
    for state in deliverable_states:
        if not isinstance(state, dict):
            continue
        path = str(state.get("path") or "")
        exists = bool(state.get("exists", False))
        non_empty = bool(state.get("non_empty", False))
        raw_missing = state.get("sections_missing") or []
        sections_missing = [
            str(s) for s in raw_missing if isinstance(s, str) and s.strip()
        ] if isinstance(raw_missing, list) else []
        loc = path or "deliverables"

        if not (exists and non_empty):
            mcp_hit = _has_mcp_remote_landing(path, mcp_write_log)
            reason = "missing" if not exists else "empty"
            if mcp_hit is not None:
                tool = str(mcp_hit.get("tool") or "mcp")
                target = str(mcp_hit.get("target") or "")
                issues.append(_issue(
                    "warning",
                    "DG_MCP_LANDED_REMOTE_ONLY",
                    f"deliverable {loc!r} is {reason} locally; only remote "
                    f"MCP write succeeded (tool={tool}, target={target})",
                    loc,
                ))
            else:
                issues.append(_issue(
                    "error",
                    "DG_DELIVERABLE_NOT_LANDED",
                    f"deliverable {loc!r} is {reason} and has no successful "
                    f"MCP write record",
                    loc,
                ))

        if sections_missing:
            missing_list = ", ".join(sections_missing)
            issues.append(_issue(
                "error",
                "DG_RUBRIC_SECTION_MISSING",
                f"deliverable {loc!r} is missing required rubric sections: "
                f"{missing_list}",
                loc,
            ))

    issues.extend(_check_deliverable_formats_and_costs(plan, deliverable_states))
    return issues


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def run_delivery_gate(
    plan: Any,
    ledger: Any,
    deliverable_states: list[dict[str, Any]] | None = None,
    mcp_write_log: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Runs all pre-delivery execution gate checks.

    Args:
        plan: A :class:`TaskPlan` instance or equivalent plan dict.
        ledger: An engineering ledger dict (``parameters``, ``register``,
            ``calculations``).
        deliverable_states: Optional list of deliverable landing state dicts
            ``{path, exists, non_empty, sections_missing}`` from
            ``ArtifactFinalizer``. When ``None``, deliverable landing check
            is inactive.
        mcp_write_log: Optional list of MCP write call records
            ``{tool, target, ok}``.

    Returns:
        ``(issues, report_lines)`` where ``issues`` is the combined list of
        validator-shaped issue dicts and ``report_lines`` is a concise
        human-readable summary suitable for logs or verification reports.
    """
    issues: list[dict[str, str]] = []
    issues.extend(check_branch_terminal_coverage(plan, ledger))
    issues.extend(check_collision_self_check(plan, ledger))
    issues.extend(check_ledger_completeness(plan, ledger))
    issues.extend(check_ledger_recall(plan, ledger))
    issues.extend(check_hard_compliance_evidence(plan, ledger))
    issues.extend(check_deliverable_landing(plan, deliverable_states, mcp_write_log))

    n_errors = sum(1 for item in issues if item.get("severity") == "error")
    n_warnings = sum(1 for item in issues if item.get("severity") == "warning")
    status = "PASS" if n_errors == 0 else "FAIL"

    report_lines = [
        f"Delivery Gate: {status} ({n_errors} error(s), {n_warnings} warning(s))"
    ]
    for item in issues:
        sev = str(item.get("severity", "error")).upper()
        code = item.get("code", "DG_UNKNOWN")
        loc = item.get("location") or ""
        msg = item.get("message", "")
        where = f" [{loc}]" if loc else ""
        report_lines.append(f"- [{sev}] {code}{where}: {msg}")

    return issues, report_lines


def repair_prompt(issues: list[dict[str, str]], plan: Any = None,
                  ledger: Any = None) -> str:
    """Builds a targeted repair prompt from delivery-gate issues.

    Args:
        issues: Issue dicts returned by :func:`run_delivery_gate` or any
            individual gate check.

    Returns:
        A repair instruction string for the worker, or ``""`` if ``issues``
        is empty.
    """
    if not issues:
        return ""

    errors = [i for i in issues if i.get("severity") == "error"]
    warnings = [i for i in issues if i.get("severity") != "error"]

    # 2026-12-25: 1224 batch repair rounds burned quota reading
    # _harness/spec.json + generate.py and rerunning run_generate.py
    # (T25 12->2->2, T29 8->8) instead of fixing the listed items.
    # The anti-spec rule previously only appeared for rubric/content
    # codes, and the header said "before regenerating deliverables",
    # which invited exactly that detour. State it up front for every
    # code: the gate re-reads the plan + ledger + deliverable files,
    # never _harness/spec.json, so editing/guessing from harness
    # internals cannot clear any error below.
    lines = [
        "Pre-delivery gate failed. Fix EACH numbered error below, item "
        "by item, directly in the deliverable files and in "
        "engineering_ledger.json (your own build script may rewrite "
        "them, but the deliverables and ledger on disk are what is "
        "re-checked):",
        "",
        "STRICT repair rules:",
        "- DO NOT read or modify anything under `_harness/` "
        "(`_harness/spec.json`, `_harness/generate.py`, "
        "`_harness/run_generate.py`, `_harness/ledger.json`), do not "
        "run `_harness/run_generate.py`, and do not guess section "
        "names or requirements from harness internals. The gate does "
        "not read `_harness/spec.json`; changing it clears nothing.",
        "- The exact errors are listed below with their codes -- you "
        "do not need to rediscover them. Address every numbered item; "
        "do not spend the round re-exploring the workspace or "
        "rebuilding deliverables that already pass.",
        "- After fixing, read each affected deliverable and "
        "engineering_ledger.json back from disk and verify every "
        "numbered item is resolved, then reply listing each error "
        "code and what you changed for it.",
        "",
    ]

    if errors:
        lines.append("Blocking errors (must fix):")
        for idx, item in enumerate(errors, start=1):
            code = item.get("code", "DG_UNKNOWN")
            loc = item.get("location")
            where = f" ({loc})" if loc else ""
            lines.append(f"{idx}. [{code}]{where} {item.get('message', '')}")
        lines.append("")

    if warnings:
        lines.append("Warnings (review and address if applicable):")
        for idx, item in enumerate(warnings, start=1):
            code = item.get("code", "DG_UNKNOWN")
            loc = item.get("location")
            where = f" ({loc})" if loc else ""
            lines.append(f"{idx}. [{code}]{where} {item.get('message', '')}")
        lines.append("")

    codes = {str(i.get("code", "")) for i in issues}
    guidance: list[str] = []
    if codes & {"DG_TERMINAL_COVERAGE_MISSING", "DG_TERMINAL_COVERAGE_SHORTFALL", "DG_TERMINAL_COVERAGE_NO_DENOMINATOR"}:
        # Name each failing term with its exact record shape: a generic
        # "<term>" placeholder left the worker guessing how a hyphenated
        # term (e.g. 'tie-in') should be written into the ledger.
        failing_terms: list[str] = []
        for item in issues:
            if str(item.get("code", "")) not in {
                "DG_TERMINAL_COVERAGE_MISSING",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                "DG_TERMINAL_COVERAGE_NO_DENOMINATOR",
            }:
                continue
            m = re.search(r"terminal type '([^']+)'", str(item.get("message", "")))
            if m and m.group(1) not in failing_terms:
                failing_terms.append(m.group(1))
        examples = "; ".join(
            "{\"key\": \"%s_connected\", \"check\": \"%s connected "
            "coverage\", \"value\": \"<connected>/<total>\", "
            "\"conclusion\": \"pass\"}" % (t, t)
            for t in failing_terms
        ) or (
            "{\"key\": \"<term>_connected\", \"check\": \"<term> "
            "connected coverage\", \"value\": \"<connected>/<total>\", "
            "\"conclusion\": \"pass\"}"
        )
        guidance.append(
            "- Branch/terminal coverage: for EACH terminal type named "
            "in the errors above, add a register row to "
            "engineering_ledger.json carrying the measured connected "
            "count as an a/b ratio with a=b (full coverage), exactly "
            "in this shape: " + examples + " -- keep the term spelling "
            "exactly as named in the error (hyphens included), use the "
            "real counted numbers from your design (one record per "
            "terminal type, counting every individual connection), "
            "and correct or remove any older ledger record for the "
            "same term that reports a lower or zero count (the gate "
            "takes the worst record, so a stale shortfall row keeps "
            "failing even after you add a good one)."
        )
    if codes & {"DG_COLLISION_CHECK_MISSING", "DG_COLLISION_NONZERO", "DG_CLEARANCE_NEGATIVE"}:
        guidance.append(
            "- Collision/clearance self-check: run geometric interference and "
            "clearance checks, resolve all collisions until collision count = 0 "
            "and minimum clearance >= 0, and record the numeric results in "
            "engineering_ledger.json as explicit rows, e.g. "
            "{\"key\": \"collision_count\", \"value\": 0, \"conclusion\": "
            "\"pass\"} and {\"key\": \"minimum_clearance\", \"value\": "
            "<measured>, \"conclusion\": \"pass\"}; correct or remove any "
            "older ledger record reporting a non-zero collision count or "
            "negative clearance."
        )
    if codes & {"DG_REGISTER_ROWS_SHORT"}:
        guidance.append(
            "- Register rows: add one register row per plan constraint in "
            "the ledger AND in the constraint_register deliverable file "
            "(xlsx/csv), each with numeric value/evidence and a "
            "compliance conclusion; do not merge sibling constraints "
            "into one row. Work through the uncovered-constraint list "
            "above item by item ([C<n>] entries) until none remain."
        )
    if codes & {"DG_LEDGER_INCOMPLETE", "DG_LEDGER_SPARSE"}:
        guidance.append(
            "- Ledger completeness: populate parameters, register checks, and "
            "calculations so every active plan constraint is backed by explicit "
            "ledger entries."
        )
    if codes & {"DG_LEDGER_RECALL_LOW", "DG_HARD_COMPLIANCE_NO_EVIDENCE"}:
        guidance.append(
            "- Ledger constraint recall & hard compliance: add a dedicated "
            "ledger row for each uncovered or hard-limit constraint with both "
            "explicit numeric values and a clear compliance conclusion "
            "(e.g. pass/fail/compliant/within/exceeds)."
        )
    if codes & {"DG_DELIVERABLE_NOT_LANDED", "DG_MCP_LANDED_REMOTE_ONLY"}:
        guidance.append(
            "- Deliverable landing: write each deliverable to its designated "
            "local path (or write via MCP and read back to confirm non-empty "
            "content) before finalizing."
        )
    if codes & {"DG_RUBRIC_SECTION_MISSING"}:
        missing_by_loc: dict[str, list[str]] = {}
        marker = "missing required rubric sections:"
        for item in issues:
            if str(item.get("code", "")) != "DG_RUBRIC_SECTION_MISSING":
                continue
            loc = str(item.get("location") or "deliverable").strip() or "deliverable"
            msg = str(item.get("message") or "")
            low = msg.lower()
            pos = low.find(marker)
            bucket = missing_by_loc.setdefault(loc, [])
            if pos != -1:
                tail = msg[pos + len(marker):].strip()
                for part in tail.split(","):
                    sec = part.strip()
                    if sec and sec not in bucket:
                        bucket.append(sec)
            elif msg.strip() and msg.strip() not in bucket:
                bucket.append(msg.strip())

        guidance.append(
            "- Rubric sections (STRICT): DO NOT modify `_harness/spec.json` or any "
            "harness source code, and do not read harness internals to guess section "
            "names. Fix the EXACT file path named in each error below (not a copy "
            "under output/, filesystem/, or inside submission.zip -- if the fixed "
            "file is also packaged into submission.zip, rebuild the zip from the "
            "fixed file afterwards). How a missing section must land depends on "
            "the file format:"
        )
        for loc, secs in missing_by_loc.items():
            ext = os.path.splitext(loc)[1].lower()
            for sec in secs:
                if ext == ".xlsx":
                    guidance.append(
                        f"  * [{loc}] create or rename a worksheet tab to "
                        f"exactly {sec!r} AND write {sec!r} as the title text "
                        f"in cell A1 of that sheet, with the substantive "
                        f"calculation/register rows for that section below it "
                        f"(keep every existing sheet and its data; a sheet "
                        f"name alone, or the words only in another file, does "
                        f"not count). Read the workbook back and verify the "
                        f"sheet names list contains {sec!r}."
                    )
                elif ext == ".dxf":
                    guidance.append(
                        f"  * [{loc}] add a TEXT or MTEXT entity whose "
                        f"wording is exactly {sec!r} on the drawing (a layer "
                        f"named {sec!r} alone does not count), keeping the "
                        f"existing geometry. Read the DXF back and verify "
                        f"the text entity is present."
                    )
                elif ext in (".csv", ".tsv"):
                    guidance.append(
                        f"  * [{loc}] write {sec!r} verbatim as a title row "
                        f"in the file, followed by its substantive data rows."
                    )
                else:
                    guidance.append(
                        f"  * [{loc}] verbatim heading: {sec!r} with "
                        f"substantive body content under it."
                    )
        guidance.append(
            "  Then read the deliverable file back from disk and verify "
            "every section above is present before replying."
        )
    if codes & {"DG_DELIVERABLE_CONTENT_TOO_SHORT", "DG_RUBRIC_SECTION_EMPTY"}:
        guidance.append(
            "- Deliverable content volume: expand the hollow/short deliverable and "
            "any empty or stub rubric sections with complete, substantive engineering "
            "content directly in the deliverable file (DO NOT modify `_harness/spec.json`), "
            "then read the file back to confirm."
        )
    if codes & {"DG_FORMAT_COLUMN_MISSING", "DG_FORMAT_SHEET_MISSING", "DG_FORMAT_UNVERIFIABLE"}:
        guidance.append(
            "- Deliverable format & schema: ensure every declared worksheet and "
            "column header matches the required schema (exact column names after "
            "case/underscore normalization) and verify any unverifiable format."
        )
    if codes & {"DG_COST_CONSISTENCY_GAP", "DG_COST_CROSS_FILE_MISMATCH"}:
        guidance.append(
            "- Cost consistency: exclude subtotal/小计 rows from line-item sums "
            "and reconcile total cost figures across all deliverables under the "
            "same cost basis."
        )

    if guidance:
        lines.append("Required actions:")
        lines.extend(guidance)

    # 2026-12-18 fix 1: when plan/ledger are available and the issue
    # messages do not already carry the verbatim gap list, attach it.
    if plan is not None and codes & {
        "DG_REGISTER_ROWS_SHORT", "DG_LEDGER_RECALL_LOW",
    }:
        gap_list = _format_uncovered_constraints(plan, ledger)
        if gap_list and "Uncovered constraints" not in "\n".join(lines) \
                and "could not identify which constraints" not in "\n".join(lines):
            lines.append("")
            lines.append(gap_list)

    return "\n".join(lines)