"""Unit tests for dimensional quantities (Rev 3.0 section 11.2, 15.4).

Rev 3.0 section 15.4 Phase 3 requires 10 controlled examples and 10
unit-error negative examples. The controlled examples use hand-checked
conversions; the negatives prove the registry fails loudly instead of
silently producing a wrong number. Where pint defines the unit, the
registry is cross-checked against it; pint does not define the
engineering aliases ``psf`` / ``plf``, so those are cross-checked
against pint's compositional forms (``pound_force/foot**2``).
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.engineering import units  # noqa: E402
from ple.engineering.units import DimensionalError, Quantity  # noqa: E402


class TestControlledExamples(unittest.TestCase):
    """Ten controlled conversions with hand-checked expected values."""

    def test_01_mph_to_ms(self):
        self.assertAlmostEqual(units.convert(115, "mph", "m/s"),
                               51.4096, places=4)

    def test_02_psf_to_pa(self):
        self.assertAlmostEqual(units.convert(28.75, "psf", "Pa"),
                               1376.557445675, places=4)

    def test_03_kip_to_kn(self):
        self.assertAlmostEqual(units.convert(48.2, "kip", "kN"),
                               214.4043, places=4)

    def test_04_plf_to_n_per_m(self):
        self.assertAlmostEqual(units.convert(618.88, "plf", "N/m"),
                               9031.8746, places=2)

    def test_05_in_to_mm(self):
        self.assertAlmostEqual(units.convert(0.801, "in", "mm"),
                               20.3454, places=4)

    def test_06_kip_per_in_stiffness(self):
        self.assertAlmostEqual(units.convert(17.8, "kip/in", "N/m"),
                               3117257.667, places=0)

    def test_07_empirical_constant_binds_units(self):
        # qz = 0.00256 * V^2 with the constant in psf/mph^2 and V in mph.
        # The constant's units are part of the formula (Rev 3.0 11.2).
        const = units.parse_quantity("0.00256 psf/mph^2")
        wind = units.parse_quantity("115 mph")
        qz = const * wind ** 2
        self.assertAlmostEqual(qz.to("psf"), 33.856, places=3)
        qz.check(units.PRESSURE)

    def test_08_ft2_to_m2(self):
        self.assertAlmostEqual(units.convert(39600, "ft2", "m2"),
                               3678.960384, places=4)

    def test_09_temperature(self):
        self.assertAlmostEqual(units.convert(68, "degF", "degC"),
                               20.0, places=6)
        self.assertAlmostEqual(units.convert(20, "degC", "K"),
                               293.15, places=6)

    def test_10_hp_and_acre(self):
        self.assertAlmostEqual(units.convert(1, "hp", "W"),
                               745.699872, places=4)
        self.assertAlmostEqual(units.convert(1, "acre", "m2"),
                               4046.8564224, places=4)

    def test_quantity_arithmetic(self):
        total = Quantity(100, "ft") + Quantity(20, "ft")
        self.assertEqual(total.value, 120.0)
        moment = Quantity(10, "kip") * Quantity(20, "ft")
        self.assertAlmostEqual(moment.to("kN*m"), 271.164, places=3)
        self.assertEqual(Quantity(2, "") ** 2, Quantity(4, ""))


class TestPintCrossCheck(unittest.TestCase):
    """The stdlib registry agrees with pint where pint defines the unit."""

    def test_pint_mph(self):
        self.assertTrue(units.pint_check(115, "mph", "m/s"))

    def test_pint_kip(self):
        self.assertTrue(units.pint_check(48.2, "kip", "kN"))

    def test_pint_in(self):
        self.assertTrue(units.pint_check(0.801, "in", "mm"))

    def test_pint_psf_compositional(self):
        import pint
        ureg = pint.UnitRegistry()
        got = (28.75 * ureg("pound_force") / ureg("foot") ** 2
               ).to("pascal").magnitude
        self.assertAlmostEqual(
            got, units.convert(28.75, "psf", "Pa"), places=6)

    def test_pint_plf_compositional(self):
        import pint
        ureg = pint.UnitRegistry()
        got = (618.88 * ureg("pound_force") / ureg("foot")
               ).to("newton/meter").magnitude
        self.assertAlmostEqual(
            got, units.convert(618.88, "plf", "N/m"), places=4)

    def test_pint_missing_returns_none(self):
        # pint_check returns None only when pint is absent; it is
        # installed in the test venv, so a defined conversion is True.
        self.assertIs(units.pint_check(1, "m", "ft"), True)


class TestUnitErrorNegatives(unittest.TestCase):
    """Ten unit-error negatives: each must fail loudly, never silently."""

    def test_01_add_length_and_time(self):
        with self.assertRaises(DimensionalError):
            Quantity(5, "ft") + Quantity(3, "s")

    def test_02_convert_pressure_to_velocity(self):
        with self.assertRaises(DimensionalError):
            units.convert(28.75, "psf", "mph")

    def test_03_convert_length_to_mass(self):
        with self.assertRaises(DimensionalError):
            units.convert(10, "ft", "kg")

    def test_04_unknown_unit(self):
        with self.assertRaises(DimensionalError):
            units.parse_unit("furlong")

    def test_05_bare_number_si_mixup_is_wrong(self):
        # Dimensional checks catch only some errors (Rev 3.0 11.1).
        # The real failure mode is a BARE number: feeding the SI value
        # 51.4096 (m/s) into the mph-bound constant as if it were mph
        # gives 6.77 psf instead of 33.856 psf. Bound quantities do
        # the conversion correctly, which is why inputs must never be
        # stored as bare floats (Rev 3.0 11.2).
        bare_wrong = 0.00256 * 51.4096 ** 2
        self.assertAlmostEqual(bare_wrong, 6.766, places=2)
        const = units.parse_quantity("0.00256 psf/mph^2")
        bound = const * units.parse_quantity("51.4096 m/s") ** 2
        self.assertAlmostEqual(bound.to("psf"), 33.856, places=2)
        self.assertGreater(abs(bare_wrong - bound.to("psf")), 20)

    def test_06_line_load_to_pressure(self):
        with self.assertRaises(DimensionalError):
            units.convert(100, "kip/ft", "psf")

    def test_07_dimensionless_plus_length(self):
        with self.assertRaises(DimensionalError):
            Quantity(10, "") + Quantity(5, "ft")

    def test_08_wrong_power_dimension(self):
        # qz must be a pressure; psf/mph^2 * mph (not squared) is not.
        value = (units.parse_quantity("0.00256 psf/mph^2")
                 * units.parse_quantity("115 mph"))
        with self.assertRaises(DimensionalError):
            value.check(units.PRESSURE)

    def test_09_absolute_temperature_arithmetic(self):
        with self.assertRaises(DimensionalError):
            Quantity(20, "degC") * Quantity(2, "degC")

    def test_10_bad_quantity_text(self):
        with self.assertRaises(DimensionalError):
            units.parse_quantity("abc")

    def test_11_combined_temperature_units(self):
        with self.assertRaises(DimensionalError):
            units.parse_unit("K*degC")

    def test_12_bare_number_with_exponent(self):
        with self.assertRaises(DimensionalError):
            units.parse_unit("2^3")


class TestNativeSystem(unittest.TestCase):
    def test_us_codes(self):
        for standard in ("ASCE/SEI 7-16", "IBC 2021", "AISC 360",
                         "NEC 2023", "UFC 3-550-01"):
            self.assertEqual(units.native_system_for(standard), "us")

    def test_si_codes(self):
        for standard in ("Eurocode 1", "GB 50009", "ISO 2394"):
            self.assertEqual(units.native_system_for(standard), "si")

    def test_unknown_standard_is_none(self):
        self.assertIsNone(units.native_system_for("Some Random Code"))
        self.assertIsNone(units.native_system_for(""))
        self.assertIsNone(units.native_system_for(None))

    def test_format_value(self):
        self.assertEqual(units.format_value(28.7458, "psf"), "28.75 psf")
        self.assertEqual(units.format_value(0.00256, "psf/mph^2", 3),
                         "0.00256 psf/mph^2")


if __name__ == "__main__":
    unittest.main()
