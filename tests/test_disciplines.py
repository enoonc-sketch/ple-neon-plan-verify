"""Tests for ple.engineering.disciplines (Rev 3.0 section 2.3 P1, M-08).

Checks the playbook contract only: no formulas, no numeric constants,
no task-specific values, and a generic playbook for anything unknown.
"""

import unittest

import fake_session

fake_session.ensure_env()

from ple.engineering import disciplines  # noqa: E402

ALL_SIX = (
    "structural", "civil", "electrical", "mechanical", "mixed",
    "unknown",
)

WIND_KINDS = (
    "set-out/geometry",
    "catalogue",
    "capacity-per-scenario",
    "agreement/re-analysis",
    "design-basis",
)


def walk(value):
    """Yields every (key, value) pair in a nested structure."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from walk(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from walk(item)


class TestAllDisciplinesPresent(unittest.TestCase):
    def test_all_six_disciplines(self):
        for name in ALL_SIX:
            playbook = disciplines.get_playbook(name)
            self.assertEqual(playbook["discipline"], name)
            self.assertIn("standards", playbook)
            self.assertIn("native_system_hints", playbook)
            self.assertIn("check_family_patterns", playbook)
            self.assertIn("independent_method_pairs", playbook)
            self.assertIn("verification_patterns", playbook)

    def test_disciplines_constant_matches(self):
        self.assertEqual(set(disciplines.DISCIPLINES), set(ALL_SIX))


class TestPatternShape(unittest.TestCase):
    def test_every_pattern_has_required_fields(self):
        for name in ALL_SIX:
            for pattern in disciplines.family_patterns(name):
                self.assertIsInstance(pattern["kind"], str)
                self.assertTrue(pattern["kind"])
                self.assertIn(pattern["scope"], ("model", "scenario"))
                self.assertIsInstance(pattern["title"], str)
                self.assertTrue(pattern["title"])
                self.assertIsInstance(pattern["evidence_needed"], list)
                self.assertTrue(pattern["evidence_needed"])
                for item in pattern["evidence_needed"]:
                    self.assertIsInstance(item, str)
                    self.assertTrue(item)
                self.assertIsInstance(pattern["typical_failures"], list)
                self.assertTrue(pattern["typical_failures"])
                for item in pattern["typical_failures"]:
                    self.assertIsInstance(item, str)

    def test_structural_patterns_grounded_in_wind_kinds(self):
        kinds = {p["kind"] for p in
                 disciplines.family_patterns("structural")}
        for kind in WIND_KINDS:
            self.assertIn(kind, kinds)

    def test_civil_has_foundation_and_settlement(self):
        kinds = {p["kind"] for p in disciplines.family_patterns("civil")}
        self.assertIn("foundation", kinds)
        self.assertIn("settlement", kinds)

    def test_electrical_has_load_short_circuit_and_cable(self):
        kinds = {p["kind"] for p in
                 disciplines.family_patterns("electrical")}
        self.assertIn("load", kinds)
        self.assertIn("short-circuit", kinds)
        self.assertIn("cable", kinds)

    def test_mechanical_has_equipment_thermal_and_piping(self):
        kinds = {p["kind"] for p in
                 disciplines.family_patterns("mechanical")}
        self.assertIn("equipment", kinds)
        self.assertIn("thermal", kinds)
        self.assertIn("piping", kinds)


class TestMethodPairs(unittest.TestCase):
    def test_pairs_are_materially_different_strings(self):
        for name in ALL_SIX:
            pairs = disciplines.method_pairs(name)
            self.assertTrue(pairs, name)
            for pair in pairs:
                self.assertEqual(len(pair), 2, (name, pair))
                first, second = pair
                self.assertIsInstance(first, str)
                self.assertIsInstance(second, str)
                self.assertTrue(first)
                self.assertTrue(second)
                self.assertNotEqual(first, second)
                self.assertNotIn(first.lower(), second.lower())
                self.assertNotIn(second.lower(), first.lower())


class TestNoFormulaLibrary(unittest.TestCase):
    def test_no_formulas_key_anywhere(self):
        for name in ALL_SIX:
            for key, _ in walk(disciplines.get_playbook(name)):
                self.assertNotEqual(key, "formulas", name)

    def test_no_numeric_constants_anywhere(self):
        for name in ALL_SIX:
            for key, value in walk(disciplines.get_playbook(name)):
                self.assertNotIsInstance(
                    value, (int, float),
                    f"{name}: numeric constant at {key!r}: {value!r}")

    def test_no_task_specific_values(self):
        for name in ALL_SIX:
            text = repr(disciplines.get_playbook(name))
            for marker in ("W01", "W02", "T27", "task_id"):
                self.assertNotIn(marker, text, name)


class TestUnknownDiscipline(unittest.TestCase):
    def test_unknown_returns_generic_playbook(self):
        generic = disciplines.get_playbook("unknown")
        for name in ("bogus", "", " ", "aerospace", "123", "!!!"):
            self.assertEqual(disciplines.get_playbook(name), generic,
                             name)
        # Normalisation: case and surrounding whitespace are ignored.
        self.assertEqual(disciplines.get_playbook("STRUCTURAL ")["discipline"],
                         "structural")
        self.assertEqual(disciplines.get_playbook("  Civil ")["discipline"],
                         "civil")

    def test_get_playbook_never_raises_for_any_string(self):
        for name in ("", " ", "STRUCTURAL", "Civil", "  mixed  ",
                     "bogus", "123", "x" * 500, "üñïçødé"):
            try:
                playbook = disciplines.get_playbook(name)
            except Exception as exc:  # noqa: BLE001 - must never raise
                self.fail(f"get_playbook({name!r}) raised {exc!r}")
            self.assertIsInstance(playbook, dict)
            self.assertIn("check_family_patterns", playbook)

    def test_get_playbook_never_raises_for_non_strings(self):
        for value in (None, 42, 3.5, ["structural"], {"x": 1}):
            playbook = disciplines.get_playbook(value)
            self.assertEqual(playbook["discipline"], "unknown")

    def test_helpers_agree_with_playbook(self):
        for name in ALL_SIX:
            playbook = disciplines.get_playbook(name)
            self.assertEqual(
                disciplines.family_patterns(name),
                playbook["check_family_patterns"])
            self.assertEqual(
                disciplines.method_pairs(name),
                playbook["independent_method_pairs"])
            self.assertEqual(
                disciplines.native_system_hints(name),
                playbook["native_system_hints"])

    def test_returned_playbook_is_a_copy(self):
        playbook = disciplines.get_playbook("structural")
        playbook["check_family_patterns"].append({"kind": "bogus"})
        playbook["standards"].append("bogus standard")
        fresh = disciplines.get_playbook("structural")
        self.assertNotIn({"kind": "bogus"},
                         fresh["check_family_patterns"])
        self.assertNotIn("bogus standard", fresh["standards"])


if __name__ == "__main__":
    unittest.main()
