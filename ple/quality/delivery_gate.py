"""Pre-delivery execution gate checks over TaskPlan and engineering ledger.

This module implements three deterministic, task-agnostic delivery gates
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

Every check returns issue dicts of the form
``{"severity": "error"|"warning", "code": ..., "message": ...,
"location": ...}``, matching :mod:`ple.engineering.validators`.
Standard library only.
"""

from __future__ import annotations

import math
import re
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
            if count <= 0:
                continue
            noun = _resolve_noun_pair(match.group(2), match.group(3), require_generic=False)
            if noun:
                _record(noun, count, location)

        # 2) "N [modifier] <generic_noun>"
        for match in _N_GENERIC_RE.finditer(text):
            count = int(match.group(1))
            if count <= 0:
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
                if count > 0:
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
    if _singularize(u) == term:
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
            if entry_matches_term or term in k_tokens:
                direct_conn = float(num)
        elif k_low in _DENOM_FIELD_KEYS:
            if entry_matches_term or term in k_tokens:
                direct_denom = float(num)
        elif term in k_tokens and (k_tokens & _CONNECTION_EVIDENCE_TOKENS):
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
                    or term in _singular_tokens(val)
                ):
                    for num, den in ratios:
                        evidence.append((float(num), float(den), f"{location}.{key}"))

    # 4) Recurse into nested calculation/result dicts (e.g. output/outputs/results/metrics)
    for subkey in ("output", "outputs", "results", "metrics", "coverage", "summary"):
        subval = data.get(subkey)
        if isinstance(subval, dict):
            sub_tokens = _singular_tokens(" ".join(str(k) for k in subval.keys()))
            sub_matches = entry_matches_term or (term in sub_tokens)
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

        entry_matches_term = term in text_tokens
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

        # Select the strongest reported coverage record (prefer highest
        # connected count, breaking ties by presence of a denominator).
        best_conn, best_denom, best_loc = max(
            evidence,
            key=lambda item: (item[0], 1 if item[1] is not None else 0),
        )

        if expected is not None and best_conn < expected:
            ratio_note = (
                f" ({_fmt_num(best_conn)}/{_fmt_num(best_denom)})"
                if best_denom is not None
                else ""
            )
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} connected count {_fmt_num(best_conn)}"
                f"{ratio_note} is below plan requirement {expected} "
                f"(from {sources})",
                best_loc,
            ))
        elif best_denom is not None and best_conn < best_denom:
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} coverage "
                f"{_fmt_num(best_conn)}/{_fmt_num(best_denom)} is incomplete "
                f"(from {sources})",
                best_loc,
            ))
        elif expected is None and best_conn <= 0:
            issues.append(_issue(
                "error",
                "DG_TERMINAL_COVERAGE_SHORTFALL",
                f"terminal type {term!r} connected count is {_fmt_num(best_conn)} "
                f"(expected >= 1, from {sources})",
                best_loc,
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
# Public entry points
# ---------------------------------------------------------------------------

def run_delivery_gate(
    plan: Any, ledger: Any
) -> tuple[list[dict[str, str]], list[str]]:
    """Runs all three pre-delivery execution gate checks.

    Args:
        plan: A :class:`TaskPlan` instance or equivalent plan dict.
        ledger: An engineering ledger dict (``parameters``, ``register``,
            ``calculations``).

    Returns:
        ``(issues, report_lines)`` where ``issues`` is the combined list of
        validator-shaped issue dicts and ``report_lines`` is a concise
        human-readable summary suitable for logs or verification reports.
    """
    issues: list[dict[str, str]] = []
    issues.extend(check_branch_terminal_coverage(plan, ledger))
    issues.extend(check_collision_self_check(plan, ledger))
    issues.extend(check_ledger_completeness(plan, ledger))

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


def repair_prompt(issues: list[dict[str, str]]) -> str:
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

    lines = [
        "Pre-delivery gate failed. Resolve the issues below and update the "
        "engineering ledger before regenerating deliverables:",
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
    if codes & {"DG_TERMINAL_COVERAGE_MISSING", "DG_TERMINAL_COVERAGE_SHORTFALL"}:
        guidance.append(
            "- Branch/terminal coverage: record numeric connected counts "
            "(or a/b coverage ratios) in the ledger for every terminal type "
            "required by the plan, ensuring all terminals are connected."
        )
    if codes & {"DG_COLLISION_CHECK_MISSING", "DG_COLLISION_NONZERO", "DG_CLEARANCE_NEGATIVE"}:
        guidance.append(
            "- Collision/clearance self-check: run geometric interference and "
            "clearance checks, resolve all collisions until collision count = 0 "
            "and minimum clearance >= 0, and record the numeric results in the ledger."
        )
    if codes & {"DG_LEDGER_INCOMPLETE", "DG_LEDGER_SPARSE"}:
        guidance.append(
            "- Ledger completeness: populate parameters, register checks, and "
            "calculations so every active plan constraint is backed by explicit "
            "ledger entries."
        )

    if guidance:
        lines.append("Required actions:")
        lines.extend(guidance)

    return "\n".join(lines)