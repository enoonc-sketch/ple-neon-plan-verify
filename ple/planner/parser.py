# ple/planner/parser.py
from __future__ import annotations

import re
from dataclasses import dataclass, field

ACTION_VERB_PATTERN = re.compile(
    r"\b(verify|review|audit|check|calculate|compute|compare|evaluate|inspect|"
    r"validate|generate|produce|deliver|recommend|approve|reject|hold)\b|"
    r"(核对|复核|审查|校核|验算|对比|计算|评估|生成|出具|放行|否决|整改)",
    re.IGNORECASE,
)

STANDARD_PATTERN = re.compile(
    r"\b("
    r"FHWA-[A-Z]{2,4}-\d{2}-\d{3}|"
    r"NAVFAC\s+DM\s*7\.0[12]|"
    r"AISC\s+360(?:-\d{2})?|"
    r"ACI\s+318(?:-\d{2})?|"
    r"OSHA\s+29\s+CFR\s+1926(?:\s+Subpart\s+[A-Z])?|"
    r"USS\s+Steel\s+Sheet\s+Piling(?:\s+Manual)?|"
    r"ASCE\s+7(?:-\d{2})?"
    r")\b",
    re.IGNORECASE,
)

FILE_PATTERN = re.compile(
    r"\b[\w\-/]+\.(?:pdf|docx|xlsx|csv|json|dxf|py|md|txt)\b",
    re.IGNORECASE,
)

CONSTRAINT_PATTERN = re.compile(
    r"(FS[_\w]*\s*(?:>=|≥|>)\s*\d+(?:\.\d+)?(?:[-–]\d+(?:\.\d+)?)?|"
    r"DCR\s*(?:<=|≤|<)\s*\d+(?:\.\d+)?|"
    r"(?:>=|≥|<=|≤)\s*\d+(?:\.\d+)?\s*(?:m|mm|ft|in|kPa|psf|MPa|ksi|deg|°))",
    re.IGNORECASE,
)

FORMAT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pdf": (".pdf", "pdf"),
    "docx": (".docx", "word"),
    "xlsx": (".xlsx", "excel", "spreadsheet"),
    "json": (".json", "schema"),
    "md": (".md", "markdown", "报告", "report"),
}


@dataclass(frozen=True)
class ParsedInstruction:
    verbs: list[str] = field(default_factory=list)
    objects: list[str] = field(default_factory=list)
    standards: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    discipline_hint: str = "general"


def parse_instruction(instruction: str) -> ParsedInstruction:
    """Extract verbs, domain objects, standards, files, formats, and quantitative constraints."""
    verbs = sorted({m.group(0).lower() for m in ACTION_VERB_PATTERN.finditer(instruction)})
    standards = sorted({re.sub(r"\s+", " ", m.group(0)).strip() for m in STANDARD_PATTERN.finditer(instruction)})
    files = sorted({m.group(0) for m in FILE_PATTERN.finditer(instruction)})
    constraints = sorted({m.group(0).strip() for m in CONSTRAINT_PATTERN.finditer(instruction)})

    lowered = instruction.lower()
    formats = [
        fmt for fmt, keys in FORMAT_KEYWORDS.items()
        if any(k in lowered for k in keys)
    ]

    object_candidates = [
        "shoring", "excavation", "sheet pile", "soldier pile", "strut", "waler",
        "anchor", "seepage", "piping", "heave", "uplift", "boussinesq", "lagging",
        "支护", "基坑", "锚杆", "支撑", "围檩", "渗流", "管涌", "隆起", "突涌", "滑弧",
    ]
    objects = [obj for obj in object_candidates if obj in lowered]

    discipline_hint = "geotechnical_structural" if (
        any(k in lowered for k in ("shoring", "excavation", "支护", "基坑", "piping", "heave"))
    ) else "general"

    return ParsedInstruction(
        verbs=verbs,
        objects=objects,
        standards=standards,
        files=files,
        formats=formats,
        constraints=constraints,
        discipline_hint=discipline_hint,
    )
