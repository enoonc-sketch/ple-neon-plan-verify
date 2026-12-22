"""Dimensional quantities and unit systems (Rev 3.0 section 11.2, 11.3).

A standard-library registry of engineering units (SI and US customary)
with dimension-vector arithmetic. Every quantity is a value bound to a
unit and a dimension vector; adding quantities of different dimensions,
or comparing them, fails loudly instead of silently producing a wrong
number.

Native unit system (NEON finding, 2026-12-08): work in the unit system
of the governing code. US-code tasks (ASCE 7, IBC, AISC, NEC) bind
their empirical constants to mph / psf / kip / ft -- ``qz = 0.00256
Kz Kzt Kd Ke V^2`` only means anything when ``V`` is in mph and the
constant carries ``psf/mph^2``. Converting through SI and back loses
that binding. The registry therefore treats an empirical constant as a
quantity with its own units, and :func:`native_system_for` maps a
governing standard to its native system.

Pint is used only as an optional cross-check in tests, never at
runtime: the task container cannot be assumed to have it. The registry
below is the runtime authority.
"""

import math
import re

# Dimension vector order: (mass, length, time, current, temperature,
# amount, luminous intensity).
DIMLESS = (0, 0, 0, 0, 0, 0, 0)
LENGTH = (0, 1, 0, 0, 0, 0, 0)
MASS = (1, 0, 0, 0, 0, 0, 0)
TIME = (0, 0, 1, 0, 0, 0, 0)
FORCE = (1, 1, -2, 0, 0, 0, 0)
PRESSURE = (1, -1, -2, 0, 0, 0, 0)
VELOCITY = (0, 1, -1, 0, 0, 0, 0)
AREA = (0, 2, 0, 0, 0, 0, 0)
VOLUME = (0, 3, 0, 0, 0, 0, 0)
ENERGY = (1, 2, -2, 0, 0, 0, 0)
POWER = (1, 2, -3, 0, 0, 0, 0)
CURRENT = (0, 0, 0, 1, 0, 0, 0)
VOLTAGE = (1, 2, -3, -1, 0, 0, 0)
RESISTANCE = (1, 2, -3, -2, 0, 0, 0)
TEMPERATURE = (0, 0, 0, 0, 1, 0, 0)
FREQUENCY = (0, 0, -1, 0, 0, 0, 0)
LINE_LOAD = (1, 0, -2, 0, 0, 0, 0)  # force / length
FLOW = (0, 3, -1, 0, 0, 0, 0)  # volume / time


class DimensionalError(ValueError):
    """Raised when units do not match or an operation is not allowed."""


# name -> (factor to SI, dimension vector, offset to SI)
# Offset applies only to absolute temperatures: SI = value * factor + offset.
_UNITS = {
    # length
    "m": (1.0, LENGTH, 0.0),
    "cm": (0.01, LENGTH, 0.0),
    "mm": (0.001, LENGTH, 0.0),
    "km": (1000.0, LENGTH, 0.0),
    "ft": (0.3048, LENGTH, 0.0),
    "in": (0.0254, LENGTH, 0.0),
    "yd": (0.9144, LENGTH, 0.0),
    "mi": (1609.344, LENGTH, 0.0),
    # mass ("lb" is pound-mass; force in pounds is "lbf")
    "kg": (1.0, MASS, 0.0),
    "g": (0.001, MASS, 0.0),
    "lb": (0.45359237, MASS, 0.0),
    "slug": (14.59390294, MASS, 0.0),
    "t": (1000.0, MASS, 0.0),
    "tonne": (1000.0, MASS, 0.0),
    "mg": (1e-6, MASS, 0.0),
    # time
    "s": (1.0, TIME, 0.0),
    "min": (60.0, TIME, 0.0),
    "hr": (3600.0, TIME, 0.0),
    "day": (86400.0, TIME, 0.0),
    "h": (3600.0, TIME, 0.0),
    "ms": (0.001, TIME, 0.0),
    "week": (604800.0, TIME, 0.0),
    "yr": (31557600.0, TIME, 0.0),
    # force
    "N": (1.0, FORCE, 0.0),
    "kN": (1000.0, FORCE, 0.0),
    "lbf": (4.4482216152605, FORCE, 0.0),
    "kip": (4448.2216152605, FORCE, 0.0),
    "dyne": (1e-5, FORCE, 0.0),
    "MN": (1e6, FORCE, 0.0),
    "GN": (1e9, FORCE, 0.0),
    "mN": (0.001, FORCE, 0.0),
    # pressure
    "Pa": (1.0, PRESSURE, 0.0),
    "kPa": (1000.0, PRESSURE, 0.0),
    "MPa": (1e6, PRESSURE, 0.0),
    "psi": (6894.757293168, PRESSURE, 0.0),
    "ksi": (6894757.293168, PRESSURE, 0.0),
    "psf": (47.88025898, PRESSURE, 0.0),
    "ksf": (47880.25898, PRESSURE, 0.0),
    "bar": (1e5, PRESSURE, 0.0),
    "atm": (101325.0, PRESSURE, 0.0),
    "GPa": (1e9, PRESSURE, 0.0),
    "mPa": (0.001, PRESSURE, 0.0),
    "mbar": (100.0, PRESSURE, 0.0),
    "mmHg": (133.322387415, PRESSURE, 0.0),
    "inHg": (3386.389, PRESSURE, 0.0),
    # energy
    "J": (1.0, ENERGY, 0.0),
    "kJ": (1000.0, ENERGY, 0.0),
    "BTU": (1055.05585262, ENERGY, 0.0),
    "cal": (4.184, ENERGY, 0.0),
    "ft-lbf": (1.3558179483314004, ENERGY, 0.0),
    "MJ": (1e6, ENERGY, 0.0),
    "GJ": (1e9, ENERGY, 0.0),
    "Wh": (3600.0, ENERGY, 0.0),
    "kWh": (3.6e6, ENERGY, 0.0),
    "MWh": (3.6e9, ENERGY, 0.0),
    "therm": (105505585.262, ENERGY, 0.0),
    "Nm": (1.0, ENERGY, 0.0),
    # power
    "W": (1.0, POWER, 0.0),
    "kW": (1000.0, POWER, 0.0),
    "hp": (745.699872, POWER, 0.0),
    "MW": (1e6, POWER, 0.0),
    "GW": (1e9, POWER, 0.0),
    "mW": (0.001, POWER, 0.0),
    "VA": (1.0, POWER, 0.0),
    "MVA": (1e6, POWER, 0.0),
    "var": (1.0, POWER, 0.0),
    "kvar": (1000.0, POWER, 0.0),
    "Mvar": (1e6, POWER, 0.0),
    "BTUh": (1055.05585262 / 3600.0, POWER, 0.0),
    # velocity
    "mph": (0.44704, VELOCITY, 0.0),
    "km/h": (1.0 / 3.6, VELOCITY, 0.0),
    "knot": (0.514444, VELOCITY, 0.0),
    # area
    "m2": (1.0, AREA, 0.0),
    "cm2": (1e-4, AREA, 0.0),
    "mm2": (1e-6, AREA, 0.0),
    "ft2": (0.09290304, AREA, 0.0),
    "in2": (0.00064516, AREA, 0.0),
    "acre": (4046.8564224, AREA, 0.0),
    # volume
    "m3": (1.0, VOLUME, 0.0),
    "L": (0.001, VOLUME, 0.0),
    "ft3": (0.028316846592, VOLUME, 0.0),
    "in3": (1.6387064e-5, VOLUME, 0.0),
    "gal": (0.003785411784, VOLUME, 0.0),
    "mL": (1e-6, VOLUME, 0.0),
    "kL": (1.0, VOLUME, 0.0),
    # volumetric flow
    "cfm": (0.028316846592 / 60.0, FLOW, 0.0),
    "gpm": (0.003785411784 / 60.0, FLOW, 0.0),
    "lps": (0.001, FLOW, 0.0),
    # line load / shear flow / stiffness (force / length)
    "plf": (14.59390294, LINE_LOAD, 0.0),
    "klf": (14593.90294, LINE_LOAD, 0.0),
    # angle (dimensionless)
    "rad": (1.0, DIMLESS, 0.0),
    "deg": (math.pi / 180.0, DIMLESS, 0.0),
    # electric
    "A": (1.0, CURRENT, 0.0),
    "kA": (1000.0, CURRENT, 0.0),
    "mA": (0.001, CURRENT, 0.0),
    "V": (1.0, VOLTAGE, 0.0),
    "kV": (1000.0, VOLTAGE, 0.0),
    "mV": (0.001, VOLTAGE, 0.0),
    "ohm": (1.0, RESISTANCE, 0.0),
    "kohm": (1000.0, RESISTANCE, 0.0),
    "Hz": (1.0, FREQUENCY, 0.0),
    "kHz": (1000.0, FREQUENCY, 0.0),
    "kVA": (1000.0, POWER, 0.0),
    "MA": (1e6, CURRENT, 0.0),
    "MV": (1e6, VOLTAGE, 0.0),
    "MHz": (1e6, FREQUENCY, 0.0),
    "GHz": (1e9, FREQUENCY, 0.0),
    "Mohm": (1e6, RESISTANCE, 0.0),
    # dimensionless ratios
    "%": (0.01, DIMLESS, 0.0),
    "percent": (0.01, DIMLESS, 0.0),
    "ppm": (1e-6, DIMLESS, 0.0),
    # temperature
    "K": (1.0, TEMPERATURE, 0.0),
    "degC": (1.0, TEMPERATURE, 273.15),
    "degF": (5.0 / 9.0, TEMPERATURE, 255.3722222222222),
}

# Governing standard (matched case-insensitively, substring) -> native
# unit system. US codes bind their empirical constants to customary
# units; Eurocode / GB / ISO bind theirs to SI. Unknown standards
# return None: the planner must declare the system explicitly.
_NATIVE_SYSTEMS = (
    ("us", ("ASCE", "IBC", "AISC", "ACI", "NEC", "NFPA", "AWWA",
            "AASHTO", "UFC", "UFGS", "OSHA", "CFR", "ASTM", "AISI",
            "API", "IEEE")),
    ("si", ("EUROCODE", "EN ", "BS ", "GB", "ISO", "DIN", "JIS")),
)

BASE_UNITS = {
    "us": {"length": "ft", "force": "kip", "pressure": "psf",
           "line_load": "plf", "area": "ft2", "volume": "ft3",
           "velocity": "mph", "mass": "lb", "energy": "ft-lbf",
           "power": "hp", "temperature": "degF"},
    "si": {"length": "m", "force": "N", "pressure": "Pa",
           "line_load": "N/m", "area": "m2", "volume": "m3",
           "velocity": "m/s", "mass": "kg", "energy": "J",
           "power": "W", "temperature": "degC"},
}

# Spelled-out / symbol aliases -> canonical registry name. Lookup is
# case-sensitive first (MW != mW, MA != mA), then lower-cased for the
# spelled-out forms only.
_UNIT_ALIASES = {
    "°C": "degC", "°F": "degF", "Ω": "ohm", "ohm(s)": "ohm",
    "millimeter": "mm", "millimeters": "mm", "millimetre": "mm",
    "millimetres": "mm", "centimeter": "cm", "centimeters": "cm",
    "centimetre": "cm", "centimetres": "cm", "meter": "m",
    "meters": "m", "metre": "m", "metres": "m", "kilometer": "km",
    "kilometers": "km", "kilometre": "km", "kilometres": "km",
    "inch": "in", "inches": "in", "foot": "ft", "feet": "ft",
    "yard": "yd", "yards": "yd", "mile": "mi", "miles": "mi",
    "kilogram": "kg", "kilograms": "kg", "gram": "g", "grams": "g",
    "tonnes": "t", "metric_ton": "t", "pound": "lb", "pounds": "lb",
    "lbs": "lb", "kips": "kip", "newton": "N", "newtons": "N",
    "kilonewton": "kN", "kilonewtons": "kN", "pascal": "Pa",
    "pascals": "Pa", "kilopascal": "kPa", "kilopascals": "kPa",
    "megapascal": "MPa", "megapascals": "MPa", "millibar": "mbar",
    "millibars": "mbar", "watt": "W", "watts": "W",
    "kilowatt": "kW", "kilowatts": "kW", "megawatt": "MW",
    "megawatts": "MW", "volt": "V", "volts": "V",
    "kilovolt": "kV", "kilovolts": "kV", "amp": "A", "amps": "A",
    "ampere": "A", "amperes": "A", "kiloamp": "kA", "kiloamps": "kA",
    "kelvin": "K", "celsius": "degC", "fahrenheit": "degF",
    "second": "s", "seconds": "s", "sec": "s", "secs": "s",
    "minute": "min", "minutes": "min", "mins": "min",
    "hour": "hr", "hours": "hr", "hrs": "hr", "day(s)": "day",
    "days": "day", "liter": "L", "liters": "L", "litre": "L",
    "litres": "L", "hertz": "Hz", "ohms": "ohm",
    "percentage": "percent", "pct": "percent",
    "btu": "BTU", "btuh": "BTUh", "cfm": "cfm", "gpm": "gpm",
}


def _canonical_unit_name(name):
    """Maps an alias/symbol unit name to its registry name, or None."""
    if name in _UNITS:
        return name
    if name in _UNIT_ALIASES:
        return _UNIT_ALIASES[name]
    lowered = name.lower()
    if lowered in _UNIT_ALIASES:
        return _UNIT_ALIASES[lowered]
    return None


def _add_dims(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _scale_dims(a, n):
    return tuple(x * n for x in a)


_FACTOR_RE = re.compile(
    r"^\s*(?:(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*\*?\s*)?"
    r"([A-Za-z_%][A-Za-z0-9_/\-]*)?\s*(?:\^([+-]?\d+))?\s*$")


def _split_top_level(text):
    """Splits ``text`` on top-level ``*`` and ``/`` (depth 0).

    Returns a list alternating factors and operators, for example
    ``["psf", "/", "mph^2", "*", "(m/s)^2"]``. Parenthesised groups
    stay intact as single factors.
    """
    tokens, depth, current = [], 0, ""
    for char in text:
        if char == "(":
            depth += 1
            current += char
        elif char == ")":
            depth -= 1
            if depth < 0:
                raise DimensionalError(
                    f"unbalanced parentheses in unit {text!r}")
            current += char
        elif depth == 0 and char in "*/":
            tokens.append(current)
            tokens.append(char)
            current = ""
        else:
            current += char
    if depth != 0:
        raise DimensionalError(
            f"unbalanced parentheses in unit {text!r}")
    tokens.append(current)
    return [t.strip() for t in tokens if t.strip() != ""]


def parse_unit(expr):
    """Parses a unit expression into ``(factor, offset, dims)``.

    Supports products and quotients of named units with ``^``
    exponents (``"kip/in"``, ``"psf/mph^2"``, ``"N*m"``,
    ``"ft*lbf"``), parenthesised groups (``"(m/s)^2"``), and a
    leading numeric coefficient. A bare ``""`` or ``"1"`` is
    dimensionless. Offset (absolute-temperature) units cannot be
    combined with anything else.

    Raises:
        DimensionalError: When a unit name is unknown or the expression
            cannot be parsed.
    """
    if expr is None:
        raise DimensionalError("unit is None")
    text = str(expr).strip()
    # Symbol normalisation: superscripts, degree/ohm signs, middle dot,
    # unicode minus, and spaces around operators ("kW / m2").
    text = (text.replace("²", "2").replace("³", "3")
            .replace("°C", "degC").replace("°F", "degF")
            .replace("Ω", "ohm").replace("·", "*")
            .replace("−", "-").replace(" ", ""))
    if text in ("", "1", "-"):
        return 1.0, 0.0, DIMLESS
    factor, offset, dims = 1.0, 0.0, DIMLESS
    # A factor after "/" carries a negative exponent, after "*" (or at
    # the start) a positive one ("psf/mph^2*mph^2" comes out as "psf").
    tokens = _split_top_level(text)
    sign = 1
    seen = False
    for token in tokens:
        if token == "/":
            sign = -1
            continue
        if token == "*":
            sign = 1
            continue
        if token.startswith("("):
            group = re.match(r"^\((.*)\)(?:\^([+-]?\d+))?$", token,
                             re.DOTALL)
            if not group:
                raise DimensionalError(
                    f"cannot parse unit group {token!r} in {expr!r}")
            inner_factor, inner_offset, inner_dims = parse_unit(group[1])
            exp = int(group[2]) if group[2] else 1
            exp *= sign
            if inner_offset != 0.0:
                raise DimensionalError(
                    "absolute-temperature units cannot be combined: "
                    f"{expr!r}")
            factor *= inner_factor ** exp
            dims = _add_dims(dims, _scale_dims(inner_dims, exp))
            seen = True
            continue
        match = _FACTOR_RE.match(token)
        if not match or (not match.group(1) and not match.group(2)):
            raise DimensionalError(
                f"cannot parse unit piece {token!r} in {expr!r}")
        coeff = float(match.group(1)) if match.group(1) else 1.0
        name = match.group(2)
        exp = int(match.group(3)) if match.group(3) else 1
        exp *= sign
        if name is None:
            if exp != 1:
                raise DimensionalError(
                    f"a bare number cannot carry an exponent: {token!r}")
            factor *= coeff
            seen = True
            continue
        canonical = _canonical_unit_name(name)
        if canonical is None:
            raise DimensionalError(f"unknown unit {name!r} in {expr!r}")
        unit_factor, unit_dims, unit_offset = _UNITS[canonical]
        if unit_offset != 0.0:
            if sign != 1 or coeff != 1.0 or exp != 1 or seen \
                    or offset != 0.0:
                raise DimensionalError(
                    "absolute-temperature units cannot be combined: "
                    f"{expr!r}")
            offset = unit_offset
        factor *= coeff * (unit_factor ** exp)
        dims = _add_dims(dims, _scale_dims(unit_dims, exp))
        seen = True
    if not seen:
        raise DimensionalError(f"cannot parse unit {expr!r}")
    return factor, offset, dims


def convert(value, from_unit, to_unit):
    """Converts ``value`` from ``from_unit`` to ``to_unit``.

    Raises:
        DimensionalError: When the two units have different dimensions.
    """
    if from_unit == to_unit:
        parse_unit(from_unit)  # validate the unit even on a no-op
        return float(value)
    from_factor, from_offset, from_dims = parse_unit(from_unit)
    to_factor, to_offset, to_dims = parse_unit(to_unit)
    if from_dims != to_dims:
        raise DimensionalError(
            f"cannot convert {from_unit!r} ({from_dims}) to "
            f"{to_unit!r} ({to_dims})")
    si_value = float(value) * from_factor + from_offset
    return (si_value - to_offset) / to_factor


def native_system_for(governing_standard):
    """Maps a governing standard to its native unit system.

    Args:
        governing_standard: Standard or code name (for example
            ``"ASCE/SEI 7-16"`` or ``"Eurocode 1"``).

    Returns:
        ``"us"`` or ``"si"``, or ``None`` when the standard is unknown
        and the planner must declare the system explicitly.
    """
    if not governing_standard:
        return None
    name = str(governing_standard).upper()
    for system, markers in _NATIVE_SYSTEMS:
        for marker in markers:
            if marker in name:
                return system
    return None


class Quantity:
    """A value bound to a unit and a dimension vector.

    Arithmetic keeps the unit expression with the value (``kip * ft``
    stays ``kip*ft``), so a later :meth:`to` converts exactly. Adding
    or comparing quantities of different dimensions raises
    :class:`DimensionalError`. Absolute-temperature units cannot take
    part in arithmetic: use kelvin for temperature math.
    """

    def __init__(self, value, unit):
        self.value = float(value)
        self.unit = str(unit or "")
        self.factor, self.offset, self.dims = parse_unit(self.unit)

    @property
    def si_value(self):
        """The value expressed in SI base units."""
        return self.value * self.factor + self.offset

    def to(self, target_unit):
        """Returns the value expressed in ``target_unit``."""
        return convert(self.value, self.unit, target_unit)

    def check(self, dims):
        """Raises unless this quantity has dimension vector ``dims``."""
        if self.dims != dims:
            raise DimensionalError(
                f"{self.value} {self.unit!r} has dimensions {self.dims}, "
                f"expected {dims}")
        return True

    @property
    def is_dimensionless(self):
        return self.dims == DIMLESS

    def _combine(self, other, op):
        if isinstance(other, (int, float)):
            if op == "*":
                return Quantity(self.value * other, self.unit)
            if op == "/":
                return Quantity(self.value / other, self.unit)
            raise DimensionalError(
                "a bare number cannot be added to a quantity")
        if not isinstance(other, Quantity):
            return NotImplemented
        if self.offset != 0.0 or other.offset != 0.0:
            raise DimensionalError(
                "absolute-temperature quantities cannot take part in "
                "arithmetic; use kelvin")
        if op == "+":
            if self.dims != other.dims:
                raise DimensionalError(
                    f"cannot add {self.unit!r} to {other.unit!r}")
            return Quantity(self.value + other.to(self.unit), self.unit)
        if op == "-":
            if self.dims != other.dims:
                raise DimensionalError(
                    f"cannot subtract {other.unit!r} from {self.unit!r}")
            return Quantity(self.value - other.to(self.unit), self.unit)
        if op == "*":
            return Quantity(self.value * other.value,
                            _join_units(self.unit, other.unit, "*"))
        if op == "/":
            return Quantity(self.value / other.value,
                            _join_units(self.unit, other.unit, "/"))
        raise DimensionalError(f"unknown operation {op!r}")

    def __add__(self, other):
        return self._combine(other, "+")

    def __sub__(self, other):
        return self._combine(other, "-")

    def __mul__(self, other):
        return self._combine(other, "*")

    def __truediv__(self, other):
        return self._combine(other, "/")

    def __pow__(self, n):
        if self.offset != 0.0:
            raise DimensionalError(
                "absolute-temperature quantities cannot be powered")
        unit = self.unit if self.unit else "1"
        if unit == "1":
            return Quantity(self.value ** n, "")
        if "*" in unit or "/" in unit:
            unit = f"({unit})"
        return Quantity(self.value ** n, f"{unit}^{n}")

    def __eq__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        if self.dims != other.dims:
            return False
        return math.isclose(self.si_value, other.si_value,
                            rel_tol=1e-9, abs_tol=0.0)

    def __repr__(self):
        return f"Quantity({self.value!r}, {self.unit!r})"


def _join_units(left, right, op):
    """Joins two unit expressions, skipping an empty side."""
    if not left:
        return right
    if not right:
        return left
    return f"{left}{op}{right}"


_QUANTITY_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*)$",
    re.DOTALL)


def parse_quantity(text):
    """Parses ``"28.75 psf"`` or ``"0.00256 psf/mph^2"`` into a Quantity.

    The numeric part is required; the unit part may be empty
    (dimensionless). Raises :class:`DimensionalError` on bad input.
    """
    if isinstance(text, Quantity):
        return text
    match = _QUANTITY_RE.match(str(text))
    if not match:
        raise DimensionalError(f"cannot parse quantity {text!r}")
    return Quantity(float(match.group(1)), match.group(2).strip())


def format_value(value, unit, sig_figs=4):
    """Formats a value with units at the given significant figures.

    Results are formatted, not rounded into false precision: the
    caller picks ``sig_figs`` from the input data precision and the
    governing standard (Rev 3.0 section 11.5).
    """
    return f"{float(value):.{sig_figs}g} {unit}".strip()


def pint_check(value, from_unit, to_unit):
    """Cross-checks a conversion against pint, when pint is installed.

    Returns:
        ``True`` / ``False`` for agreement within 1e-6 relative, or
        ``None`` when pint is not importable. Used by tests only; the
        registry above is the runtime authority and never needs pint.
    """
    try:
        import pint
    except ImportError:
        return None
    ureg = pint.UnitRegistry()
    try:
        got = (float(value) * ureg(from_unit)).to(to_unit).magnitude
    except Exception:
        return False
    expected = convert(value, from_unit, to_unit)
    if expected == 0:
        return got == 0
    return abs(got - expected) <= 1e-6 * abs(expected)
