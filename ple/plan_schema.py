"""Structured task plan (WP2-1).

The planner replies with one JSON object describing the deliverables it
intends to produce; this module validates that object, turns it into a
:class:`TaskPlan`, and renders it as Markdown the worker and verifier can
use directly.

Standard library only. No API keys or credentials live here or are ever
read here.
"""

import json
import re
from dataclasses import dataclass, field

FORMATS = {
    "pdf", "xlsx", "docx", "pptx", "csv", "md", "txt", "zip", "dxf",
    "ifc", "png", "json",
}

# Formats the programmatic generator supports (must match
# ``ple.engineering.generate.FORMATS``; see test_plan_schema).
GENERATION_FORMATS = {"xlsx", "docx", "dxf", "pdf", "json", "md", "txt",
                      "csv"}

# Rev 3.0 section 6.2: the disciplines a plan may name.
DISCIPLINES = {"structural", "civil", "electrical", "mechanical",
               "mixed", "unknown"}

RISK_LEVELS = {"low", "medium", "high", "unknown"}

UNIT_SYSTEMS = {"us", "si"}

_FENCE_RE = re.compile(r"```json\s*\n?(.*?)\n?```", re.DOTALL)
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass
class Deliverable:
    """One file the worker must produce, and how to check it."""

    path: str
    format: str
    required_sections: list[str]
    verification: str
    source_files: list[str] = field(default_factory=list)


@dataclass
class TaskPlan:
    """The planner's contract for one task session.

    The Rev 3.0 section 6.2 fields (``discipline`` through
    ``generation``) are all optional: an older plan that only lists
    deliverables still validates, and the run falls back to the
    single-conversation worker. When they are present they drive the
    staged flow in :mod:`ple.solve` -- work items run in fresh
    conversations with ledger checkpoints, and deliverables are
    generated from the ledger by the generation spec.
    """

    deliverables: list[Deliverable]
    method: str = ""
    assumptions: list[str] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    task_id: str | None = None
    discipline: str = "unknown"
    objective: str = ""
    constraints: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    work_items: list[dict] = field(default_factory=list)
    verification_plan: list[dict] = field(default_factory=list)
    risk_level: str = "unknown"
    unit_system: str | None = None
    governing_standard: str = ""
    generation: dict | None = None


def _is_non_empty_str(value):
    return isinstance(value, str) and value.strip() != ""


def _check_str_list(value, name, errors, *, non_empty_items):
    """Validates a ``list[str]`` field; returns the list or ``None``."""
    if not isinstance(value, list):
        errors.append(f"{name} must be a list of strings")
        return None
    if non_empty_items and not value:
        errors.append(f"{name} must not be empty")
        return None
    for item in value:
        if not isinstance(item, str):
            errors.append(f"{name} must be a list of strings")
            return None
        if non_empty_items and item.strip() == "":
            errors.append(f"{name} must not contain empty strings")
            return None
    return value


def _check_path(value, errors):
    if not isinstance(value, str) or value.strip() == "":
        errors.append("deliverable path must be a non-empty string")
        return
    if "\x00" in value:
        errors.append(f"deliverable path must not contain NUL: {value!r}")
    if value.startswith("/") or value.startswith("\\"):
        errors.append(f"deliverable path must be relative: {value!r}")
    if _DRIVE_RE.match(value):
        errors.append(f"deliverable path must be relative: {value!r}")
    segments = re.split(r"[/\\]", value)
    if ".." in segments:
        errors.append(f"deliverable path must not contain '..': {value!r}")


def _check_work_items(value, errors):
    """Validates the staged ``work_items`` list; returns it or ``None``."""
    if not isinstance(value, list):
        errors.append("work_items must be a list of objects")
        return None
    seen = set()
    for index, item in enumerate(value):
        where = f"work_items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        item_id = item.get("id")
        if not _is_non_empty_str(item_id):
            errors.append(f"{where}.id must be a non-empty string")
        elif item_id in seen:
            errors.append(f"duplicate work item id: {item_id!r}")
        else:
            seen.add(item_id)
        if not _is_non_empty_str(item.get("title")):
            errors.append(f"{where}.title must be a non-empty string")
        if "description" in item and not isinstance(
                item["description"], str):
            errors.append(f"{where}.description must be a string")
        if "depends_on" in item:
            _check_str_list(
                item["depends_on"], f"{where}.depends_on", errors,
                non_empty_items=False,
            )
    return value


def _check_verification_plan(value, errors):
    """Validates the ``verification_plan`` (check families) list."""
    if not isinstance(value, list):
        errors.append("verification_plan must be a list of objects")
        return None
    seen = set()
    for index, item in enumerate(value):
        where = f"verification_plan[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        key = item.get("key")
        if not _is_non_empty_str(key):
            errors.append(f"{where}.key must be a non-empty string")
        elif key in seen:
            errors.append(f"duplicate verification family: {key!r}")
        else:
            seen.add(key)
        if "scope" in item and not _is_non_empty_str(item.get("scope")):
            errors.append(f"{where}.scope must be a non-empty string")
    return value


def _check_generation(value, errors):
    """Validates the programmatic-generation spec (no bare numbers)."""
    if not isinstance(value, dict):
        errors.append("generation must be an object")
        return None
    outputs = value.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        errors.append("generation.outputs must be a non-empty list")
        return None
    for index, output in enumerate(outputs):
        where = f"generation.outputs[{index}]"
        if not isinstance(output, dict):
            errors.append(f"{where} must be an object")
            continue
        _check_path(output.get("path"), errors)
        fmt = output.get("format")
        if not isinstance(fmt, str) or fmt.strip() == "":
            errors.append(f"{where}.format must be a non-empty string")
        elif fmt.strip().lower() not in GENERATION_FORMATS:
            errors.append(
                f"{where}.format must be one of "
                f"{sorted(GENERATION_FORMATS)}: {fmt!r}"
            )
        if "title" in output and not isinstance(output["title"], str):
            errors.append(f"{where}.title must be a string")
        if "tables" in output and not isinstance(
                output["tables"], list):
            errors.append(f"{where}.tables must be a list")
        if "sections" in output:
            # Generation sections are objects ({title, text}), not the
            # plain strings a deliverable's required_sections are.
            sections = output["sections"]
            if not isinstance(sections, list):
                errors.append(f"{where}.sections must be a list")
            else:
                for sindex, section in enumerate(sections):
                    swhere = f"{where}.sections[{sindex}]"
                    if not isinstance(section, dict):
                        errors.append(f"{swhere} must be an object")
                        continue
                    if "title" in section and not isinstance(
                            section["title"], str):
                        errors.append(f"{swhere}.title must be a string")
                    if "text" in section and not isinstance(
                            section["text"], str):
                        errors.append(f"{swhere}.text must be a string")
    return value


def validate_plan(data: dict) -> list[str]:
    """Validates a parsed plan object.

    Args:
        data: The decoded JSON value (expected to be a dict).

    Returns:
        A list of error strings; empty means the plan is valid.
    """
    errors = []
    if not isinstance(data, dict):
        return ["plan must be a JSON object"]
    deliverables = data.get("deliverables")
    if not isinstance(deliverables, list) or not deliverables:
        errors.append("deliverables must be a non-empty list")
    else:
        seen_paths = set()
        for index, item in enumerate(deliverables):
            where = f"deliverables[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{where} must be an object")
                continue
            path = item.get("path")
            _check_path(path, errors)
            if isinstance(path, str) and path:
                if path in seen_paths:
                    errors.append(f"duplicate deliverable path: {path!r}")
                seen_paths.add(path)
            fmt = item.get("format")
            if not isinstance(fmt, str) or fmt.strip() == "":
                errors.append(f"{where}.format must be a non-empty string")
            elif fmt.strip().lower() not in FORMATS:
                errors.append(
                    f"{where}.format must be one of {sorted(FORMATS)}: "
                    f"{fmt!r}"
                )
            _check_str_list(
                item.get("required_sections"),
                f"{where}.required_sections", errors, non_empty_items=True,
            )
            if not _is_non_empty_str(item.get("verification")):
                errors.append(f"{where}.verification must be a non-empty "
                              "string")
            if "source_files" in item:
                _check_str_list(
                    item["source_files"], f"{where}.source_files", errors,
                    non_empty_items=False,
                )
    if "method" in data and not isinstance(data["method"], str):
        errors.append("method must be a string")
    if "assumptions" in data:
        _check_str_list(
            data["assumptions"], "assumptions", errors, non_empty_items=False,
        )
    if "unresolved_questions" in data:
        _check_str_list(
            data["unresolved_questions"], "unresolved_questions", errors,
            non_empty_items=False,
        )
    if "task_id" in data and data["task_id"] is not None and not isinstance(
        data["task_id"], str
    ):
        errors.append("task_id must be a string or null")
    if "discipline" in data:
        if not isinstance(data["discipline"], str) or \
                data["discipline"].strip().lower() not in DISCIPLINES:
            errors.append(
                f"discipline must be one of {sorted(DISCIPLINES)}: "
                f"{data['discipline']!r}"
            )
    if "objective" in data and not isinstance(data["objective"], str):
        errors.append("objective must be a string")
    if "constraints" in data:
        _check_str_list(
            data["constraints"], "constraints", errors,
            non_empty_items=False,
        )
    if "inputs" in data:
        _check_str_list(
            data["inputs"], "inputs", errors, non_empty_items=False,
        )
    if "work_items" in data:
        _check_work_items(data["work_items"], errors)
    if "verification_plan" in data:
        _check_verification_plan(data["verification_plan"], errors)
    if "risk_level" in data:
        if not isinstance(data["risk_level"], str) or \
                data["risk_level"].strip().lower() not in RISK_LEVELS:
            errors.append(
                f"risk_level must be one of {sorted(RISK_LEVELS)}: "
                f"{data['risk_level']!r}"
            )
    if "unit_system" in data:
        if data["unit_system"] is not None and (
            not isinstance(data["unit_system"], str)
            or data["unit_system"].strip().lower() not in UNIT_SYSTEMS
        ):
            errors.append(
                f"unit_system must be one of {sorted(UNIT_SYSTEMS)} "
                f"or null: {data['unit_system']!r}"
            )
    if "governing_standard" in data and not isinstance(
        data["governing_standard"], str
    ):
        errors.append("governing_standard must be a string")
    if "generation" in data and data["generation"] is not None:
        _check_generation(data["generation"], errors)
    return errors


def parse_plan(text: str) -> tuple[TaskPlan | None, list[str]]:
    """Extracts a :class:`TaskPlan` from the planner's reply.

    The first `````json`` fenced block wins; with no fence the whole
    reply is treated as JSON.

    Args:
        text: The planner's raw reply text.

    Returns:
        ``(plan, [])`` on success, ``(None, errors)`` otherwise.
    """
    if not isinstance(text, str):
        return None, ["plan text must be a string"]
    match = _FENCE_RE.search(text)
    raw = match.group(1) if match else text
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, [f"plan is not valid JSON: {exc}"]
    errors = validate_plan(data)
    if errors and isinstance(data, dict) and data.get("generation") is not None:
        # 2026-12-25: generation is optional, deliverables are the
        # contract. A bad generation spec (T15: outputs[0].format
        # 'zip', which the generator cannot produce) previously
        # rejected the WHOLE plan, so the run fell back to free text
        # and the delivery gate + final check were skipped entirely
        # (no gate/final log lines at all). Salvage: drop generation
        # outputs the generator cannot produce; if none survive (or
        # the spec is malformed in another way), drop the generation
        # spec and keep the structured plan.
        salvaged = dict(data)
        gen = data.get("generation")
        outputs = gen.get("outputs") if isinstance(gen, dict) else None
        kept = [
            o for o in outputs
            if isinstance(o, dict)
            and isinstance(o.get("format"), str)
            and o["format"].strip().lower() in GENERATION_FORMATS
        ] if isinstance(outputs, list) else []
        if kept and len(kept) < len(outputs):
            salvaged["generation"] = {**gen, "outputs": kept}
        else:
            salvaged["generation"] = None
        salvage_errors = validate_plan(salvaged)
        if not salvage_errors:
            data = salvaged
            errors = []
    if errors:
        return None, errors
    deliverables = [
        Deliverable(
            path=item["path"],
            format=item["format"].strip().lower(),
            required_sections=list(item["required_sections"]),
            verification=item["verification"],
            source_files=list(item.get("source_files") or []),
        )
        for item in data["deliverables"]
    ]
    return TaskPlan(
        deliverables=deliverables,
        method=data.get("method") or "",
        assumptions=list(data.get("assumptions") or []),
        unresolved_questions=list(data.get("unresolved_questions") or []),
        task_id=data.get("task_id"),
        discipline=(data.get("discipline") or "unknown").strip().lower(),
        objective=data.get("objective") or "",
        constraints=list(data.get("constraints") or []),
        inputs=list(data.get("inputs") or []),
        work_items=list(data.get("work_items") or []),
        verification_plan=list(data.get("verification_plan") or []),
        risk_level=(data.get("risk_level") or "unknown").strip().lower(),
        unit_system=(
            data.get("unit_system").strip().lower()
            if isinstance(data.get("unit_system"), str) else None
        ),
        governing_standard=data.get("governing_standard") or "",
        generation=data.get("generation"),
    ), []


def render_plan(plan: TaskPlan) -> str:
    """Renders a plan as Markdown for the worker and verifier.

    Args:
        plan: The validated plan.

    Returns:
        Markdown text: one section per deliverable (path, format,
        required sections, verification), then method, assumptions, and
        unresolved questions.
    """
    lines = ["# Task Plan"]
    if plan.task_id:
        lines.append(f"\nTask: {plan.task_id}")
    lines.append(f"\nDiscipline: {plan.discipline}")
    if plan.objective:
        lines.append(f"\nObjective: {plan.objective}")
    if plan.governing_standard:
        lines.append(f"\nGoverning standard: {plan.governing_standard}")
    if plan.unit_system:
        lines.append(f"\nUnit system: {plan.unit_system}")
    lines.append(f"\nRisk level: {plan.risk_level}")
    if plan.constraints:
        lines.append("\n## Constraints")
        lines.extend(f"- {entry}" for entry in plan.constraints)
    if plan.inputs:
        lines.append("\n## Inputs")
        lines.extend(f"- {entry}" for entry in plan.inputs)
    if plan.work_items:
        lines.append("\n## Work items (run in order, one fresh "
                     "conversation each)")
        for item in plan.work_items:
            lines.append(f"\n### {item.get('id')}: {item.get('title')}")
            if item.get("description"):
                lines.append(item["description"])
            if item.get("depends_on"):
                lines.append(
                    "- Depends on: " + ", ".join(item["depends_on"]))
    if plan.verification_plan:
        lines.append("\n## Verification plan (check families)")
        for family in plan.verification_plan:
            scope = family.get("scope") or ""
            lines.append(
                f"- {family.get('key')}"
                + (f" ({scope})" if scope else "")
            )
    if plan.generation:
        lines.append("\n## Generation")
        lines.append(
            "Deliverables are generated from the engineering ledger by "
            "the generation spec (no hand-typed numbers): "
            + ", ".join(
                output.get("path", "?")
                for output in plan.generation.get("outputs") or []
            )
        )
    for number, deliverable in enumerate(plan.deliverables, start=1):
        lines.append(f"\n## Deliverable {number}: {deliverable.path}")
        lines.append(f"- Format: {deliverable.format}")
        lines.append("- Required sections:")
        for section in deliverable.required_sections:
            lines.append(f"  - {section}")
        lines.append(f"- Verification: {deliverable.verification}")
        if deliverable.source_files:
            lines.append("- Source files:")
            for source in deliverable.source_files:
                lines.append(f"  - {source}")
    lines.append("\n## Method")
    lines.append(plan.method or "(not specified)")
    lines.append("\n## Assumptions")
    if plan.assumptions:
        lines.extend(f"- {entry}" for entry in plan.assumptions)
    else:
        lines.append("(none)")
    lines.append("\n## Unresolved questions")
    if plan.unresolved_questions:
        lines.extend(f"- {entry}" for entry in plan.unresolved_questions)
    else:
        lines.append("(none)")
    return "\n".join(lines) + "\n"


PLAN_JSON_INSTRUCTION = """Reply with ONLY one JSON object inside a single ```json fenced block, and \
nothing else. The object must follow this schema:

```json
{
  "task_id": "string or null",
  "discipline": "structural | civil | electrical | mechanical | mixed | unknown",
  "objective": "what the task asks for, in one sentence",
  "constraints": ["a hard limit the work must respect"],
  "inputs": ["a task input file or stated value"],
  "governing_standard": "the code or standard that governs the work, with edition",
  "unit_system": "us | si | null",
  "risk_level": "low | medium | high | unknown",
  "work_items": [
    {"id": "W1", "title": "what this stage does",
     "description": "inputs, method, and what it must leave in the ledger",
     "depends_on": ["W0"]}
  ],
  "verification_plan": [
    {"key": "check family name", "scope": "scenario | model | deliverable | register"}
  ],
  "generation": {
    "outputs": [
      {"path": "relative/path/to/file.xlsx", "format": "xlsx",
       "title": "output title",
       "tables": [{"name": "table name", "columns": ["Scenario", "Shear"],
                   "rows": [["S1", {"ledger": "calculations[0].output.shear"}]]}],
       "sections": [{"title": "Results",
                     "text": "governing shear {ledger:calculations[0].output.shear}"}]}
    ]
  },
  "deliverables": [
    {
      "path": "relative/path/to/file.ext",
      "format": "pdf | xlsx | docx | pptx | csv | md | txt | zip | dxf | ifc | png | json",
      "required_sections": ["section name", "section name"],
      "verification": "how to check this deliverable is correct and complete",
      "source_files": ["task file this deliverable is based on"]
    }
  ],
  "method": "the calculation and checking method, in words",
  "assumptions": ["anything you had to assume"],
  "unresolved_questions": ["anything you could not determine from the task files"]
}
```

Rules: "path" must be a relative path (no "..", no leading "/"); "format" \
must be one of the listed formats, in lower case; every deliverable needs \
at least one required section and a verification method; paths must be \
unique. If you do not know a value, put the question in \
"unresolved_questions" — never guess a number, a dimension, or a result. \
"discipline" names the task's engineering discipline; "unit_system" is the \
unit system of the governing code ("us" for US codes such as ASCE, AISC, \
NEC, "si" for Eurocode, GB, ISO) — never convert to SI first when the \
governing code's constants bind its native units. "work_items" splits the \
work into stages that run in fresh conversations, each leaving its results \
in the engineering ledger; every scenario must be computed separately, \
never one constant across scenarios. "verification_plan" must enumerate \
every check family the task implies up front, so no family goes \
unregistered. In "generation", table cells are string labels or \
{"ledger": "<path>"} references only — a bare number anywhere in the \
generation spec is forbidden; every number in a deliverable comes from \
the ledger. The example above shows only placeholder field names, not \
real values."""


def repair_prompt(errors: list[str]) -> str:
    """Builds the user message asking the planner to fix its plan.

    Args:
        errors: The error strings from :func:`validate_plan` or
            :func:`parse_plan`.

    Returns:
        A user message listing each error and asking for a corrected
        JSON plan only.
    """
    lines = [
        "Your plan was rejected. Fix each error below and reply with only "
        "the corrected JSON plan in a single ```json fenced block:",
        "",
    ]
    for index, error in enumerate(errors, start=1):
        lines.append(f"{index}. {error}")
    lines.append("")
    lines.append(
        "Do not guess numbers or values you do not know; put anything "
        "unresolved in \"unresolved_questions\"."
    )
    return "\n".join(lines)
