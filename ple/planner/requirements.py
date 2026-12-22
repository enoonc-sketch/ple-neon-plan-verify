"""Requirement compilation & plan coverage assembly layer (Rev 4.0 §8.2, §21.3).

Assembles:
    instruction -> ple.planner.parser.parse_instruction
                -> RequirementItem list + UnresolvedQuestion detection
                -> ple.quality.requirement_mapper.RequirementMapper
                -> PlanCoverageReport + block_plan_if gate.

Does NOT reimplement RequirementMapper; delegates mapping and verification
directly to the canonical RequirementMapper.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from ple.planner.parser import parse_instruction as _default_parse_instruction
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper

MANDATORY_KEYWORDS: Final[tuple[str, ...]] = (
    "must",
    "shall",
    "required",
    "mandatory",
    "必须",
    "应当",
    "不得",
    "严格",
)

# Heuristics for detecting missing critical specifications that the model
# MUST NOT silently invent (Rev 4.0 §8.2).
# Case-sensitive on purpose: with IGNORECASE the article "a" and the
# preposition "in" matched A/in, so MISSING_UNITS never fired on prose
# (unit audit). Single-letter units require their SI case, and "in"
# (inch) only counts next to a number.
_UNIT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:\b(?:mm|cm|km|ft|kg|lb|kN|MN|MPa|kPa|GPa|Pa|bar|psi|ksi|psf|ksf|"
    r"kip|kW|MW|GW|kVA|MVA|kA|kV|Hz|kHz|degC|degF|L/s|m3/s|m3/h|kg/m3|"
    r"CFM|GPM|cfm|gpm|kWh|tonne|USD|CNY)\b"
    r"|\d\s*(?:m|g|N|V|A|W|K|L|in|%|°C|°F)\b"
    r"|\b(?:SI|imperial|metric)\s+units?\b)",
)
_STANDARD_EDITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:19\d{2}|20\d{2}|Rev\.?\s*\d+(?:\.\d+)?|Ed\.?\s*\d+|v\d+(?:\.\d+)?|\d{4}版)",
    re.IGNORECASE,
)
_OUTPUT_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:[\w./-]+\.(?:py|json|csv|xlsx|docx|pdf|md|txt|ifc|fds|html|yaml|yml)\b|output/|deliverables/|artifacts/)",
    re.IGNORECASE,
)
_COMPOUND_SPLIT_MARKERS: Final[re.Pattern[str]] = re.compile(
    r"\b(?:and also|as well as|furthermore|in addition)\b|[;；]",
    re.IGNORECASE,
)

# Strong evidence for a parsed output format (see
# extract_requirements_from_parsed): the canonical parser maps bare
# words like "word" or "report" to a format, which over-matches.
_FORMAT_STRONG_EVIDENCE: Final[dict[str, tuple[str, ...]]] = {
    "pdf": (".pdf", "pdf"),
    "docx": (".docx", "word document", "word file", "microsoft word", "word format"),
    "xlsx": (".xlsx", "excel", "spreadsheet"),
    "json": (".json", "json"),
    "md": (".md", "markdown"),
}


@dataclass(frozen=True)
class RequirementItem:
    """Normalized requirement extracted from a parsed instruction."""

    req_id: str
    text: str
    mandatory: bool
    category: str  # deliverable | constraint | standard | format | verification
    source_span: str = ""
    target_hint: str = ""


@dataclass(frozen=True)
class UnresolvedQuestion:
    """Missing critical specification that must NOT be silently filled by a model."""

    code: str  # MISSING_OUTPUT_PATH | MISSING_UNITS | MISSING_STANDARD_EDITION | MISSING_REVIEW_TARGET
    question: str
    context: str = ""


@dataclass(frozen=True)
class PlanGateDecision:
    """Result of Rev 4.0 §8.2 block_plan_if(missing_mandatory_requirement_count > 0)."""

    blocked: bool
    missing_mandatory_requirement_count: int
    missing_mandatory_ids: tuple[str, ...]
    unresolved_questions: tuple[UnresolvedQuestion, ...]
    reason: str


@dataclass(frozen=True)
class RequirementCoverageReport:
    """Coverage and split-quality telemetry for compiled requirements."""

    parsed_instruction: Any
    requirements: tuple[RequirementItem, ...]
    mapped_requirement_ids: tuple[str, ...]
    unmapped_requirement_ids: tuple[str, ...]
    missing_mandatory_ids: tuple[str, ...]
    unresolved_questions: tuple[UnresolvedQuestion, ...]
    mandatory_omission_rate: float  # 强制要求漏项率
    mis_split_rate: float  # 错误拆分率
    coverage_ratio: float
    gate: PlanGateDecision
    mapper: Any  # Canonical RequirementMapper instance retained for VERIFY stage


def block_plan_if(
    condition: bool,
    *,
    missing_mandatory_ids: Sequence[str] = (),
    unresolved_questions: Sequence[UnresolvedQuestion] = (),
    reason: str = "",
) -> PlanGateDecision:
    """Rev 4.0 §8.2 plan-blocking gate: block_plan_if(missing_mandatory_requirement_count > 0)."""
    count = len(missing_mandatory_ids)
    effective_blocked = bool(condition)
    if effective_blocked and not reason:
        reason = (
            f"Plan blocked: {count} mandatory requirement(s) unmapped "
            f"({', '.join(missing_mandatory_ids)})"
        )
    elif not effective_blocked and not reason:
        reason = "Plan passed mandatory requirement coverage gate."
    return PlanGateDecision(
        blocked=effective_blocked,
        missing_mandatory_requirement_count=count,
        missing_mandatory_ids=tuple(missing_mandatory_ids),
        unresolved_questions=tuple(unresolved_questions),
        reason=reason,
    )


def _get_seq(obj: Any, attr: str) -> list[str]:
    val = getattr(obj, attr, None)
    if val is None and isinstance(obj, dict):
        val = obj.get(attr)
    if not val:
        return []
    if isinstance(val, str):
        return [val]
    return [str(x).strip() for x in val if str(x).strip()]


def _is_mandatory_text(text: str, default: bool = False) -> bool:
    low = text.lower()
    if any(kw in low for kw in MANDATORY_KEYWORDS):
        return True
    return default


def extract_requirements_from_parsed(
    instruction: str,
    parsed: Any,
) -> list[RequirementItem]:
    """Convert ParsedInstruction fields into a deterministic RequirementItem list."""
    items: list[RequirementItem] = []
    idx = 0

    def _add(text: str, *, mandatory: bool, category: str, target_hint: str = "") -> None:
        nonlocal idx
        cleaned = text.strip()
        if not cleaned:
            return
        idx += 1
        items.append(
            RequirementItem(
                req_id=f"REQ-{idx:03d}",
                text=cleaned,
                mandatory=mandatory,
                category=category,
                source_span=cleaned[:120],
                target_hint=target_hint,
            )
        )

    for c in _get_seq(parsed, "constraints"):
        _add(c, mandatory=True, category="constraint")

    for std in _get_seq(parsed, "standards"):
        _add(f"Comply with standard: {std}", mandatory=True, category="standard", target_hint=std)

    files = _get_seq(parsed, "files")
    formats = _get_seq(parsed, "formats")
    for f in files:
        _add(f"Produce or process file: {f}", mandatory=True, category="deliverable", target_hint=f)
    # FIX (local verification): the canonical parser's format detection
    # is keyword-based and over-matches ("word" in "reply with the word
    # done" yields a docx format). A format only becomes a mandatory
    # requirement when the instruction carries strong evidence for it
    # (a literal extension or an explicit format phrase); otherwise the
    # PLAN gate would block plans on phantom requirements.
    low_instruction = instruction.lower()
    for fmt in formats:
        evidence = _FORMAT_STRONG_EVIDENCE.get(fmt, ())
        if any(e in low_instruction for e in evidence):
            _add(f"Deliver output in format: {fmt}", mandatory=True, category="format", target_hint=fmt)

    objects = _get_seq(parsed, "objects")
    verbs = _get_seq(parsed, "verbs")
    if not items and (objects or verbs):
        for obj in objects or ["task_deliverable"]:
            verb = verbs[0] if verbs else "complete"
            _add(
                f"{verb} {obj}",
                mandatory=_is_mandatory_text(instruction, default=True),
                category="deliverable",
                target_hint=obj,
            )

    # Fallback: extract explicit imperative/mandatory lines not already captured
    if not items:
        for line in instruction.splitlines():
            s = line.strip(" -*\t")
            if len(s) >= 8 and _is_mandatory_text(s, default=False):
                _add(s, mandatory=True, category="constraint")

    return items


def detect_unresolved_questions(
    instruction: str,
    parsed: Any,
) -> list[UnresolvedQuestion]:
    """Detect missing final path, units, standard edition, or review target.

    Per Rev 4.0 §8.2, missing specs must be recorded here rather than silently
    invented by the model.
    """
    questions: list[UnresolvedQuestion] = []
    files = _get_seq(parsed, "files")
    standards = _get_seq(parsed, "standards")
    objects = _get_seq(parsed, "objects")
    verbs = [v.lower() for v in _get_seq(parsed, "verbs")]

    # 1. Final output path
    if not files and not _OUTPUT_PATH_PATTERN.search(instruction):
        questions.append(
            UnresolvedQuestion(
                code="MISSING_OUTPUT_PATH",
                question="Final deliverable output path/filename is not specified in the instruction.",
                context="Do not silently invent an output filename without confirming workspace convention.",
            )
        )

    # 2. Engineering units
    if not _UNIT_PATTERN.search(instruction):
        questions.append(
            UnresolvedQuestion(
                code="MISSING_UNITS",
                question="Required engineering unit system (e.g. SI mm/kN/MPa"
                " vs. Imperial) is not explicitly specified.",
                context="Confirm unit system from workspace input files before computation.",
            )
        )

    # 3. Standard edition / revision
    for std in standards:
        if not _STANDARD_EDITION_PATTERN.search(std) and not _STANDARD_EDITION_PATTERN.search(instruction):
            questions.append(
                UnresolvedQuestion(
                    code="MISSING_STANDARD_EDITION",
                    question=f"Edition/year for referenced standard '{std}' is not specified.",
                    context=std,
                )
            )
            break

    # 4. Review / audit target when review verbs are present without explicit object/file
    review_verbs = {"review", "audit", "verify", "check", "inspect", "审查", "核查", "校验"}
    if (review_verbs.intersection(verbs) or any(w in instruction.lower() for w in review_verbs)) and not (
        objects or files
    ):
        questions.append(
            UnresolvedQuestion(
                code="MISSING_REVIEW_TARGET",
                question="Instruction requests a review/audit but does not name the target artifact or system.",
                context="Identify exact review target before executing verification.",
            )
        )

    return questions


def compute_mis_split_rate(requirements: Sequence[RequirementItem]) -> float:
    """Compute erroneous split rate (错误拆分率): malformed/duplicate/unsplit items."""
    if not requirements:
        return 0.0
    seen: set[str] = set()
    bad = 0
    for req in requirements:
        norm = re.sub(r"\s+", " ", req.text.strip().lower())
        is_too_short = len(norm) < 6
        is_duplicate = norm in seen
        is_compound = bool(_COMPOUND_SPLIT_MARKERS.search(req.text)) and len(req.text) > 120
        seen.add(norm)
        if is_too_short or is_duplicate or is_compound:
            bad += 1
    return round(bad / len(requirements), 4)


def _extract_plan_targets(plan: Any) -> list[dict[str, str]]:
    """Extract deliverables and work_item verification descriptions from a TaskPlan."""
    targets: list[dict[str, str]] = []
    if plan is None:
        return targets

    deliverables = getattr(plan, "deliverables", None)
    if deliverables is None and isinstance(plan, dict):
        deliverables = plan.get("deliverables", [])
    for d in deliverables or []:
        path = getattr(d, "path", None) or (d.get("path", "") if isinstance(d, dict) else "")
        desc = getattr(d, "description", None) or (d.get("description", "") if isinstance(d, dict) else "")
        ver = getattr(d, "verification", None) or (d.get("verification", "") if isinstance(d, dict) else "")
        # P4 fix: required_sections/format are part of what a
        # deliverable covers; omitting them made the gate blind to
        # requirements the plan did address (T24 pilot: 7 unmapped).
        sections = getattr(d, "required_sections", None)
        if sections is None and isinstance(d, dict):
            sections = d.get("required_sections", [])
        fmt = getattr(d, "format", None) or (d.get("format", "") if isinstance(d, dict) else "")
        targets.append(
            {
                "kind": "deliverable",
                "id": str(path or desc or "deliverable"),
                "text": f"{path} {desc} {ver} {fmt} {' '.join(map(str, sections or []))}".strip(),
                "path": str(path),
            }
        )
        # FIX (local verification): a file the instruction names may be
        # an INPUT the plan reads (source_files), not an output to
        # produce. Without these targets the PLAN gate blocked plans
        # whose instruction merely mentions an input file.
        sources = getattr(d, "source_files", None)
        if sources is None and isinstance(d, dict):
            sources = d.get("source_files", [])
        for src in sources or []:
            targets.append(
                {
                    "kind": "source_file",
                    "id": str(src),
                    "text": str(src),
                    "path": str(src),
                }
            )

    work_items = getattr(plan, "work_items", None)
    if work_items is None and isinstance(plan, dict):
        work_items = plan.get("work_items", [])
    for wi in work_items or []:
        wid = getattr(wi, "id", None) or (wi.get("id", "") if isinstance(wi, dict) else "")
        title = getattr(wi, "title", None) or getattr(wi, "description", None) or (
            wi.get("title", wi.get("description", "")) if isinstance(wi, dict) else ""
        )
        ver = getattr(wi, "verification", None) or (wi.get("verification", "") if isinstance(wi, dict) else "")
        # P4 fix: the plan schema puts the substance in `description`
        # (work items have no `verification` field); dropping it left
        # only id+title as mapping surface.
        wdesc = getattr(wi, "description", None) or (
            wi.get("description", "") if isinstance(wi, dict) else ""
        )
        targets.append(
            {
                "kind": "work_item",
                "id": str(wid or title),
                "text": f"{wid} {title} {wdesc} {ver}".strip(),
                "path": "",
            }
        )

    # FIX (local verification): a standard requirement cannot map to a
    # deliverable file path; it maps to the plan's declared governing
    # standard (TaskPlan.governing_standard). Likewise a requirement
    # may map to a verification-plan check family instead of a file.
    governing = getattr(plan, "governing_standard", None)
    if governing is None and isinstance(plan, dict):
        governing = plan.get("governing_standard")
    if governing:
        targets.append(
            {
                "kind": "governing_standard",
                "id": str(governing),
                "text": str(governing),
                "path": "",
            }
        )

    verification_plan = getattr(plan, "verification_plan", None)
    if verification_plan is None and isinstance(plan, dict):
        verification_plan = plan.get("verification_plan", [])
    for entry in verification_plan or []:
        if isinstance(entry, dict):
            key = str(entry.get("key", ""))
            scope = str(entry.get("scope", ""))
            desc = str(entry.get("description", ""))
            targets.append(
                {
                    "kind": "check",
                    "id": key,
                    "text": f"{key} {scope} {desc}".strip(),
                    "path": "",
                }
            )

    return targets


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-zA-Z0-9_.\u4e00-\u9fff]+", text.lower()) if len(t) >= 2}


def _bundle_ledger(bundle: dict[str, Any]) -> dict[str, Any]:
    """Return the ledger dict from a verifier bundle ({} when absent)."""
    raw = bundle.get("ledger")
    return raw if isinstance(raw, dict) else {}


def _build_executable_predicate(
    req: RequirementItem,
    matched_target: dict[str, str] | None,
) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    """Executable check for one mapped requirement (canonical ExecutableRequirement).

    Bundle contract (built by ple/quality/verifier.py):
    ``{"artifacts": [rel paths], "files": {rel: {...}},
    "workspace_root": str, "ledger": dict | None}``.
    """
    target_kind = (matched_target or {}).get("kind", "")
    target_path = (matched_target or {}).get("path", "") or req.target_hint or ""
    target_id = (matched_target or {}).get("id", "")

    def _predicate(bundle: dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(bundle, dict):
            return False, f"artifact bundle is not a dict for {req.req_id}"
        if req.category == "standard":
            # A standard is evidenced by the ledger's declared governing
            # standard, not by a file.
            ledger = _bundle_ledger(bundle)
            declared = str(ledger.get("governing_standard") or bundle.get("governing_standard") or "")
            if not declared:
                return False, f"no governing standard declared in ledger for {req.req_id}"
            name_tokens = _tokenize(req.target_hint or req.text)
            if name_tokens & _tokenize(declared):
                return True, f"governing standard {declared!r} covers {req.text!r}"
            return False, f"governing standard {declared!r} does not cover {req.text!r}"
        if target_kind == "check" and target_id:
            ledger = _bundle_ledger(bundle)
            register = ledger.get("register") or []
            keys = {str(row.get("key", "")) for row in register if isinstance(row, dict)}
            if target_id in keys:
                return True, f"check family {target_id!r} has a ledger register row"
            return False, f"check family {target_id!r} has no ledger register row"
        artifacts = bundle.get("artifacts") or []
        files = bundle.get("files") or {}
        if target_path and (target_path in artifacts or target_path in files):
            return True, f"evidence found for target {target_path!r}"
        if not target_path:
            return False, f"requirement {req.req_id} has no mapped deliverable/check target"
        return False, f"no evidence for target {target_path!r} in workspace bundle"

    return _predicate


def _register_into_mapper(
    mapper: Any,
    req: RequirementItem,
    matched_target: dict[str, str] | None,
) -> None:
    """Register a RequirementItem into canonical RequirementMapper without reimplementing it.

    FIX (local verification): the canonical RequirementMapper has no
    `add_requirement` method; `register()` takes an
    `ExecutableRequirement` (mandatory items require a predicate),
    not a RequirementItem (ple/quality/requirement_mapper.py).
    Passing a RequirementItem raised AttributeError (no `predicate`
    attribute) on the real mapper.
    """
    if hasattr(mapper, "add_requirement"):
        try:
            mapper.add_requirement(
                req_id=req.req_id,
                description=req.text,
                mandatory=req.mandatory,
                target_path=matched_target["path"] if matched_target else req.target_hint,
            )
            return
        except TypeError:
            # Fallback for positional or ExecutableRequirement-based signatures
            pass

    if hasattr(mapper, "register"):
        mapper.register(
            ExecutableRequirement(
                req_id=req.req_id,
                description=req.text,
                target_artifact=(matched_target or {}).get("path") or req.target_hint or "",
                locator=(matched_target or {}).get("path") or req.target_hint or "",
                mandatory=req.mandatory,
                predicate=_build_executable_predicate(req, matched_target),
            )
        )


def compile_requirements_and_coverage(
    instruction: str,
    plan: Any,
    *,
    parser_fn: Callable[[str], Any] | None = None,
    mapper: Any | None = None,
) -> RequirementCoverageReport:
    """Assemble parser -> RequirementMapper -> coverage metrics + block_plan_if gate."""
    parse_fn = parser_fn or _default_parse_instruction
    parsed = parse_fn(instruction)
    requirements = extract_requirements_from_parsed(instruction, parsed)
    unresolved = detect_unresolved_questions(instruction, parsed)

    active_mapper = mapper if mapper is not None else RequirementMapper()
    plan_targets = _extract_plan_targets(plan)

    mapped_ids: list[str] = []
    unmapped_ids: list[str] = []
    missing_mandatory_ids: list[str] = []

    for req in requirements:
        req_tokens = _tokenize(f"{req.text} {req.target_hint}")
        best_target: dict[str, str] | None = None
        for target in plan_targets:
            t_tokens = _tokenize(target["text"])
            # Exact target_hint substring match or meaningful token overlap
            hint_match = bool(req.target_hint) and req.target_hint.lower() in target["text"].lower()
            overlap = len(req_tokens & t_tokens)
            if hint_match or overlap >= 2 or (req_tokens and overlap == len(req_tokens)):
                best_target = target
                break

        _register_into_mapper(active_mapper, req, best_target)

        if best_target is not None:
            mapped_ids.append(req.req_id)
        else:
            unmapped_ids.append(req.req_id)
            if req.mandatory:
                missing_mandatory_ids.append(req.req_id)

    mandatory_total = sum(1 for r in requirements if r.mandatory)
    mandatory_omission_rate = (
        round(len(missing_mandatory_ids) / mandatory_total, 4) if mandatory_total > 0 else 0.0
    )
    coverage_ratio = (
        round(len(mapped_ids) / len(requirements), 4) if requirements else 1.0
    )
    mis_split_rate = compute_mis_split_rate(requirements)

    gate = block_plan_if(
        len(missing_mandatory_ids) > 0,
        missing_mandatory_ids=missing_mandatory_ids,
        unresolved_questions=unresolved,
    )

    return RequirementCoverageReport(
        parsed_instruction=parsed,
        requirements=tuple(requirements),
        mapped_requirement_ids=tuple(mapped_ids),
        unmapped_requirement_ids=tuple(unmapped_ids),
        missing_mandatory_ids=tuple(missing_mandatory_ids),
        unresolved_questions=tuple(unresolved),
        mandatory_omission_rate=mandatory_omission_rate,
        mis_split_rate=mis_split_rate,
        coverage_ratio=coverage_ratio,
        gate=gate,
        mapper=active_mapper,
    )