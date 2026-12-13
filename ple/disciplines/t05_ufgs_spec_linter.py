from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# ── Regex definitions ────────────────────────────────────────────────────────

_TEMPLATE_ARTIFACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("square_brackets", re.compile(r"\[[^\]\n]{1,200}\]")),
    ("editor_note_block", re.compile(r"\*{2,}\s*NOTE\b.*?\*{2,}", re.IGNORECASE | re.DOTALL)),
    ("note_prefix", re.compile(r"(?m)^\s*NOTE\s*:", re.IGNORECASE)),
    ("tbd_placeholder", re.compile(r"\b(?:TBD|TBA|TBC)\b")),
    ("xx_placeholder", re.compile(r"\bX{2,}\b")),
    ("blank_fill", re.compile(r"_{4,}|<\s*INSERT\b[^>]*>", re.IGNORECASE)),
]

_STANDARD_ID_RE = re.compile(
    r"\b("
    r"(?:ANSI/)?(?:IEEE|NEMA|NETA|TIA|EIA|UL|NFPA|ASTM|ASHRAE|ASCE|IEC|ICEA|IES|IESNA|BICSI|FM|ISA|OSHA)"
    r"[ \t]+(?:Std[ \t]+)?[A-Z0-9][A-Z0-9/-]{0,18}(?:\.[A-Z0-9]+)*"
    r"(?:[ \t]+[A-Z0-9][A-Z0-9/-]{0,10})?"
    r")\b"
)

_NON_STANDARD_RATINGS = frozenset(
    {"NEMA 1", "NEMA 2", "NEMA 3", "NEMA 3R", "NEMA 4", "NEMA 4X", "NEMA 7", "NEMA 12"}
)

_STANDARD_YEAR_SUFFIX_RE = re.compile(r"\s*\((?:19|20)\d{2}[^)]*\)|\s*-(?:19|20)\d{2}\b")

_SD_HEADER_RE = re.compile(r"(?m)^\s*(SD-(?:0[1-9]|1[01]))\s+(.+?)\s*$")
_SUBMITTAL_LINE_RE = re.compile(r"(?m)^\s{2,}(.+?)(?:\s*;\s*(G|FIO|G,\s*[A-Z]{2,4}))?\s*$")

_SAFETY_CRITICAL_SUBMITTAL_KEYWORDS = (
    "short-circuit", "short circuit", "coordination", "arc-flash", "arc flash",
    "switchgear", "switchboard", "panelboard", "transformer", "generator", "ups",
    "transfer switch", "ats", "grounding", "lightning", "seismic",
    "acceptance test", "field test", "neta", "commissioning", "thermograph",
    "relay", "protective device", "fire alarm", "emergency",
)

_FORBIDDEN_CONTRACT_TERMS: list[tuple[str, re.Pattern[str]]] = [
    ("should", re.compile(r"\bshould\b", re.IGNORECASE)),
    (
        "may_permissive",
        re.compile(
            r"\b(?:contractor|installer|manufacturer)\s+may\b|"
            r"\bmay\s+be\s+(?:used|installed|substituted|omitted)\b",
            re.IGNORECASE,
        ),
    ),
    ("etc", re.compile(r"\betc\.", re.IGNORECASE)),
    ("as_approved", re.compile(r"\bas\s+approved(?:\s+by\s+the\s+contracting\s+officer)?\b", re.IGNORECASE)),
    ("by_others", re.compile(r"\b(?:as\s+required\s+)?by\s+others\b", re.IGNORECASE)),
    (
        "contractor_option",
        re.compile(
            r"\b(?:at\s+)?contractor(?:'s)?\s+option\b|\bwhere\s+necessary\b|\bas\s+directed\b",
            re.IGNORECASE,
        ),
    ),
]


@dataclass
class GateResult:
    gate_id: str
    name: str
    veto: bool
    passed: bool
    issues: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class T05VerificationReport:
    section_id: str
    gates: list[GateResult] = field(default_factory=list)

    @property
    def veto_passed(self) -> bool:
        return all(g.passed for g in self.gates if g.veto)

    @property
    def all_passed(self) -> bool:
        return all(g.passed for g in self.gates)

    def repair_directives(self) -> list[str]:
        directives: list[str] = []
        for g in self.gates:
            if not g.passed:
                prefix = "[VETO]" if g.veto else "[WARN]"
                for issue in g.issues:
                    directives.append(f"{prefix} {g.gate_id} ({g.name}): {issue}")
        return directives


# ── Helpers for UFGS section splitting ───────────────────────────────────────

def _extract_subsection(text: str, start_heading_re: str, next_heading_re: str) -> str:
    m_start = re.search(start_heading_re, text, re.MULTILINE | re.IGNORECASE)
    if not m_start:
        return ""
    rest = text[m_start.end():]
    m_next = re.search(next_heading_re, rest, re.MULTILINE | re.IGNORECASE)
    return rest[:m_next.start()] if m_next else rest


def _normalize_std_id(raw: str) -> str:
    cleaned = _STANDARD_YEAR_SUFFIX_RE.sub("", raw.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,;:")
    parts = cleaned.split()
    if len(parts) >= 3 and not re.search(r"\d", parts[-1]) and len(parts[-1]) > 2:
        parts = parts[:-1]
    return " ".join(parts).upper()


def _normalize_item_key(name: str) -> str:
    cleaned = re.sub(r"\s*;\s*(?:G|FIO)(?:,\s*[A-Z]{2,4})?\s*$", "", name.strip())
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned


# ── §6 Core Linter Functions ─────────────────────────────────────────────────

def check_template_artifacts(text: str) -> GateResult:
    """Gate G1 [VETO]: Count([... ] U NOTE: U TBD U XX) == 0."""
    issues: list[str] = []
    counts: dict[str, int] = {}
    for label, pat in _TEMPLATE_ARTIFACT_PATTERNS:
        matches = list(pat.finditer(text))
        counts[label] = len(matches)
        for m in matches[:10]:
            line_no = text[:m.start()].count("\n") + 1
            snippet = m.group(0).replace("\n", " ")[:60]
            issues.append(f"Line {line_no}: template artifact ({label}) -> {snippet!r}")
    total = sum(counts.values())
    return GateResult(
        gate_id="G1_TEMPLATE_ZERO",
        name="Template Residual Zero-Tolerance",
        veto=True,
        passed=(total == 0),
        issues=issues,
        metrics={"total_artifacts": total, "by_type": counts},
    )


def audit_references_bijection(text: str) -> GateResult:
    """Gate G2a [VETO]: R_listed_in_1.1 == R_cited_in_body + alphabetical order."""
    refs_block = _extract_subsection(
        text,
        r"^\s*1\.1\s+REFERENCES\b",
        r"^\s*1\.2\s+[A-Z]|^\s*PART\s+2\b",
    )
    body_start = re.search(r"^\s*1\.2\s+[A-Z]|^\s*PART\s+2\b", text, re.MULTILINE | re.IGNORECASE)
    body_text = text[body_start.start():] if body_start else ""

    listed_raw = [
        std
        for m in _STANDARD_ID_RE.finditer(refs_block)
        if (std := _normalize_std_id(m.group(1))) not in _NON_STANDARD_RATINGS
    ]
    cited_raw = [
        std
        for m in _STANDARD_ID_RE.finditer(body_text)
        if (std := _normalize_std_id(m.group(1))) not in _NON_STANDARD_RATINGS
    ]

    listed_set = set(listed_raw)
    cited_set = set(cited_raw)

    orphan_listed = sorted(listed_set - cited_set)
    missing_listed = sorted(cited_set - listed_set)

    issues: list[str] = []
    if not refs_block.strip():
        issues.append("Missing 1.1 REFERENCES subsection.")
    if orphan_listed:
        issues.append(f"Orphan standards listed in 1.1 but never cited in body: {orphan_listed}")
    if missing_listed:
        issues.append(f"Standards cited in body but missing from 1.1 REFERENCES: {missing_listed}")

    inline_years = re.findall(
        r"\b(?:NFPA|IEEE|NEMA|UL|ASTM|NETA)\s+[A-Z0-9./-]+\s*\((?:19|20)\d{2}\)",
        body_text,
    )
    if inline_years:
        issues.append(
            f"Body cites inline publication years (keep years in 1.1 only): {inline_years[:5]}"
        )

    passed = (
        bool(refs_block.strip())
        and not orphan_listed
        and not missing_listed
        and not inline_years
    )
    return GateResult(
        gate_id="G2A_REFERENCES_BIJECTION",
        name="1.1 REFERENCES <-> Body Bijection",
        veto=True,
        passed=passed,
        issues=issues,
        metrics={
            "listed_count": len(listed_set),
            "cited_count": len(cited_set),
            "orphan_listed": orphan_listed,
            "missing_listed": missing_listed,
        },
    )


def audit_submittals_bijection(text: str) -> GateResult:
    """Gate G2b [VETO]: S_listed_in_1.3 == S_required_in_body + mandatory '; G'."""
    sub_block = _extract_subsection(
        text,
        r"^\s*1\.3\s+SUBMITTALS\b",
        r"^\s*1\.4\s+[A-Z]|^\s*PART\s+2\b",
    )
    body_start = re.search(r"^\s*1\.4\s+[A-Z]|^\s*PART\s+2\b", text, re.MULTILINE | re.IGNORECASE)
    body_text = text[body_start.start():] if body_start else ""

    listed_items: dict[str, dict[str, str]] = {}
    current_sd = ""
    for line in sub_block.splitlines():
        m_sd = _SD_HEADER_RE.match(line)
        if m_sd:
            current_sd = m_sd.group(1).upper()
            continue
        if not current_sd:
            continue
        m_item = _SUBMITTAL_LINE_RE.match(line)
        if m_item and m_item.group(1).strip():
            raw_name = m_item.group(1).strip().rstrip(";")
            if raw_name.lower().startswith(("government approval", "submit the following", "sd-")):
                continue
            approval = (m_item.group(2) or "FIO").strip()
            key = _normalize_item_key(raw_name)
            if key:
                listed_items[key] = {
                    "sd_code": current_sd,
                    "name": raw_name,
                    "approval": approval,
                }

    body_req_keys: set[str] = set()
    body_lower = body_text.lower()
    normalized_body = re.sub(r"[^a-z0-9]+", " ", body_lower)
    for key in listed_items:
        if key in normalized_body:
            body_req_keys.add(key)

    explicit_body_submittals = re.findall(
        r"(?i)\bsubmit\s+([A-Z][A-Za-z0-9\s/-]{3,60}?)\s+(?:for\s+approval|in\s+accordance|prior\s+to|per\s+Section)",
        body_text,
    )
    unlisted_in_1_3: list[str] = []
    for cand in explicit_body_submittals:
        ckey = _normalize_item_key(cand)
        if ckey and not any(ckey in lk or lk in ckey for lk in listed_items):
            unlisted_in_1_3.append(cand.strip())

    orphan_in_1_3 = [
        listed_items[k]["name"] for k in sorted(set(listed_items) - body_req_keys)
    ]

    missing_gov_approval: list[str] = []
    for meta in listed_items.values():
        lname = meta["name"].lower()
        is_critical = any(kw in lname for kw in _SAFETY_CRITICAL_SUBMITTAL_KEYWORDS)
        if is_critical and not meta["approval"].upper().startswith("G"):
            missing_gov_approval.append(
                f"{meta['sd_code']} {meta['name']} (found {meta['approval']})"
            )

    issues: list[str] = []
    if not sub_block.strip():
        issues.append("Missing 1.3 SUBMITTALS subsection.")
    if orphan_in_1_3:
        issues.append(f"Submittals listed in 1.3 but not referenced in body: {orphan_in_1_3}")
    if unlisted_in_1_3:
        issues.append(f"Submittals required in body but missing from 1.3 SUBMITTALS: {unlisted_in_1_3}")
    if missing_gov_approval:
        issues.append(
            f"Safety/core-equipment/study/test submittals missing '; G': {missing_gov_approval}"
        )

    passed = (
        bool(sub_block.strip())
        and not orphan_in_1_3
        and not unlisted_in_1_3
        and not missing_gov_approval
    )
    return GateResult(
        gate_id="G2B_SUBMITTALS_BIJECTION",
        name="1.3 SUBMITTALS <-> Body Bijection & '; G' Enforcement",
        veto=True,
        passed=passed,
        issues=issues,
        metrics={
            "listed_count": len(listed_items),
            "orphan_count": len(orphan_in_1_3),
            "unlisted_count": len(unlisted_in_1_3),
            "missing_gov_approval": missing_gov_approval,
        },
    )


def check_contractual_language(text: str) -> GateResult:
    """Gate G3: Enforce imperative / 'shall' language; reject ambiguous words."""
    issues: list[str] = []
    hits_by_term: dict[str, int] = {}
    for label, pat in _FORBIDDEN_CONTRACT_TERMS:
        matches = list(pat.finditer(text))
        hits_by_term[label] = len(matches)
        for m in matches[:8]:
            line_no = text[:m.start()].count("\n") + 1
            issues.append(f"Line {line_no}: ambiguous contractual term ({label}) -> {m.group(0)!r}")
    return GateResult(
        gate_id="G3_CONTRACTUAL_PRECISION",
        name="Contractual Language Precision (Imperative / Shall)",
        veto=False,
        passed=(sum(hits_by_term.values()) == 0),
        issues=issues,
        metrics={"hits_by_term": hits_by_term},
    )


def verify_section_numbering(text: str) -> GateResult:
    """Gate G4: Verify PART 1/2/3 structure, continuous 1.1/1.1.1/a. numbering, End of Section."""
    issues: list[str] = []
    part_positions: list[int] = []
    for part_no, expected_name in ((1, "GENERAL"), (2, "PRODUCTS"), (3, "EXECUTION")):
        m = re.search(rf"(?m)^\s*PART\s+{part_no}\s+{expected_name}\b", text)
        if not m:
            issues.append(f"Missing required heading: PART {part_no} {expected_name}")
        else:
            part_positions.append(m.start())

    if len(part_positions) == 3 and not (part_positions[0] < part_positions[1] < part_positions[2]):
        issues.append("PART 1 / PART 2 / PART 3 headings are out of order.")

    if not re.search(r"--\s*End\s+of\s+Section\s*--\s*$", text.strip()):
        issues.append("Missing required section terminator '-- End of Section --'.")

    seen_major: dict[int, list[int]] = {1: [], 2: [], 3: []}
    for m in re.finditer(r"(?m)^\s*([123])\.(\d+)\s+[A-Z]", text):
        p = int(m.group(1))
        sub = int(m.group(2))
        seen_major[p].append(sub)

    for p, nums in seen_major.items():
        expected = list(range(1, len(nums) + 1))
        if nums != expected:
            issues.append(f"PART {p} major numbering discontinuous: found {nums}, expected {expected}")

    seen_minor: dict[tuple[int, int], list[int]] = {}
    for m in re.finditer(r"(?m)^\s*([123])\.(\d+)\.(\d+)\s+", text):
        key = (int(m.group(1)), int(m.group(2)))
        seen_minor.setdefault(key, []).append(int(m.group(3)))
    for (p, maj), nums in seen_minor.items():
        expected = list(range(1, len(nums) + 1))
        if nums != expected:
            issues.append(
                f"Paragraph {p}.{maj} sub-numbering discontinuous: found {nums}, expected {expected}"
            )

    return GateResult(
        gate_id="G4_UFGS_STRUCTURE",
        name="UFGS Part 1/2/3 Structure & Continuous Numbering",
        veto=False,
        passed=(len(issues) == 0),
        issues=issues,
        metrics={"major_counts": {k: len(v) for k, v in seen_major.items()}},
    )


def audit_drawing_product_closure(
    text: str,
    applicable_items: list[str],
    excluded_items: list[str],
) -> GateResult:
    """Gate G5 [VETO]: P_drawings <= P_Part2_Products AND P_Part2_Products & P_non_existent == empty."""
    part2 = _extract_subsection(
        text,
        r"^\s*PART\s+2\s+PRODUCTS\b",
        r"^\s*PART\s+3\s+EXECUTION\b",
    )
    part2_lower = part2.lower()
    issues: list[str] = []

    missing_applicable = [item for item in applicable_items if item.lower() not in part2_lower]
    ghost_excluded: list[str] = []
    for item in excluded_items:
        for m in re.finditer(re.escape(item), part2, re.IGNORECASE):
            window = part2[max(0, m.start() - 60):min(len(part2), m.end() + 60)].lower()
            if not any(
                neg in window
                for neg in (
                    "not permitted",
                    "prohibited",
                    "do not use",
                    "shall not be used",
                    "not allowed",
                )
            ):
                ghost_excluded.append(item)
                break

    if not part2.strip():
        issues.append("PART 2 PRODUCTS is empty or missing.")
    if missing_applicable:
        issues.append(f"Drawing products missing from PART 2 PRODUCTS: {missing_applicable}")
    if ghost_excluded:
        issues.append(f"Excluded/non-existent systems leaked into PART 2 PRODUCTS: {ghost_excluded}")

    return GateResult(
        gate_id="G5_DRAWING_PRODUCT_CLOSURE",
        name="Drawing <-> Part 2 Product Closure (Zero Ghost Clauses)",
        veto=True,
        passed=(bool(part2.strip()) and not missing_applicable and not ghost_excluded),
        issues=issues,
        metrics={
            "missing_applicable": missing_applicable,
            "ghost_excluded": ghost_excluded,
        },
    )


def audit_ufc_baseline(text: str, section_id: str, project_meta: dict[str, Any]) -> GateResult:
    """Gate G6 [VETO]: Enforce UFC 3-501-01/3-520-01/3-530-01/3-575-01 overrides over NEC."""
    lower = text.lower()
    issues: list[str] = []

    if any(k in lower for k in ("panelboard", "switchboard", "switchgear")):
        if not re.search(r"copper\s+bus(?:bar)?|tin-plated\s+copper|silver-plated\s+copper", lower):
            issues.append(
                "UFC 3-520-01 violation: panelboard/switchboard section lacks explicit copper bus requirement."
            )
        if re.search(r"series\s+rat(?:ed|ing)\s+(?:is\s+)?permitted|allow\s+series\s+rating", lower):
            issues.append(
                "UFC 3-501-01 violation: series-rated overcurrent protection permitted; require fully rated."
            )

    if any(k in lower for k in ("branch circuit", "conductor", "building wire")) and not re.search(
        r"(?:no\.?\s*12|#12)\s*awg", lower
    ):
        issues.append(
            "UFC 3-520-01 violation: missing minimum #12 AWG Cu branch circuit conductor requirement."
        )

    if "field quality control" in lower or section_id.startswith(("26 08", "26 20", "26 24")):
        if "neta ats" not in lower:
            issues.append("UFC 3-501-01 violation: missing NETA ATS acceptance testing reference.")
        if not re.search(r"independent\s+(?:third-party|testing\s+agency|neta)", lower):
            issues.append(
                "UFC 3-501-01 violation: missing independent third-party NETA testing agency requirement."
            )

    for v_sys in project_meta.get("voltage_systems", []):
        if section_id.startswith(("26 20", "26 24")) and str(v_sys).lower() not in lower:
            issues.append(f"Project voltage system {v_sys!r} not reflected in section {section_id}.")

    return GateResult(
        gate_id="G6_UFC_MILITARY_BASELINE",
        name="UFC Military Criteria Compliance & Project Sync",
        veto=True,
        passed=(len(issues) == 0),
        issues=issues,
    )


def audit_submittal_register_consistency(
    section_texts: dict[str, str],
    register_rows: list[dict[str, str]],
) -> GateResult:
    """Gate G7 [VETO]: Cross-check Deliverable A 1.3 SUBMITTALS vs Deliverable B Submittal Register."""
    issues: list[str] = []
    reg_by_sec: dict[str, set[tuple[str, str, str]]] = {}
    for row in register_rows:
        sec = row.get("section", "").strip()
        sd = row.get("sd_code", "").strip().upper()
        item = _normalize_item_key(row.get("item", ""))
        auth = row.get("approval", "FIO").strip().upper()
        reg_by_sec.setdefault(sec, set()).add((sd, item, auth))

    for sec_id, text in section_texts.items():
        sub_block = _extract_subsection(
            text,
            r"^\s*1\.3\s+SUBMITTALS\b",
            r"^\s*1\.4\s+[A-Z]|^\s*PART\s+2\b",
        )
        sec_entries: set[tuple[str, str, str]] = set()
        current_sd = ""
        for line in sub_block.splitlines():
            m_sd = _SD_HEADER_RE.match(line)
            if m_sd:
                current_sd = m_sd.group(1).upper()
                continue
            if not current_sd:
                continue
            m_item = _SUBMITTAL_LINE_RE.match(line)
            if m_item and m_item.group(1).strip():
                raw_name = m_item.group(1).strip().rstrip(";")
                if raw_name.lower().startswith(("government approval", "submit the following", "sd-")):
                    continue
                auth = (m_item.group(2) or "FIO").strip().upper()
                sec_entries.add((current_sd, _normalize_item_key(raw_name), auth))

        reg_entries = reg_by_sec.get(sec_id, set())
        missing_in_reg = sorted(sec_entries - reg_entries)
        extra_in_reg = sorted(reg_entries - sec_entries)
        if missing_in_reg:
            issues.append(f"Section {sec_id}: submittals missing in Register: {missing_in_reg}")
        if extra_in_reg:
            issues.append(f"Section {sec_id}: extra/mismatched rows in Register: {extra_in_reg}")

    return GateResult(
        gate_id="G7_SUBMITTAL_REGISTER_SYNC",
        name="Deliverable A <-> Deliverable B Submittal Register Sync",
        veto=True,
        passed=(len(issues) == 0),
        issues=issues,
    )


def run_section_gates(
    section_id: str,
    text: str,
    section_spec: dict[str, Any],
    project_meta: dict[str, Any],
) -> T05VerificationReport:
    """Execute all per-section verification gates."""
    gates = [
        check_template_artifacts(text),
        audit_references_bijection(text),
        audit_submittals_bijection(text),
        check_contractual_language(text),
        verify_section_numbering(text),
        audit_drawing_product_closure(
            text,
            applicable_items=section_spec.get("applicable_items", []),
            excluded_items=section_spec.get("excluded_items", []),
        ),
        audit_ufc_baseline(text, section_id=section_id, project_meta=project_meta),
    ]
    return T05VerificationReport(section_id=section_id, gates=gates)
