"""Tests for ple.plan_schema (WP2-1).

Uses the shared fake_session scaffold: dummy model credentials are set
before any ple module is imported, and no real key is ever read here.
"""

import json
import unittest

import fake_session

fake_session.ensure_env()

from ple.plan_schema import (  # noqa: E402
    FORMATS,
    PLAN_JSON_INSTRUCTION,
    Deliverable,
    TaskPlan,
    parse_plan,
    render_plan,
    repair_prompt,
    validate_plan,
)

VALID = {
    "task_id": "T27",
    "deliverables": [
        {
            "path": "output/memo.pdf",
            "format": "pdf",
            "required_sections": ["Summary", "Calculations"],
            "verification": "Recompute the shear with independent code",
            "source_files": ["task/drawing.pdf"],
        },
        {
            "path": "output/results.xlsx",
            "format": "XLSX",
            "required_sections": ["Results"],
            "verification": "Open the workbook and check every cell",
        },
    ],
    "method": "Compute diaphragm shear per the code, then verify.",
    "assumptions": ["Wind load acts on the full roof area."],
    "unresolved_questions": ["Is the parapet included in the area?"],
}


def fenced(data):
    return "Some intro text.\n\n```json\n" + json.dumps(data) + "\n```\n"


class TestValidatePlan(unittest.TestCase):
    def test_valid_plan_passes(self):
        self.assertEqual(validate_plan(VALID), [])

    def test_non_dict_rejected(self):
        for bad in (None, [], "plan", 42):
            self.assertEqual(len(validate_plan(bad)), 1)

    def test_missing_or_empty_deliverables(self):
        for bad in ({}, {"deliverables": []}, {"deliverables": "nope"}):
            self.assertIn(
                "deliverables must be a non-empty list", validate_plan(bad)
            )

    def test_bad_paths(self):
        for bad_path in ("", "../escape.pdf", "/absolute.pdf",
                         "a/b/../../escape.pdf", "bad\0path.pdf"):
            data = json.loads(json.dumps(VALID))
            data["deliverables"][0]["path"] = bad_path
            self.assertNotEqual(
                validate_plan(data), [], f"path {bad_path!r} must fail"
            )

    def test_duplicate_path(self):
        data = json.loads(json.dumps(VALID))
        data["deliverables"][1]["path"] = data["deliverables"][0]["path"]
        errors = validate_plan(data)
        self.assertTrue(any("duplicate" in e for e in errors))

    def test_bad_format(self):
        data = json.loads(json.dumps(VALID))
        data["deliverables"][0]["format"] = "exe"
        errors = validate_plan(data)
        self.assertTrue(any("format" in e for e in errors))

    def test_format_case_insensitive(self):
        data = json.loads(json.dumps(VALID))
        data["deliverables"][0]["format"] = "PDF"
        self.assertEqual(validate_plan(data), [])

    def test_missing_verification(self):
        for value in (None, "", "   "):
            data = json.loads(json.dumps(VALID))
            data["deliverables"][0]["verification"] = value
            errors = validate_plan(data)
            self.assertTrue(
                any("verification" in e for e in errors), repr(value)
            )
        data = json.loads(json.dumps(VALID))
        del data["deliverables"][0]["verification"]
        self.assertTrue(
            any("verification" in e for e in validate_plan(data))
        )

    def test_bad_required_sections(self):
        for value in ([], ["ok", ""], ["ok", 3], "Summary", None):
            data = json.loads(json.dumps(VALID))
            data["deliverables"][0]["required_sections"] = value
            self.assertNotEqual(
                validate_plan(data), [], f"sections {value!r} must fail"
            )

    def test_non_dict_deliverable(self):
        data = json.loads(json.dumps(VALID))
        data["deliverables"][0] = "not an object"
        self.assertNotEqual(validate_plan(data), [])

    def test_bad_optional_fields(self):
        data = json.loads(json.dumps(VALID))
        data["method"] = 7
        self.assertTrue(any("method" in e for e in validate_plan(data)))
        data = json.loads(json.dumps(VALID))
        data["assumptions"] = "just one"
        self.assertTrue(
            any("assumptions" in e for e in validate_plan(data))
        )
        data = json.loads(json.dumps(VALID))
        data["unresolved_questions"] = [1]
        self.assertTrue(
            any("unresolved_questions" in e for e in validate_plan(data))
        )


class TestParsePlan(unittest.TestCase):
    def test_valid_fenced_plan(self):
        plan, errors = parse_plan(fenced(VALID))
        self.assertEqual(errors, [])
        self.assertIsInstance(plan, TaskPlan)
        self.assertEqual(plan.task_id, "T27")
        self.assertEqual(len(plan.deliverables), 2)
        self.assertEqual(plan.deliverables[0].path, "output/memo.pdf")
        self.assertEqual(plan.deliverables[0].format, "pdf")
        self.assertEqual(
            plan.deliverables[0].required_sections,
            ["Summary", "Calculations"],
        )
        self.assertEqual(
            plan.deliverables[0].source_files, ["task/drawing.pdf"]
        )
        # Format is normalised to lower case.
        self.assertEqual(plan.deliverables[1].format, "xlsx")
        self.assertEqual(plan.deliverables[1].source_files, [])
        self.assertEqual(plan.method, VALID["method"])
        self.assertEqual(plan.assumptions, VALID["assumptions"])
        self.assertEqual(
            plan.unresolved_questions, VALID["unresolved_questions"]
        )

    def test_plain_json_without_fence(self):
        plan, errors = parse_plan(json.dumps(VALID))
        self.assertEqual(errors, [])
        self.assertIsInstance(plan, TaskPlan)
        self.assertEqual(len(plan.deliverables), 2)

    def test_defaults_when_optional_fields_absent(self):
        minimal = {"deliverables": [dict(VALID["deliverables"][0])]}
        plan, errors = parse_plan(json.dumps(minimal))
        self.assertEqual(errors, [])
        self.assertEqual(plan.method, "")
        self.assertEqual(plan.assumptions, [])
        self.assertEqual(plan.unresolved_questions, [])
        self.assertIsNone(plan.task_id)

    def test_bad_json(self):
        plan, errors = parse_plan("```json\n{not json\n```")
        self.assertIsNone(plan)
        self.assertEqual(len(errors), 1)
        self.assertIn("JSON", errors[0])

    def test_bad_json_without_fence(self):
        plan, errors = parse_plan("{oops")
        self.assertIsNone(plan)
        self.assertNotEqual(errors, [])

    def test_invalid_plan_returns_errors(self):
        data = json.loads(json.dumps(VALID))
        data["deliverables"][0]["format"] = "exe"
        plan, errors = parse_plan(fenced(data))
        self.assertIsNone(plan)
        self.assertTrue(any("format" in e for e in errors))

    def test_non_object_json(self):
        plan, errors = parse_plan("[1, 2, 3]")
        self.assertIsNone(plan)
        self.assertEqual(errors, ["plan must be a JSON object"])

    def test_first_fence_wins(self):
        text = fenced(VALID) + "\n```json\n{\"deliverables\": []}\n```\n"
        plan, errors = parse_plan(text)
        self.assertEqual(errors, [])
        self.assertEqual(len(plan.deliverables), 2)


class TestRenderPlan(unittest.TestCase):
    def test_contains_every_path_and_section(self):
        plan, _ = parse_plan(fenced(VALID))
        text = render_plan(plan)
        for item in plan.deliverables:
            self.assertIn(item.path, text)
            self.assertIn(item.format, text)
            for section in item.required_sections:
                self.assertIn(section, text)
            self.assertIn(item.verification, text)
        self.assertIn(plan.method, text)
        for entry in plan.assumptions + plan.unresolved_questions:
            self.assertIn(entry, text)

    def test_empty_optional_sections_rendered(self):
        plan = TaskPlan(deliverables=[
            Deliverable(
                path="out/report.md", format="md",
                required_sections=["Results"],
                verification="Read it back",
            )
        ])
        text = render_plan(plan)
        self.assertIn("out/report.md", text)
        self.assertIn("Results", text)
        self.assertIn("(none)", text)


class TestPrompts(unittest.TestCase):
    def test_plan_json_instruction(self):
        self.assertIn("```json", PLAN_JSON_INSTRUCTION)
        self.assertIn("unresolved_questions", PLAN_JSON_INSTRUCTION)
        self.assertIn("never guess", PLAN_JSON_INSTRUCTION.lower())
        self.assertIn("deliverables", PLAN_JSON_INSTRUCTION)
        for fmt in sorted(FORMATS):
            self.assertIn(fmt, PLAN_JSON_INSTRUCTION)

    def test_repair_prompt_mentions_every_error(self):
        errors = ["deliverables[0].format must be one of ...: 'exe'",
                  "duplicate deliverable path: 'output/memo.pdf'"]
        text = repair_prompt(errors)
        for error in errors:
            self.assertIn(error, text)
        self.assertIn("```json", text)
        self.assertIn("unresolved_questions", text)


class TestPhase3Fields(unittest.TestCase):
    """Rev 3.0 section 6.2 fields: optional, validated when present."""

    def _full(self):
        data = dict(VALID)
        data.update({
            "discipline": "structural",
            "objective": "Check the roof diaphragm for wind.",
            "constraints": ["roof opening of 800 sf must be deducted"],
            "inputs": ["wind.pdf", "diaphragm_plan.dxf"],
            "governing_standard": "ASCE/SEI 7-16",
            "unit_system": "us",
            "risk_level": "high",
            "work_items": [
                {"id": "W1", "title": "Parse inputs and freeze parameters",
                 "description": "Read the task files into the ledger."},
                {"id": "W2", "title": "Compute per-scenario shear",
                 "description": "One value per scenario.",
                 "depends_on": ["W1"]},
            ],
            "verification_plan": [
                {"key": "wind-pressure", "scope": "scenario"},
                {"key": "shear-check", "scope": "model"},
            ],
            "generation": {
                "outputs": [{
                    "path": "output/results.xlsx",
                    "format": "xlsx",
                    "title": "Results",
                    "tables": [{
                        "name": "shear",
                        "columns": ["Scenario", "Shear"],
                        "rows": [["S1", {"ledger": "parameters.shear"}]],
                    }],
                    "sections": [{
                        "title": "Results",
                        "text": "shear {ledger:parameters.shear}",
                    }],
                }]
            },
        })
        return data

    def test_full_plan_parses(self):
        plan, errors = parse_plan(fenced(self._full()))
        self.assertEqual(errors, [])
        self.assertEqual(plan.discipline, "structural")
        self.assertEqual(plan.unit_system, "us")
        self.assertEqual(plan.governing_standard, "ASCE/SEI 7-16")
        self.assertEqual(plan.risk_level, "high")
        self.assertEqual(len(plan.work_items), 2)
        self.assertEqual(plan.work_items[1]["depends_on"], ["W1"])
        self.assertEqual(
            [f["key"] for f in plan.verification_plan],
            ["wind-pressure", "shear-check"],
        )
        self.assertEqual(
            plan.generation["outputs"][0]["path"],
            "output/results.xlsx",
        )

    def test_old_plan_without_new_fields_still_parses(self):
        plan, errors = parse_plan(fenced(VALID))
        self.assertEqual(errors, [])
        self.assertEqual(plan.discipline, "unknown")
        self.assertIsNone(plan.unit_system)
        self.assertEqual(plan.work_items, [])
        self.assertEqual(plan.verification_plan, [])
        self.assertIsNone(plan.generation)

    def test_bad_discipline_rejected(self):
        data = self._full()
        data["discipline"] = "aerospace"
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any("discipline" in e for e in errors))

    def test_bad_unit_system_rejected(self):
        data = self._full()
        data["unit_system"] = "cgs"
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any("unit_system" in e for e in errors))

    def test_duplicate_work_item_id_rejected(self):
        data = self._full()
        data["work_items"] = [
            {"id": "W1", "title": "one"},
            {"id": "W1", "title": "two"},
        ]
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any("duplicate work item" in e for e in errors))

    def test_work_item_without_title_rejected(self):
        data = self._full()
        data["work_items"] = [{"id": "W1"}]
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any("title" in e for e in errors))

    def test_duplicate_verification_family_rejected(self):
        data = self._full()
        data["verification_plan"] = [
            {"key": "shear-check", "scope": "model"},
            {"key": "shear-check", "scope": "scenario"},
        ]
        _, errors = parse_plan(fenced(data))
        self.assertTrue(
            any("duplicate verification family" in e for e in errors))

    def test_generation_format_must_be_generatable(self):
        # pptx is a deliverable format but the generator cannot make it.
        data = self._full()
        data["generation"]["outputs"][0]["format"] = "pptx"
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any("generation.outputs[0].format" in e
                            for e in errors))

    def test_generation_path_must_be_relative(self):
        data = self._full()
        data["generation"]["outputs"][0]["path"] = "../escape.xlsx"
        _, errors = parse_plan(fenced(data))
        self.assertTrue(any(".." in e for e in errors))

    def test_generation_formats_match_generator(self):
        # The plan schema must not drift from the generator's formats.
        from ple.engineering.generate import FORMATS as GEN_FORMATS
        from ple.plan_schema import GENERATION_FORMATS
        self.assertEqual(set(GEN_FORMATS), set(GENERATION_FORMATS))

    def test_render_shows_new_fields(self):
        plan, _ = parse_plan(fenced(self._full()))
        text = render_plan(plan)
        self.assertIn("structural", text)
        self.assertIn("ASCE/SEI 7-16", text)
        self.assertIn("us", text)
        self.assertIn("W1", text)
        self.assertIn("wind-pressure", text)
        self.assertIn("output/results.xlsx", text)

    def test_instruction_describes_new_fields(self):
        self.assertIn("work_items", PLAN_JSON_INSTRUCTION)
        self.assertIn("verification_plan", PLAN_JSON_INSTRUCTION)
        self.assertIn("unit_system", PLAN_JSON_INSTRUCTION)
        self.assertIn("generation", PLAN_JSON_INSTRUCTION)
        self.assertIn("never convert to SI first", PLAN_JSON_INSTRUCTION)


if __name__ == "__main__":
    unittest.main()
