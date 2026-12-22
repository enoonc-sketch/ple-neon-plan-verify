"""P4 fix 4: register recall, numeric self-check, structure, cost gates.

T09 (lv-cable-sizing) scored 0.075 with complete, parseable
deliverables: hard compliance 0/22 circuits, constraint-register
recall 0.36 hard / 0.26 all (rows present were correct, two thirds
missing), declared package cost $181,500 vs verifier-recognised
$111,008, and required table/sheet/section structure not recognised
(wire_schedule headers, calc_book sheets, design_basis JSON block).

These are pure functions over extracted deliverable content (text,
sheet names, headers, rows) so they unit-test without a session.
``ple.solve._deliverable_gaps`` feeds them real filesystem content;
every gap returned forces a VERIFY repair round (bounded by the
caller's repair-round budget; these pure gates never loop).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "DEFAULT_PRECISION_RATIO",
    "DEFAULT_TIGHT_MARGIN_RATIO",
    "extract_check_families",
    "register_coverage_report",
    "register_coverage_gaps",
    "self_check_report",
    "self_check_gaps",
    "structure_gaps",
    "cost_consistency_gaps",
]

DEFAULT_PRECISION_RATIO: float = 3.0
DEFAULT_TIGHT_MARGIN_RATIO: float = 0.01  # 1% relative margin warning threshold

_SNAKE_ID = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}\b")
_CODE_ID = re.compile(r"(?<![a-z0-9])[a-z]{1,4}[-_]?\d+[a-z0-9]*(?![a-z0-9])")
_WORD = re.compile(r"[a-z][a-z0-9]{2,}")
_NUMBER = re.compile(r"(?<![a-zA-Z0-9_])-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?(?![a-zA-Z0-9_])")

_STOPWORDS = frozenset({
    "with", "from", "that", "this", "each", "must", "shall", "will",
    "into", "over", "under", "than", "then", "when", "where", "which",
    "comply", "standard", "produce", "process", "deliver", "output",
    "format", "requirement", "requirements", "constraint", "constraints",
    "and", "for", "the", "are", "not", "all", "any", "per", "has", "have",
    "check", "checks", "checked", "verify", "verified", "compliant",
    "compliance", "pass", "fail", "status", "result", "results",
    "evidence", "note", "notes", "item", "items", "every", "ensure",
    "meet", "meets", "limit", "limits", "value", "values", "exceed",
    "least", "most", "more", "less", "maximum", "minimum", "max", "min",
    "percent", "pct",
})

_UNIT_OR_FORMULA_CODES = frozenset({
    "m2", "m3", "mm2", "mm3", "cm2", "cm3", "km2", "ft2", "ft3", "in2", "in3",
    "co2", "so2", "no2", "nox", "h2o", "o2", "n2", "h2", "ch4", "h2s", "nh3",
    "s2", "kv2", "v2", "a2",
})

# ---------------------------------------------------------------------------
# Unit normalization & conversion (case-sensitive where SI prefixes differ)
# ---------------------------------------------------------------------------

# Maps canonical unit token -> (dimension, factor_to_base)
# Temperature is handled specially via affine conversion.
_LINEAR_UNITS: dict[str, tuple[str, float]] = {
    # Dimensionless / ratio
    "%": ("ratio", 0.01),
    "pct": ("ratio", 0.01),
    "percent": ("ratio", 0.01),
    "ppm": ("ratio", 1e-6),
    "ppb": ("ratio", 1e-9),
    "pu": ("ratio", 1.0),
    "ratio": ("ratio", 1.0),
    # Length (base: m)
    "um": ("length", 1e-6),
    "μm": ("length", 1e-6),
    "µm": ("length", 1e-6),
    "mm": ("length", 1e-3),
    "cm": ("length", 1e-2),
    "m": ("length", 1.0),
    "km": ("length", 1e3),
    "in": ("length", 0.0254),
    "inch": ("length", 0.0254),
    "inches": ("length", 0.0254),
    "ft": ("length", 0.3048),
    "foot": ("length", 0.3048),
    "feet": ("length", 0.3048),
    "yd": ("length", 0.9144),
    "mi": ("length", 1609.344),
    "mil": ("length", 2.54e-5),
    # Area (base: m2)
    "mm2": ("area", 1e-6),
    "mm²": ("area", 1e-6),
    "cm2": ("area", 1e-4),
    "cm²": ("area", 1e-4),
    "m2": ("area", 1.0),
    "m²": ("area", 1.0),
    "in2": ("area", 0.00064516),
    "in²": ("area", 0.00064516),
    "ft2": ("area", 0.09290304),
    "ft²": ("area", 0.09290304),
    # Volume (base: m3)
    "ml": ("volume", 1e-6),
    "mL": ("volume", 1e-6),
    "l": ("volume", 1e-3),
    "L": ("volume", 1e-3),
    "m3": ("volume", 1.0),
    "m³": ("volume", 1.0),
    "gal": ("volume", 0.003785411784),
    "ft3": ("volume", 0.028316846592),
    "ft³": ("volume", 0.028316846592),
    # Mass (base: kg)
    "mg": ("mass", 1e-6),
    "g": ("mass", 1e-3),
    "kg": ("mass", 1.0),
    "t": ("mass", 1e3),
    "tonne": ("mass", 1e3),
    "mt": ("mass", 1e3),
    "lb": ("mass", 0.45359237),
    "lbs": ("mass", 0.45359237),
    "oz": ("mass", 0.028349523125),
    # Force (base: N)
    "N": ("force", 1.0),
    "kN": ("force", 1e3),
    "kn": ("force", 1e3),
    "MN": ("force", 1e6),
    "lbf": ("force", 4.4482216152605),
    "kip": ("force", 4448.2216152605),
    "kips": ("force", 4448.2216152605),
    # Pressure / Stress (base: Pa)
    "Pa": ("pressure", 1.0),
    "pa": ("pressure", 1.0),
    "kPa": ("pressure", 1e3),
    "kpa": ("pressure", 1e3),
    "MPa": ("pressure", 1e6),
    "mpa": ("pressure", 1e6),
    "GPa": ("pressure", 1e9),
    "gpa": ("pressure", 1e9),
    "bar": ("pressure", 1e5),
    "mbar": ("pressure", 1e2),
    "psi": ("pressure", 6894.757293168),
    "ksi": ("pressure", 6894757.293168),
    "psf": ("pressure", 47.88025898),
    "atm": ("pressure", 101325.0),
    # Current (base: A)
    "uA": ("current", 1e-6),
    "μA": ("current", 1e-6),
    "µA": ("current", 1e-6),
    "mA": ("current", 1e-3),
    "A": ("current", 1.0),
    "amp": ("current", 1.0),
    "amps": ("current", 1.0),
    "kA": ("current", 1e3),
    "ka": ("current", 1e3),
    # Voltage (base: V)
    "mV": ("voltage", 1e-3),
    "V": ("voltage", 1.0),
    "volt": ("voltage", 1.0),
    "volts": ("voltage", 1.0),
    "kV": ("voltage", 1e3),
    "kv": ("voltage", 1e3),
    # Power (base: W)
    "mW": ("power", 1e-3),
    "W": ("power", 1.0),
    "watt": ("power", 1.0),
    "watts": ("power", 1.0),
    "kW": ("power", 1e3),
    "kw": ("power", 1e3),
    "MW": ("power", 1e6),
    "hp": ("power", 745.6998715822702),
    # Apparent power (base: VA)
    "VA": ("apparent_power", 1.0),
    "kVA": ("apparent_power", 1e3),
    "kva": ("apparent_power", 1e3),
    "MVA": ("apparent_power", 1e6),
    # Energy (base: J)
    "J": ("energy", 1.0),
    "kJ": ("energy", 1e3),
    "MJ": ("energy", 1e6),
    "Wh": ("energy", 3600.0),
    "kWh": ("energy", 3.6e6),
    "kwh": ("energy", 3.6e6),
    "MWh": ("energy", 3.6e9),
    "BTU": ("energy", 1055.05585),
    "btu": ("energy", 1055.05585),
    # Resistance (base: ohm)
    "mohm": ("resistance", 1e-3),
    "mΩ": ("resistance", 1e-3),
    "ohm": ("resistance", 1.0),
    "ohms": ("resistance", 1.0),
    "Ω": ("resistance", 1.0),
    "kohm": ("resistance", 1e3),
    "kΩ": ("resistance", 1e3),
    "Mohm": ("resistance", 1e6),
    "MΩ": ("resistance", 1e6),
    # Frequency (base: Hz)
    "Hz": ("frequency", 1.0),
    "hz": ("frequency", 1.0),
    "kHz": ("frequency", 1e3),
    "khz": ("frequency", 1e3),
    "MHz": ("frequency", 1e6),
    "mhz": ("frequency", 1e6),
    "GHz": ("frequency", 1e9),
    "ghz": ("frequency", 1e9),
    # Time (base: s)
    "ms": ("time", 1e-3),
    "s": ("time", 1.0),
    "sec": ("time", 1.0),
    "min": ("time", 60.0),
    "hr": ("time", 3600.0),
    "hrs": ("time", 3600.0),
    "h": ("time", 3600.0),
    # Velocity (base: m/s)
    "m/s": ("velocity", 1.0),
    "km/h": ("velocity", 1000.0 / 3600.0),
    "kph": ("velocity", 1000.0 / 3600.0),
    "ft/s": ("velocity", 0.3048),
    "fps": ("velocity", 0.3048),
    "mph": ("velocity", 0.44704),
    # Flow rate (base: m3/s)
    "m3/s": ("flow", 1.0),
    "m³/s": ("flow", 1.0),
    "m3/h": ("flow", 1.0 / 3600.0),
    "m³/h": ("flow", 1.0 / 3600.0),
    "m3/hr": ("flow", 1.0 / 3600.0),
    "L/s": ("flow", 1e-3),
    "l/s": ("flow", 1e-3),
    "L/min": ("flow", 1e-3 / 60.0),
    "l/min": ("flow", 1e-3 / 60.0),
    "gpm": ("flow", 0.003785411784 / 60.0),
    "cfm": ("flow", 0.028316846592 / 60.0),
    # Torque / Moment (base: N*m)
    "Nm": ("moment", 1.0),
    "N-m": ("moment", 1.0),
    "N*m": ("moment", 1.0),
    "kNm": ("moment", 1e3),
    "kN-m": ("moment", 1e3),
    "kN*m": ("moment", 1e3),
    "lb-ft": ("moment", 1.3558179483314),
    "ft-lb": ("moment", 1.3558179483314),
    "kip-ft": ("moment", 1355.8179483314),
    # Currency (base: USD)
    "$": ("currency", 1.0),
    "USD": ("currency", 1.0),
    "usd": ("currency", 1.0),
}

_TEMP_UNITS: dict[str, str] = {
    "C": "C",
    "°C": "C",
    "degC": "C",
    "degc": "C",
    "F": "F",
    "°F": "F",
    "degF": "F",
    "degf": "F",
    "K": "K",
}

_ALL_KNOWN_UNITS: frozenset[str] = frozenset(_LINEAR_UNITS) | frozenset(_TEMP_UNITS)

# Sort longest first so multi-char units (e.g. kPa, mm2, m3/h, °C) match before single-char ones
_UNIT_ALT = "|".join(
    re.escape(u) for u in sorted(_ALL_KNOWN_UNITS, key=len, reverse=True)
)

# Matches a quantity: optional leading $, number, optional unit token (known or unknown short unit)
_QTY_CORE = (
    r"(?P<curr>\$)?"
    r"(?P<val>-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    rf"(?:\s*(?P<unit>(?:{_UNIT_ALT})(?![A-Za-z0-9_])|%))?"
)
_QTY_RE = re.compile(rf"(?<![A-Za-z0-9_]){_QTY_CORE}")

# Unknown unit capture right after a number when not a known unit and not a reserved keyword
_RESERVED_NON_UNITS = frozenset({
    "pass", "fail", "ok", "ng", "vs", "to", "of", "in", "by", "at", "or",
    "and", "is", "as", "on", "for", "max", "min", "not", "no", "per",
    "limit", "limits", "measured", "actual", "calc", "calculated",
    "allowable", "required", "exceed", "exceeds", "least", "most",
    "below", "above", "under", "over", "less", "more", "than",
    "true", "false", "yes", "check", "status", "margin",
})
_UNKNOWN_UNIT_TAIL = re.compile(
    r"^\s*([°µμΩa-zA-Z][°µμΩa-zA-Z0-9²³/\-\*]{0,11})(?![a-zA-Z0-9_])"
)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _parse_float(raw: str) -> float:
    return float(raw.replace(",", ""))


def _canonical_unit(unit: str) -> str:
    u = (unit or "").strip()
    if not u:
        return ""
    if u in _LINEAR_UNITS or u in _TEMP_UNITS:
        return u
    low = u.lower()
    if low in _LINEAR_UNITS:
        return low
    if low in _TEMP_UNITS:
        return low
    return u


def _convert_to_target_unit(
    val: float,
    src_unit: str,
    dst_unit: str,
) -> tuple[float | None, str | None]:
    """Convert ``val`` from ``src_unit`` to ``dst_unit``.

    Returns ``(converted_val, None)`` on success, or ``(None, reason)``
    if units are incompatible or unconvertible.
    """
    su = _canonical_unit(src_unit)
    du = _canonical_unit(dst_unit)
    if su == du:
        return val, None
    if not su or not du:
        return None, (
            f"unit mismatch ('{src_unit or 'unitless'}' vs "
            f"'{dst_unit or 'unitless'}')"
        )
    if su in _TEMP_UNITS and du in _TEMP_UNITS:
        sc = _TEMP_UNITS[su]
        dc = _TEMP_UNITS[du]
        if sc == dc:
            return val, None
        # Convert to Celsius first
        if sc == "F":
            c_val = (val - 32.0) * 5.0 / 9.0
        elif sc == "K":
            c_val = val - 273.15
        else:
            c_val = val
        # Convert Celsius to target
        if dc == "F":
            return c_val * 9.0 / 5.0 + 32.0, None
        if dc == "K":
            return c_val + 273.15, None
        return c_val, None
    if su in _LINEAR_UNITS and du in _LINEAR_UNITS:
        s_dim, s_fac = _LINEAR_UNITS[su]
        d_dim, d_fac = _LINEAR_UNITS[du]
        if s_dim != d_dim:
            return None, (
                f"incompatible unit dimensions ('{src_unit}' [{s_dim}] vs "
                f"'{dst_unit}' [{d_dim}])"
            )
        return val * (s_fac / d_fac), None
    return None, (
        f"unconvertible unit pair ('{src_unit}' vs '{dst_unit}')"
    )


def _extract_quantities(text: str) -> list[tuple[float, str, int, int]]:
    """Extract ``(value, unit, start, end)`` quantities from ``text``.

    Ignores numbers embedded inside alphanumeric IDs (e.g. ``C1``, ``T09``).
    Captures both known engineering units and unknown short unit tokens
    so incompatible/unconvertible units are detected rather than silently
    dropped.
    """
    results: list[tuple[float, str, int, int]] = []
    for m in _QTY_RE.finditer(text):
        try:
            val = _parse_float(m.group("val"))
        except ValueError:
            continue
        unit = m.group("unit") or ""
        if not unit and m.group("curr"):
            unit = "$"
        end = m.end()
        if not unit:
            tail = _UNKNOWN_UNIT_TAIL.match(text[end:])
            if tail:
                cand = tail.group(1)
                if cand.lower() not in _RESERVED_NON_UNITS and not _CODE_ID.fullmatch(cand.lower()):
                    # Only treat as unknown unit if not followed immediately by '=' or ':'
                    after = text[end + tail.end():].lstrip()
                    if not after.startswith(("=", ":")):
                        unit = cand
                        end = end + tail.end()
        results.append((val, unit, m.start(), end))
    return results


def extract_check_families(task_text: str) -> list[str]:
    """Snake-case check-family identifiers named in the task text.

    Tasks name their check families explicitly (e.g.
    ``ampacity_and_thermal``, ``voltage_drop_budget``); those ids are
    exactly what a constraint register must cover row by row.
    """
    seen: list[str] = []
    for match in _SNAKE_ID.findall(task_text or ""):
        if match not in seen:
            seen.append(match)
    return seen


def _keywords(constraint: str) -> list[str]:
    words = [w for w in _WORD.findall(constraint.lower())
             if w not in _STOPWORDS]
    return list(dict.fromkeys(words))


def _code_ids(text: str) -> list[str]:
    found: list[str] = []
    for tok in _CODE_ID.findall(text.lower()):
        if tok in _UNIT_OR_FORMULA_CODES:
            continue
        if tok not in found:
            found.append(tok)
    return found


def _is_separator_or_empty(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    # Pure markdown table divider e.g. |---|---|
    if re.fullmatch(r"[\|\-\:\s\+=\*]+", s):
        return True
    return False


def _is_header_row(line: str) -> bool:
    low = line.lower()
    if _NUMBER.search(line):
        return False
    header_terms = (
        "constraint", "requirement", "measured", "limit",
        "status", "verdict", "check_family", "check family",
        "parameter", "pass/fail", "margin",
    )
    hits = sum(1 for t in header_terms if t in low)
    return hits >= 2


def _data_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in (text or "").splitlines():
        if _is_separator_or_empty(raw):
            continue
        if _is_header_row(raw):
            continue
        lines.append(raw)
    return lines


def _quantity_matches_anchor(
    anchor_val: float,
    anchor_unit: str,
    row_qtys: Sequence[tuple[float, str, int, int]],
) -> bool:
    for r_val, r_unit, _, _ in row_qtys:
        if anchor_unit and r_unit:
            conv, err = _convert_to_target_unit(r_val, r_unit, anchor_unit)
            if err is None and conv is not None:
                if math.isclose(conv, anchor_val, rel_tol=1e-4, abs_tol=1e-9):
                    return True
        elif not anchor_unit or not r_unit:
            if math.isclose(r_val, anchor_val, rel_tol=1e-4, abs_tol=1e-9):
                return True
    return False


def _constraint_profile(constraint: str) -> dict[str, Any]:
    low = constraint.lower()
    snakes = list(dict.fromkeys(_SNAKE_ID.findall(low)))
    # Exclude snake_id substrings from code_ids so e.g. "c1_check" isn't double-counted
    raw_codes = _code_ids(low)
    codes = [c for c in raw_codes if not any(c in s for s in snakes)]
    qtys = _extract_quantities(constraint)
    # Remove any qty that overlaps a code_id
    num_anchors: list[tuple[float, str]] = [(v, u) for v, u, _, _ in qtys]
    # Remove snake_id parts from keywords to find extra distinguishing keywords
    snake_parts: set[str] = set()
    for s in snakes:
        snake_parts.update(s.split("_"))
    kws = _keywords(constraint)
    extra_kws = [w for w in kws if w not in snake_parts and w not in codes]
    return {
        "raw": constraint,
        "norm": _norm(constraint),
        "snakes": snakes,
        "codes": codes,
        "num_anchors": num_anchors,
        "keywords": kws,
        "extra_keywords": extra_kws,
    }


def _row_matches_profile(
    line: str,
    line_norm: str,
    line_codes: set[str],
    line_qtys: Sequence[tuple[float, str, int, int]],
    profile: Mapping[str, Any],
    sibling_shared_snakes: set[str],
    sibling_shared_keywords: set[str],
) -> bool:
    """Strict row-level match: rejects generic 60%-word-only spoofing."""
    snakes: list[str] = profile["snakes"]
    codes: list[str] = profile["codes"]
    num_anchors: list[tuple[float, str]] = profile["num_anchors"]
    kws: list[str] = profile["keywords"]
    extra_kws: list[str] = profile["extra_keywords"]

    # 1. Explicit code IDs (e.g. C1, HC-02) must all appear
    if codes and not all(c in line_codes for c in codes):
        return False

    # 2. Explicit snake_case family IDs must all appear
    if snakes and not all(_norm(s) in line_norm for s in snakes):
        return False

    # 3. Numeric anchors declared in the constraint must appear (unit-aware)
    if num_anchors:
        for a_val, a_unit in num_anchors:
            if not _quantity_matches_anchor(a_val, a_unit, line_qtys):
                return False

    # 4. If snake_id is shared with sibling constraints, distinguishing
    #    extra keywords or unique codes/numeric anchors must also match
    if snakes and any(s in sibling_shared_snakes for s in snakes):
        distinguishing_kws = [
            w for w in extra_kws if w not in sibling_shared_keywords
        ]
        if distinguishing_kws:
            if not any(w in line_norm for w in distinguishing_kws):
                return False

    # 5. Match sufficiency
    if codes or snakes:
        return True

    # No explicit IDs: generic 60% word hit is NOT sufficient.
    if not kws:
        return profile["norm"] in line_norm

    distinguishing_kws = [w for w in kws if w not in sibling_shared_keywords]
    kw_hits = sum(1 for w in kws if w in line_norm)
    required_hits = len(kws) if len(kws) <= 3 else math.ceil(len(kws) * 0.8)
    if kw_hits < required_hits:
        return False
    if distinguishing_kws and not all(w in line_norm for w in distinguishing_kws):
        return False
    # Without explicit IDs, require either numeric anchor match (already checked)
    # or at least one numeric value on the row so bare prose doesn't count.
    if not num_anchors and not line_qtys:
        return False
    return True


def _apply_multi_constraint_anti_spoof(
    row_to_constraints: Mapping[int, list[int]],
    rows: Sequence[str],
    row_codes_list: Sequence[set[str]],
    row_qtys_list: Sequence[list[tuple[float, str, int, int]]],
    profiles: Sequence[Mapping[str, Any]],
) -> set[int]:
    """Ensure one row covering multiple constraints has distinguishable
    per-constraint evidence (unique ID / numeric anchor + distinct values).
    """
    covered: set[int] = set()
    for r_idx, c_indices in row_to_constraints.items():
        if len(c_indices) == 1:
            covered.add(c_indices[0])
            continue
        # Multiple constraints matched the same row: verify each one has
        # a distinguishable anchor AND the row has enough distinct numeric
        # values to represent per-constraint evidence (not one value reused).
        r_codes = row_codes_list[r_idx]
        r_qtys = row_qtys_list[r_idx]
        r_norm = _norm(rows[r_idx])
        distinct_nums = {round(v, 9) for v, _, _, _ in r_qtys}
        if len(distinct_nums) < len(c_indices):
            # Fewer distinct numbers than claimed constraints -> cannot
            # supply distinguishable numeric evidence for all of them.
            continue
        for ci in c_indices:
            prof = profiles[ci]
            other_snakes: set[str] = set()
            other_codes: set[str] = set()
            other_nums: set[float] = set()
            for cj in c_indices:
                if cj == ci:
                    continue
                other_snakes.update(profiles[cj]["snakes"])
                other_codes.update(profiles[cj]["codes"])
                other_nums.update(round(v, 9) for v, _ in profiles[cj]["num_anchors"])
            has_unique_code = any(
                c not in other_codes and c in r_codes for c in prof["codes"]
            )
            has_unique_snake = any(
                s not in other_snakes and _norm(s) in r_norm
                for s in prof["snakes"]
            )
            has_unique_num = any(
                round(v, 9) not in other_nums
                and _quantity_matches_anchor(v, u, r_qtys)
                for v, u in prof["num_anchors"]
            )
            if has_unique_code or has_unique_snake or has_unique_num:
                covered.add(ci)
    return covered


def _evaluate_constraint_set(
    rows: Sequence[str],
    constraints: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Return ``(covered_list, missing_list)`` for ``constraints``."""
    wanted = [c for c in constraints if c and c.strip()]
    if not wanted or not rows:
        return [], wanted
    profiles = [_constraint_profile(c) for c in wanted]

    # Identify shared snake_ids and shared keywords across sibling constraints
    snake_counts: dict[str, int] = {}
    kw_counts: dict[str, int] = {}
    for p in profiles:
        for s in p["snakes"]:
            snake_counts[s] = snake_counts.get(s, 0) + 1
        for w in p["keywords"]:
            kw_counts[w] = kw_counts.get(w, 0) + 1
    shared_snakes = {s for s, n in snake_counts.items() if n >= 2}
    shared_kws = {w for w, n in kw_counts.items() if n >= 2}

    row_norms = [_norm(r) for r in rows]
    row_codes_list = [set(_code_ids(r)) for r in rows]
    row_qtys_list = [_extract_quantities(r) for r in rows]

    row_to_constraints: dict[int, list[int]] = {}
    for r_idx, row in enumerate(rows):
        for c_idx, prof in enumerate(profiles):
            if _row_matches_profile(
                row,
                row_norms[r_idx],
                row_codes_list[r_idx],
                row_qtys_list[r_idx],
                prof,
                shared_snakes,
                shared_kws,
            ):
                row_to_constraints.setdefault(r_idx, []).append(c_idx)

    covered_indices = _apply_multi_constraint_anti_spoof(
        row_to_constraints, rows, row_codes_list, row_qtys_list, profiles
    )
    covered = [wanted[i] for i in range(len(wanted)) if i in covered_indices]
    missing = [wanted[i] for i in range(len(wanted)) if i not in covered_indices]
    return covered, missing


_SNAKE_ID = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")


def _covered(constraint: str, haystack_norm: str) -> bool:
    """Compatibility shim (2026-12-19 merge): register_recall (02 pack)
    imports this from the pre-03a register_gate. Kept verbatim for that
    proxy metric only; register coverage gating itself uses the new
    anti-spoof evaluation, not this 60% keyword test."""
    ids = _SNAKE_ID.findall(constraint.lower())
    if ids and all(_norm(i) in haystack_norm for i in ids):
        return True
    words = _keywords(constraint)
    if not words:
        return _norm(constraint) in haystack_norm
    hits = sum(1 for w in words if w in haystack_norm)
    return hits >= max(1, round(len(words) * 0.6))


def register_coverage_report(
    register_text: str | None,
    register_rows: int,
    constraints: Sequence[str],
    *,
    soft_constraints: Sequence[str] = (),
    register_name: str = "constraint register",
    precision_ratio: float = DEFAULT_PRECISION_RATIO,
) -> dict[str, Any]:
    """Evaluate constraint-register recall & precision with error/warning split.

    Policy:
    - Hard constraints: recall MUST be 1.0 (any missing hard constraint is an
      ``error`` that triggers rework, with the full un-truncated missing list).
    - Missing or empty register file: ``error`` gap listing all hard constraints.
    - Soft constraints: recall < 1.0 emits a ``warning`` (advisory only; does
      not force rework) with the full un-truncated missing list.
    - Precision guardrail: row count far exceeding total constraints emits a
      ``warning`` (threshold controlled by ``precision_ratio``).
    """
    hard_wanted = [c for c in constraints if c and c.strip()]
    soft_wanted = [c for c in soft_constraints if c and c.strip()]
    errors: list[str] = []
    warnings: list[str] = []

    if not hard_wanted and not soft_wanted:
        return {
            "errors": errors,
            "warnings": warnings,
            "hard_recall": 1.0,
            "soft_recall": 1.0 if soft_wanted else None,
            "covered_hard": [],
            "missing_hard": [],
            "covered_soft": [],
            "missing_soft": [],
            "effective_rows": 0,
            "precision_warning": False,
        }

    text = register_text or ""
    rows = _data_lines(text)
    effective_rows = register_rows if register_rows > 0 else len(rows)

    # Missing or empty register file must always report a gap when constraints exist
    if not text.strip() or not rows:
        if hard_wanted:
            errors.append(
                f"{register_name} is missing or empty "
                f"(hard recall 0/{len(hard_wanted)} = 0.00 < 1.00); "
                f"create a non-empty register with one row per hard constraint "
                f"and numeric evidence (measured vs limit, pass/fail). "
                f"Missing {len(hard_wanted)}/{len(hard_wanted)} hard "
                f"constraint(s): " + "; ".join(hard_wanted)
            )
        if soft_wanted:
            warnings.append(
                f"{register_name} is missing or empty for soft constraints "
                f"(soft recall 0/{len(soft_wanted)} = 0.00; warning only — "
                f"soft constraints are advisory and do not block hard compliance). "
                f"Missing {len(soft_wanted)}/{len(soft_wanted)} soft "
                f"constraint(s): " + "; ".join(soft_wanted)
            )
        return {
            "errors": errors,
            "warnings": warnings,
            "hard_recall": 0.0 if hard_wanted else 1.0,
            "soft_recall": 0.0 if soft_wanted else None,
            "covered_hard": [],
            "missing_hard": list(hard_wanted),
            "covered_soft": [],
            "missing_soft": list(soft_wanted),
            "effective_rows": 0,
            "precision_warning": False,
        }

    covered_hard, missing_hard = _evaluate_constraint_set(rows, hard_wanted)
    covered_soft, missing_soft = _evaluate_constraint_set(rows, soft_wanted)

    hard_recall = (
        len(covered_hard) / len(hard_wanted) if hard_wanted else 1.0
    )
    soft_recall = (
        len(covered_soft) / len(soft_wanted) if soft_wanted else None
    )

    if hard_wanted and effective_rows < len(hard_wanted) and missing_hard:
        errors.append(
            f"{register_name} has {effective_rows} row(s) for "
            f"{len(hard_wanted)} hard constraint(s)/check families; add one "
            "row per constraint with distinguishable numeric evidence "
            "(measured value vs limit, pass/fail) -- omitted rows score as "
            "failed checks"
        )

    if missing_hard:
        errors.append(
            f"{register_name} hard-constraint recall is "
            f"{len(covered_hard)}/{len(hard_wanted)} ({hard_recall:.2f} < 1.00); "
            f"missing {len(missing_hard)}/{len(hard_wanted)} hard constraint(s): "
            + "; ".join(missing_hard)
            + "; add a dedicated register row (or per-constraint distinguishable "
            "ID/numeric evidence) for every listed constraint"
        )

    if missing_soft:
        warnings.append(
            f"{register_name} soft-constraint recall is "
            f"{len(covered_soft)}/{len(soft_wanted)} ({soft_recall:.2f} < 1.00; "
            f"warning only — soft constraints are advisory/scored softly and "
            f"do not trigger hard-gate rework); missing "
            f"{len(missing_soft)}/{len(soft_wanted)} soft constraint(s): "
            + "; ".join(missing_soft)
        )

    # Precision guardrail: warn if row count is far larger than constraint count
    total_constraints = len(hard_wanted) + len(soft_wanted)
    precision_limit = max(
        int(math.ceil(total_constraints * precision_ratio)),
        total_constraints + 10,
    )
    precision_warning = effective_rows > precision_limit
    if precision_warning:
        warnings.append(
            f"{register_name} precision warning: {effective_rows} row(s) for "
            f"{total_constraints} declared constraint(s) "
            f"(exceeds {precision_ratio:.1f}x / +{10} guardrail of "
            f"{precision_limit} rows); remove filler or duplicate rows to keep "
            "register precision high"
        )

    return {
        "errors": errors,
        "warnings": warnings,
        "hard_recall": hard_recall,
        "soft_recall": soft_recall,
        "covered_hard": covered_hard,
        "missing_hard": missing_hard,
        "covered_soft": covered_soft,
        "missing_soft": missing_soft,
        "effective_rows": effective_rows,
        "precision_warning": precision_warning,
    }


def register_coverage_gaps(
    register_text: str | None,
    register_rows: int,
    constraints: Sequence[str],
    *,
    soft_constraints: Sequence[str] = (),
    register_name: str = "constraint register",
    precision_ratio: float = DEFAULT_PRECISION_RATIO,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Return error gaps when hard constraints are omitted or register is empty.

    Backward-compatible with ``ple.solve._fix4_gaps``: returns only repair-
    triggering ``errors``. Pass ``warnings_out=[]`` (or call
    ``register_coverage_report``) to inspect soft-constraint and precision
    warnings.
    """
    report = register_coverage_report(
        register_text,
        register_rows,
        constraints,
        soft_constraints=soft_constraints,
        register_name=register_name,
        precision_ratio=precision_ratio,
    )
    if warnings_out is not None:
        warnings_out.extend(report["warnings"])
    return report["errors"]


# ---------------------------------------------------------------------------
# Hard-constraint numeric recomputation & tight-margin self-check
# ---------------------------------------------------------------------------

_DIR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"<=|≤|\b(?:shall\s+not\s+exceed|must\s+not\s+exceed|not\s+exceed|no\s+more\s+than|at\s+most|up\s+to|maximum|max\.?|capped\s+at)\b", re.I), "<="),
    (re.compile(r">=|≥|\b(?:at\s+least|no\s+less\s+than|not\s+less\s+than|minimum|min\.?)\b", re.I), ">="),
    (re.compile(r"(?<![<>!])<(?!=)|\b(?:strictly\s+less\s+than|less\s+than|strictly\s+below|below|under)\b", re.I), "<"),
    (re.compile(r"(?<![<>!])>(?!=)|\b(?:strictly\s+greater\s+than|greater\s+than|more\s+than|above|exceeds?)\b", re.I), ">"),
)

_INLINE_CMP_RE = re.compile(
    r"(?P<lhs>"
    r"(?<!\w)\$?-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:°[CF]|[°µμΩa-zA-Z%][°µμΩa-zA-Z0-9²³/\-\*]{0,11}))?"
    r")\s*"
    r"(?P<op><=|>=|≤|≥|<|>|\bnot\s+exceed\b|\bshall\s+not\s+exceed\b|"
    r"\bmust\s+not\s+exceed\b|\bno\s+more\s+than\b|\bat\s+most\b|"
    r"\bat\s+least\b|\bno\s+less\s+than\b|\bnot\s+less\s+than\b|"
    r"\bless\s+than\b|\bgreater\s+than\b|\bmore\s+than\b)\s*"
    r"(?P<rhs>"
    r"\$?-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:°[CF]|[°µμΩa-zA-Z%][°µμΩa-zA-Z0-9²³/\-\*]{0,11}))?"
    r")",
    re.I,
)

_MEASURED_LABEL_RE = re.compile(
    r"\b(?:measured|actual|calc(?:ulated)?|observed|result|value)\s*(?:[:=]\s*|\s+)"
    r"(?P<qty>\$?-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:°[CF]|[°µμΩa-zA-Z%][°µμΩa-zA-Z0-9²³/\-\*]{0,11}))?)",
    re.I,
)

_LIMIT_LABEL_RE = re.compile(
    r"\b(?P<lbl>limit|allowable|max(?:imum)?|min(?:imum)?|req(?:uired)?|threshold|budget)\s*"
    r"(?P<op><=|>=|≤|≥|<|>|[:=])?\s*"
    r"(?P<op2><=|>=|≤|≥|<|>)?\s*"
    r"(?P<qty>\$?-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:°[CF]|[°µμΩa-zA-Z%][°µμΩa-zA-Z0-9²³/\-\*]{0,11}))?)",
    re.I,
)

_CELL_QTY_RE = re.compile(
    r"^\s*(?P<op><=|>=|≤|≥|<|>|\bmax\.?\b|\bmin\.?\b|\bnot\s+exceed\b|\bat\s+least\b|\bat\s+most\b)?\s*"
    r"(?P<qty>\$?-?\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:°[CF]|[°µμΩa-zA-Z%][°µμΩa-zA-Z0-9²³/\-\*]{0,11}))?)\s*$",
    re.I,
)


def _normalize_direction(raw: str) -> str | None:
    if not raw:
        return None
    for pat, sym in _DIR_PATTERNS:
        if pat.search(raw):
            return sym
    return None


def _parse_single_qty(text: str) -> tuple[float, str] | None:
    qtys = _extract_quantities(text)
    if not qtys:
        return None
    return qtys[0][0], qtys[0][1]


def _extract_claimed_verdict(line: str) -> str | None:
    low = line.lower()
    if re.search(r"\b(fail|failed|ng|non[- ]?compliant|violat(?:ed|ion))\b", low):
        return "fail"
    if re.search(r"\b(pass|passed|ok|compliant)\b", low):
        return "pass"
    return None


def _extract_pair_from_line(
    line: str,
    constraint: str,
) -> tuple[float, str, float, str, str] | None:
    """Extract ``(measured, m_unit, limit, l_unit, direction)`` from a line."""
    # 1. Explicit labeled measured & limit
    m_lbl = _MEASURED_LABEL_RE.search(line)
    l_lbl = _LIMIT_LABEL_RE.search(line)
    if m_lbl and l_lbl:
        mq = _parse_single_qty(m_lbl.group("qty"))
        lq = _parse_single_qty(l_lbl.group("qty"))
        if mq and lq:
            direction = (
                _normalize_direction(l_lbl.group("op2") or "")
                or _normalize_direction(l_lbl.group("op") or "")
                or _normalize_direction(l_lbl.group("lbl") or "")
                or _normalize_direction(line)
                or _normalize_direction(constraint)
            )
            # 2026-12-19 merge: pair present but no direction is
            # warning-level evidence, not missing evidence (real
            # registers often use measured/limit columns only).
            return mq[0], mq[1], lq[0], lq[1], direction or ""

    # 2. Inline comparison expression: e.g. "2.8% <= 3.0%" or "1800 W <= 2.0 kW"
    for cmp_m in _INLINE_CMP_RE.finditer(line):
        lhs = _parse_single_qty(cmp_m.group("lhs"))
        rhs = _parse_single_qty(cmp_m.group("rhs"))
        direction = _normalize_direction(cmp_m.group("op"))
        if lhs and rhs and direction:
            return lhs[0], lhs[1], rhs[0], rhs[1], direction

    # 3. Pipe-delimited or CSV-delimited pure-quantity cells
    if "|" in line:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
    elif line.count(",") >= 2:
        cells = [c.strip() for c in line.split(",")]
    else:
        cells = []

    if cells:
        qty_cells: list[tuple[float, str, str | None]] = []
        for cell in cells:
            cm = _CELL_QTY_RE.match(cell)
            if not cm:
                continue
            q = _parse_single_qty(cm.group("qty"))
            if q:
                op = _normalize_direction(cm.group("op") or "")
                qty_cells.append((q[0], q[1], op))
        if len(qty_cells) >= 2:
            # If one cell carries an explicit operator, treat it as limit
            op_indices = [i for i, (_, _, op) in enumerate(qty_cells) if op]
            if len(op_indices) == 1:
                l_idx = op_indices[0]
                m_idx = 0 if l_idx != 0 else 1
                m_val, m_unit, _ = qty_cells[m_idx]
                l_val, l_unit, direction = qty_cells[l_idx]
                if direction:
                    return m_val, m_unit, l_val, l_unit, direction
            # Otherwise assume [measured, limit] order and infer direction
            m_val, m_unit, _ = qty_cells[0]
            l_val, l_unit, _ = qty_cells[1]
            direction = (
                _normalize_direction(line)
                or _normalize_direction(constraint)
            )
            return m_val, m_unit, l_val, l_unit, direction or ""

    # 4. Fallback: two quantities on the line + explicit direction in line/constraint
    qtys = _extract_quantities(line)
    if len(qtys) >= 2:
        direction = (
            _normalize_direction(line)
            or _normalize_direction(constraint)
        )
        if direction:
            return qtys[0][0], qtys[0][1], qtys[1][0], qtys[1][1], direction

    return None


def _fmt_qty(val: float, unit: str) -> str:
    return f"{val:g} {unit}".strip() if unit else f"{val:g}"


def _recompute_check(
    measured: float,
    m_unit: str,
    limit: float,
    l_unit: str,
    direction: str,
    tight_margin_ratio: float,
) -> dict[str, Any]:
    """Recompute hard-constraint compliance with unit conversion & margin."""
    m_conv, unit_err = _convert_to_target_unit(measured, m_unit, l_unit)
    if unit_err is not None or m_conv is None:
        return {
            "status": "unit_mismatch",
            "ok": False,
            "unit_error": unit_err,
            "measured_converted": None,
            "relative_margin": None,
        }

    tol = 1e-12 * max(1.0, abs(limit))
    if direction == "<=":
        ok = m_conv <= limit + tol
        raw_margin = limit - m_conv
    elif direction == "<":
        ok = m_conv < limit - tol
        raw_margin = limit - m_conv
    elif direction == ">=":
        ok = m_conv >= limit - tol
        raw_margin = m_conv - limit
    elif direction == ">":
        ok = m_conv > limit + tol
        raw_margin = m_conv - limit
    elif direction == "":
        return {
            "status": "direction_missing",
            "ok": True,
            "unit_error": None,
            "measured_converted": m_conv,
            "relative_margin": None,
        }
    else:
        return {
            "status": "unparseable_pair",
            "ok": False,
            "unit_error": f"unsupported direction '{direction}'",
            "measured_converted": m_conv,
            "relative_margin": None,
        }

    denom = abs(limit) if abs(limit) > 1e-15 else 1.0
    rel_margin = max(0.0, raw_margin) / denom if ok else raw_margin / denom

    if not ok:
        status = "fail_over_limit"
    elif rel_margin < tight_margin_ratio:
        status = "tight_margin"
    else:
        status = "pass"

    return {
        "status": status,
        "ok": ok,
        "unit_error": None,
        "measured_converted": m_conv,
        "relative_margin": rel_margin,
    }


def self_check_report(
    texts: Sequence[str],
    constraints: Sequence[str],
    *,
    tight_margin_ratio: float = DEFAULT_TIGHT_MARGIN_RATIO,
) -> dict[str, Any]:
    """Recompute hard-constraint measured-vs-limit checks from register text.

    Policy:
    - Extracts ``(measured, limit, direction)`` from matching rows/lines.
    - Converts common engineering units before comparing; if units cannot be
      converted, reports an explicit ``error`` stating recomputation is
      impossible (never blindly compares raw numbers).
    - If recomputation shows violation (especially when claimed PASS), emits
      an ``error`` listing constraint, measured, limit, and direction.
    - If compliant but relative margin < ``tight_margin_ratio`` (default 1%,
      adjustable via parameter), emits a ``warning`` asking for more design
      margin or higher-precision values.
    - If no matching line or no parseable ``(measured, limit, direction)``
      pair is found, emits an ``error`` (unverified hard constraint).
    """
    wanted = [c for c in constraints if c and c.strip()]
    errors: list[str] = []
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []
    if not wanted:
        return {"errors": errors, "warnings": warnings, "checks": checks}

    lines: list[str] = []
    for text in texts:
        lines.extend(_data_lines(text or ""))

    profiles = [_constraint_profile(c) for c in wanted]
    snake_counts: dict[str, int] = {}
    kw_counts: dict[str, int] = {}
    for p in profiles:
        for s in p["snakes"]:
            snake_counts[s] = snake_counts.get(s, 0) + 1
        for w in p["keywords"]:
            kw_counts[w] = kw_counts.get(w, 0) + 1
    shared_snakes = {s for s, n in snake_counts.items() if n >= 2}
    shared_kws = {w for w, n in kw_counts.items() if n >= 2}

    line_norms = [_norm(ln) for ln in lines]
    line_codes = [set(_code_ids(ln)) for ln in lines]
    line_qtys = [_extract_quantities(ln) for ln in lines]

    missing_evidence: list[str] = []

    for c_idx, constraint in enumerate(wanted):
        prof = profiles[c_idx]
        candidate_lines: list[str] = []
        for r_idx, ln in enumerate(lines):
            if _row_matches_profile(
                ln,
                line_norms[r_idx],
                line_codes[r_idx],
                line_qtys[r_idx],
                prof,
                shared_snakes,
                shared_kws,
            ):
                candidate_lines.append(ln)

        parsed_entry: dict[str, Any] | None = None
        for ln in candidate_lines:
            pair = _extract_pair_from_line(ln, constraint)
            if pair is None:
                continue
            m_val, m_unit, l_val, l_unit, direction = pair
            claimed = _extract_claimed_verdict(ln)
            res = _recompute_check(
                m_val, m_unit, l_val, l_unit, direction, tight_margin_ratio
            )
            parsed_entry = {
                "constraint": constraint,
                "measured": m_val,
                "measured_unit": m_unit,
                "limit": l_val,
                "limit_unit": l_unit,
                "direction": direction,
                "claimed_verdict": claimed,
                "line": ln.strip(),
                **res,
            }
            # Stop on first parseable check for this constraint unless it's a
            # pass and a later line fails — prefer reporting any failure.
            if not res["ok"]:
                break

        if parsed_entry is None:
            missing_evidence.append(constraint)
            checks.append({
                "constraint": constraint,
                "status": "missing_evidence",
                "ok": False,
            })
            continue

        checks.append(parsed_entry)
        m_str = _fmt_qty(parsed_entry["measured"], parsed_entry["measured_unit"])
        l_str = _fmt_qty(parsed_entry["limit"], parsed_entry["limit_unit"])
        direction = parsed_entry["direction"]
        status = parsed_entry["status"]

        if status == "unit_mismatch":
            errors.append(
                f"hard-constraint recomputation blocked (unable to recompute "
                f"due to {parsed_entry['unit_error']}; refused blind numeric "
                f"comparison): constraint='{constraint}', measured={m_str}, "
                f"limit={l_str}, direction='{direction}'"
            )
        elif status == "fail_over_limit":
            claimed = parsed_entry["claimed_verdict"]
            if claimed == "pass":
                reason = "claimed PASS but exceeds/violates limit"
            elif claimed == "fail":
                reason = "violates limit (marked FAIL)"
            else:
                reason = "violates limit"
            errors.append(
                f"hard-constraint recomputation FAILED ({reason}): "
                f"constraint='{constraint}', measured={m_str}, "
                f"limit={l_str}, direction='{direction}'"
            )
        elif status == "direction_missing":
            warnings.append(
                "hard-constraint self-check has measured/limit pair but "
                "no inequality direction; add <=/>= so it can be "
                f"recomputed: constraint='{constraint}', "
                f"measured={m_str}, limit={l_str}"
            )
        elif status == "tight_margin":
            rel_pct = (parsed_entry["relative_margin"] or 0.0) * 100.0
            thresh_pct = tight_margin_ratio * 100.0
            warnings.append(
                f"hard-constraint tight margin warning "
                f"(relative margin {rel_pct:.3f}% < {thresh_pct:.2f}% threshold): "
                f"constraint='{constraint}', measured={m_str}, "
                f"limit={l_str}, direction='{direction}' — add design margin "
                f"or report higher-precision calculation"
            )

    if missing_evidence:
        errors.append(
            "hard-constraint self-check missing parseable measured-vs-limit "
            f"pair/direction for {len(missing_evidence)}/{len(wanted)} "
            "constraint(s): "
            + "; ".join(missing_evidence)
            + "; record one self-check row per constraint with measured value, "
            "inequality direction (<=, >=, not exceed, at least, ...), limit, "
            "and pass/fail"
        )

    return {"errors": errors, "warnings": warnings, "checks": checks}


def self_check_gaps(
    texts: Sequence[str],
    constraints: Sequence[str],
    *,
    tight_margin_ratio: float = DEFAULT_TIGHT_MARGIN_RATIO,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Return error gaps when hard constraints fail recomputation or lack pairs.

    Backward-compatible with ``ple.solve._fix4_gaps``: returns only repair-
    triggering ``errors``. Pass ``warnings_out=[]`` (or call
    ``self_check_report``) to inspect tight-margin warnings.
    """
    report = self_check_report(
        texts,
        constraints,
        tight_margin_ratio=tight_margin_ratio,
    )
    if warnings_out is not None:
        warnings_out.extend(report["warnings"])
    return report["errors"]


def structure_gaps(
    path: str,
    fmt: str,
    required_sections: Sequence[str],
    extracted: Mapping[str, Any],
    *,
    verification: str = "",
) -> list[str]:
    """Gap when declared headers/sheets/sections/JSON are absent."""
    sections = [s for s in required_sections if s and s.strip()]
    if extracted.get("error"):
        # Unreadable container: format checks elsewhere judge it;
        # structure cannot be assessed, do not invent a gap.
        return []
    text = str(extracted.get("text") or "")
    gaps: list[str] = []
    fmt = (fmt or "").lower().lstrip(".")
    if fmt == "csv" and sections:
        header = [str(h) for h in extracted.get("header") or []]
        header_norm = {_norm(h) for h in header}
        missing = [s for s in sections if _norm(s) not in header_norm]
        if missing:
            gaps.append(
                f"deliverable {path} header row is missing declared "
                f"column(s): {', '.join(missing)} (found: "
                f"{', '.join(header[:30]) or 'none'}); use the exact "
                "declared header names in the first row")
        return gaps
    if fmt == "xlsx" and sections:
        sheets = [str(s) for s in extracted.get("sheets") or []]
        sheet_norm = {_norm(s) for s in sheets}
        text_norm = _norm(text)
        missing = []
        for section in sections:
            if _SNAKE_ID.fullmatch(section.strip().lower()):
                # Sheet-like names must be real sheets, not cell text:
                # verifiers look sheets up by name (T09 calc_book).
                if _norm(section) not in sheet_norm:
                    missing.append(section)
            elif _norm(section) not in text_norm:
                missing.append(section)
        if missing:
            gaps.append(
                f"deliverable {path} is missing declared sheet(s)/"
                f"section(s): {', '.join(missing)} (sheets found: "
                f"{', '.join(sheets) or 'none'}); create sheets with "
                "exactly the declared names")
        return gaps
    if sections and fmt in ("md", "markdown", "dxf", "ifc", "docx", "pptx"):
        text_norm = _norm(text)
        missing = [s for s in sections if _norm(s) not in text_norm]
        if missing:
            gaps.append(
                f"deliverable {path} is missing declared section(s): "
                + ", ".join(missing)
                + "; add each as a heading/section with that wording")
    if fmt in ("md", "markdown", "txt") and (
            "json" in verification.lower()
            or any("json" in s.lower() for s in sections)):
        blocks = re.findall(r"```json\s*(.*?)```", text, re.DOTALL)
        ok = False
        for block in blocks:
            try:
                json.loads(block)
                ok = True
            except (ValueError, TypeError):
                continue
        if not ok:
            gaps.append(
                f"deliverable {path} has no parseable ```json fenced "
                "block; add the required machine-readable JSON block "
                "exactly as declared")
    return gaps


def _row_amount(row: Sequence[Any]) -> float | None:
    for cell in reversed(list(row)):
        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
            return float(cell)
        if isinstance(cell, str):
            cleaned = cell.replace("$", "").replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                continue
    return None


def cost_consistency_gaps(
    extracted_by_path: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Gap when a declared total disagrees with its line items.

    Within one file (csv rows or xlsx sheet rows): a row labelled
    total/package/grand with an amount is the declared total; the
    other labelled amount rows are line items. Their sum must match
    the declared total (T09: $181,500 claimed vs $111,008 in the
    ledger the verifier read).
    """
    gaps: list[str] = []
    for path, extracted in extracted_by_path.items():
        row_groups: list[list[Sequence[Any]]] = []
        rows = extracted.get("rows") or []
        if rows:
            row_groups.append(rows)
        for sheet_rows in (extracted.get("sheet_rows") or {}).values():
            if sheet_rows:
                row_groups.append(sheet_rows)
        for group in row_groups:
            declared: float | None = None
            items: list[float] = []
            for row in group:
                if not row:
                    continue
                label = " ".join(
                    str(c) for c in row if isinstance(c, str)).lower()
                amount = _row_amount(row)
                if amount is None or not label.strip():
                    continue
                if re.search(r"\b(grand\s+)?total\b|package\s+(cost|price|total)",
                             label):
                    declared = amount
                elif re.search(r"subtotal|header|amount|cost\s*$", label) \
                        and amount == 0:
                    continue
                else:
                    items.append(amount)
            if declared is None or len(items) < 3:
                continue
            total = sum(items)
            if abs(total - declared) > max(1.0, abs(declared) * 0.02):
                gaps.append(
                    f"cost inconsistency in {path}: declared total "
                    f"{declared:,.2f} but line items sum to "
                    f"{total:,.2f}; make the total equal the sum of "
                    "its ledger line items (one cost basis everywhere)")
    return gaps
