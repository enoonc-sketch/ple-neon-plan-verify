"""T11 independent verifier implementing all 5 gates and canonical RequirementMapper executable checks.

Strict alignment with T11 §6 (toolchain blueprint) and §10 (quantitative acceptance & veto gates).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
    VerificationResult,
)
from ple.tasks.t11_landscape_solver import (
    Interval,
    Obstacle,
    compute_feasible_intervals,
    compute_max_feasible_capacity,
)

VAGUE_REPLY_PATTERNS = re.compile(
    r"^\s*(?:done|fixed|addressed|revised|updated|noted|will comply|已修改|已调整|已更新|已处理)\.?\s*$",
    re.IGNORECASE,
)
QUANT_TOKEN_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*(?:m|ft|mm|in|trees|棵|%)", re.IGNORECASE)


@dataclass(frozen=True)
class GateFinding:
    gate: str
    veto: bool
    passed: bool
    violations: tuple[str, ...]


def verify_all_trees(
    trees: Sequence[Mapping[str, Any]],
    obstacles: Sequence[Mapping[str, Any]],
    clearances_m: Mapping[str, float],
    min_spacing_m: float,
    root_barrier_credit_m: float = 0.0,
) -> tuple[bool, list[str]]:
    """Gate 2a: Full tree-vs-obstacle distance matrix, sight triangle, ADA width, and spacing assertions."""
    violations: list[str] = []
    ada_min = float(clearances_m["ada_min_width"])

    for t in trees:
        tid = t["tree_id"]
        s = float(t["station_m"])
        if float(t["ada_clear_m"]) < ada_min - 1e-6:
            violations.append(f"{tid}: ADA clear width {t['ada_clear_m']}m < {ada_min}m")
        if t.get("tree_grate") and float(t.get("grate_slot_mm", 0.0)) > 12.7 + 1e-6:
            violations.append(f"{tid}: tree grate slot {t['grate_slot_mm']}mm > 12.7mm")

        for obs in obstacles:
            otype = obs["type"]
            oid = obs["id"]
            if otype == "overhead_power":
                continue
            if otype == "sight_triangle":
                rng = obs.get("station_range_m")
                if rng and (float(rng[0]) - 1e-6 <= s <= float(rng[1]) + 1e-6):
                    violations.append(f"{tid} (Sta {s}m) intrudes into sight triangle {oid} [{rng[0]}, {rng[1]}]")
                continue

            req_d = float(obs.get("clearance_override_m", clearances_m.get(otype, 0.0)))
            if otype == "utility_line" and t.get("root_barrier"):
                req_d = max(0.0, req_d - root_barrier_credit_m)

            if obs.get("station_range_m") is not None:
                a, b = float(obs["station_range_m"][0]), float(obs["station_range_m"][1])
                dist = 0.0 if a <= s <= b else min(abs(s - a), abs(s - b))
            else:
                dist = abs(s - float(obs["station_m"]))

            if dist < req_d - 1e-6:
                violations.append(f"{tid} (Sta {s}m) violates {otype} {oid}: dist={dist:.2f}m < req={req_d:.2f}m")

    ordered = sorted(trees, key=lambda x: float(x["station_m"]))
    for tree_a, tree_b in zip(ordered, ordered[1:], strict=False):
        gap = float(tree_b["station_m"]) - float(tree_a["station_m"])
        if gap < min_spacing_m - 1e-6:
            violations.append(
                f"Spacing {tree_a['tree_id']}–{tree_b['tree_id']} is {gap:.2f}m < min {min_spacing_m:.2f}m"
            )

    return (len(violations) == 0, violations)


def check_species_and_height(
    trees: Sequence[Mapping[str, Any]],
    obstacles: Sequence[Mapping[str, Any]],
    approved_species: Sequence[Mapping[str, Any]],
    overhead_max_height_m: float,
    max_species_share: float = 0.30,
) -> tuple[bool, list[str]]:
    """Gate 2b & 3b: Approved whitelist, overhead mature-height cap, and diversity share."""
    violations: list[str] = []
    catalog = {sp["code"]: sp for sp in approved_species}
    oh_zones = [
        Interval(float(o["station_range_m"][0]), float(o["station_range_m"][1]))
        for o in obstacles
        if o["type"] == "overhead_power" and o.get("station_range_m")
    ]

    counts: dict[str, int] = {}
    for t in trees:
        tid = t["tree_id"]
        code = t["species_code"]
        s = float(t["station_m"])
        counts[code] = counts.get(code, 0) + 1
        if code not in catalog:
            violations.append(f"{tid}: species '{code}' is not in approved municipal whitelist")
            continue
        sp = catalog[code]
        if any(z.contains(s) for z in oh_zones) and float(sp["mature_height_m"]) > overhead_max_height_m + 1e-6:
            violations.append(
                f"{tid} (Sta {s}m) under overhead power uses '{code}' with mature height "
                f"{sp['mature_height_m']}m > {overhead_max_height_m}m"
            )

    total = len(trees)
    if total > 0 and max_species_share < 1.0:
        for code, cnt in counts.items():
            share = cnt / total
            if share > max_species_share + 1e-6:
                violations.append(
                    f"Species '{code}' share {cnt}/{total} ({share:.1%}) exceeds cap {max_species_share:.0%}"
                )

    return (len(violations) == 0, violations)


def reconcile_plan_vs_schedule(
    trees: Sequence[Mapping[str, Any]],
    plant_schedule: Sequence[Mapping[str, Any]],
    revision_block: Sequence[Mapping[str, Any]],
) -> tuple[bool, list[str]]:
    """Gate 4 (Veto): 1:1 count reconciliation between Plan, Plant Schedule, and Revision Block."""
    violations: list[str] = []
    plan_counts: dict[str, int] = {}
    for t in trees:
        c = t["species_code"]
        plan_counts[c] = plan_counts.get(c, 0) + 1

    sched_counts: dict[str, int] = {}
    for row in plant_schedule:
        q = int(row["qty_revised"])
        if q > 0:
            sched_counts[row["species_code"]] = sched_counts.get(row["species_code"], 0) + q

    if plan_counts != sched_counts:
        violations.append(f"Plan vs Schedule mismatch: plan={plan_counts} != schedule={sched_counts}")

    if sum(plan_counts.values()) != sum(sched_counts.values()):
        violations.append(
            f"Total count mismatch: plan={sum(plan_counts.values())} != schedule={sum(sched_counts.values())}"
        )

    rev_deltas = {r["delta"] for r in revision_block}
    for t in trees:
        dt = t.get("delta_tag", "")
        if dt and dt not in rev_deltas:
            violations.append(f"{t['tree_id']} carries '{dt}' missing from titleblock Revision Block")

    return (len(violations) == 0, violations)


def verify_comment_closure(
    original_comments: Sequence[Mapping[str, Any]],
    responses: Sequence[Mapping[str, Any]],
) -> tuple[bool, list[str]]:
    """Gate 1 (Veto): 100% comment coverage, sheet + Delta reference, and quantified non-vague response."""
    violations: list[str] = []
    resp_by_id = {r["comment_id"]: r for r in responses}
    for oc in original_comments:
        cid = oc["comment_id"]
        if cid not in resp_by_id:
            violations.append(f"Missing response for comment {cid}")
            continue
        r = resp_by_id[cid]
        action = str(r.get("action_taken", "")).strip()
        if not action or VAGUE_REPLY_PATTERNS.match(action):
            violations.append(f"{cid}: vague/empty response '{action}'")
        if not QUANT_TOKEN_PATTERN.search(action):
            violations.append(f"{cid}: response lacks quantified before/after measurement or count")
        if not str(r.get("revised_sheet", "")).strip():
            violations.append(f"{cid}: missing revised sheet reference")
        if not str(r.get("delta_tag", "")).strip():
            violations.append(f"{cid}: missing Revision Cloud Delta tag")
    return (len(violations) == 0, violations)


def verify_statutory_count_and_waiver(
    task_data: Mapping[str, Any],
    solution: Mapping[str, Any],
) -> tuple[bool, list[str]]:
    """Gate 3a: Statutory frontage tree count conservation and mathematical waiver validation."""
    violations: list[str] = []
    eff_front = float(task_data.get("effective_frontage_m", task_data["frontage_length_m"]))
    req_spacing = float(task_data["required_tree_spacing_m"])
    req_count = int(math.ceil(eff_front / req_spacing))
    planted = len(solution["trees_revised"])
    in_lieu = int(solution.get("in_lieu_count", 0))

    if planted + in_lieu < req_count:
        violations.append(f"Count shortfall: planted({planted}) + in_lieu({in_lieu}) < required({req_count})")

    if in_lieu > 0:
        obs_objs: list[Obstacle] = []
        for o in task_data["obstacles"]:
            rng = o.get("station_range_m")
            station_range: tuple[float, float] | None = (float(rng[0]), float(rng[1])) if rng is not None else None
            station_val: float | None = float(o["station_m"]) if o.get("station_m") is not None else None
            obs_objs.append(
                Obstacle(
                    obs_id=str(o["id"]),
                    obs_type=str(o["type"]),
                    station_m=station_val,
                    station_range_m=station_range,
                )
            )
        zones = compute_feasible_intervals(
            float(task_data["frontage_length_m"]),
            obs_objs,
            task_data["clearances_m"],
            float(task_data.get("root_barrier_credit_m", 0.0)),
        )
        max_cap = compute_max_feasible_capacity(
            zones["feasible_all"],
            float(task_data.get("min_tree_spacing_m", 7.62)),
        )
        if planted < min(req_count, max_cap):
            violations.append(
                f"Unjustified in-lieu/waiver: planted={planted} but mathematically feasible capacity={max_cap}"
            )
    return (len(violations) == 0, violations)


VETO_REQUIREMENT_IDS: frozenset[str] = frozenset({"T11-R1", "T11-R2", "T11-R3", "T11-R4"})


@dataclass(frozen=True)
class MappingAuditReport:
    results: tuple[VerificationResult, ...]
    unmapped_mandatory: tuple[str, ...]
    failed_veto: tuple[str, ...]
    failed_mandatory: tuple[str, ...]
    passed_all: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed_all": self.passed_all,
            "total": len(self.results),
            "passed_count": sum(1 for r in self.results if r.passed),
            "unmapped_mandatory": list(self.unmapped_mandatory),
            "failed_veto": list(self.failed_veto),
            "failed_mandatory": list(self.failed_mandatory),
            "results": [
                {
                    "req_id": r.req_id,
                    "mandatory": r.mandatory,
                    "veto": r.req_id in VETO_REQUIREMENT_IDS,
                    "target_artifact": r.target_artifact,
                    "locator": r.locator,
                    "passed": r.passed,
                    "detail": r.detail,
                }
                for r in self.results
            ],
        }


class T11RequirementMapper(RequirementMapper):
    """Canonical RequirementMapper adapter with explicit assert_all_mandatory_mapped() gate."""

    def assert_all_mandatory_mapped(self) -> None:
        unmapped = [item.req_id for item in self._items if item.mandatory and item.predicate is None]
        if unmapped:
            raise UnmappedMandatoryRequirementError(f"Unmapped mandatory requirements: {', '.join(unmapped)}")


def build_t11_requirement_mapper() -> T11RequirementMapper:
    """Bind every T11 §10 requirement to an executable verifier check via canonical RequirementMapper."""
    mapper = T11RequirementMapper()
    specs = [
        ExecutableRequirement(
            req_id="T11-R1",
            description="100% municipal review comments closed with sheet, Delta & quantified deltas",
            target_artifact="comment_response_letter.md",
            locator="Response Matrix",
            mandatory=True,
            predicate=lambda ctx: _fmt(
                verify_comment_closure(ctx["task_data"]["review_comments"], ctx["solution"]["review_comments"])
            ),
        ),
        ExecutableRequirement(
            req_id="T11-R2",
            description="Zero geometry/clearance/sight-triangle/ADA conflicts across all trees",
            target_artifact="streetscape_t11_revised.json",
            locator="trees_revised",
            mandatory=True,
            predicate=lambda ctx: _fmt(
                verify_all_trees(
                    ctx["solution"]["trees_revised"],
                    ctx["task_data"]["obstacles"],
                    ctx["task_data"]["clearances_m"],
                    float(ctx["task_data"].get("min_tree_spacing_m", 7.62)),
                    float(ctx["task_data"].get("root_barrier_credit_m", 0.0)),
                )
            ),
        ),
        ExecutableRequirement(
            req_id="T11-R3",
            description="100% approved species whitelist & overhead mature-height compliance",
            target_artifact="streetscape_t11_revised.json",
            locator="trees_revised",
            mandatory=True,
            predicate=lambda ctx: _fmt(
                check_species_and_height(
                    ctx["solution"]["trees_revised"],
                    ctx["task_data"]["obstacles"],
                    ctx["task_data"]["approved_species"],
                    float(ctx["task_data"].get("overhead_max_height_m", 7.62)),
                    float(ctx["task_data"].get("max_species_share", 0.30)),
                )
            ),
        ),
        ExecutableRequirement(
            req_id="T11-R4",
            description="1:1 Plan vs Plant Schedule species/total reconciliation & Revision Block sync",
            target_artifact="plant_schedule_revised.csv",
            locator="Species Totals",
            mandatory=True,
            predicate=lambda ctx: _fmt(
                reconcile_plan_vs_schedule(
                    ctx["solution"]["trees_revised"],
                    ctx["solution"]["plant_schedule"],
                    ctx["solution"]["revision_block"],
                )
            ),
        ),
        ExecutableRequirement(
            req_id="T11-R5",
            description="Statutory frontage tree count conservation (planted + justified waiver/in-lieu)",
            target_artifact="streetscape_t11_revised.json",
            locator="Summary Metrics",
            mandatory=True,
            predicate=lambda ctx: _fmt(verify_statutory_count_and_waiver(ctx["task_data"], ctx["solution"])),
        ),
        ExecutableRequirement(
            req_id="T11-R6",
            description="Updated tree pit / root barrier / structural soil detail sheet references",
            target_artifact="streetscape_t11_revised.json",
            locator="detail_sheets_updated",
            mandatory=True,
            predicate=lambda ctx: (
                bool(ctx["solution"].get("detail_sheets_updated")),
                "Detail sheets updated"
                if ctx["solution"].get("detail_sheets_updated")
                else "Missing updated detail sheet references",
            ),
        ),
    ]
    for spec in specs:
        mapper.register(spec)
    return mapper


def _fmt(res: tuple[bool, list[str]]) -> tuple[bool, str]:
    ok, errs = res
    return (True, "PASS") if ok else (False, "; ".join(errs))


def run_t11_verification(task_data: Mapping[str, Any], solution: Mapping[str, Any]) -> MappingAuditReport:
    mapper = build_t11_requirement_mapper()
    mapper.assert_all_mandatory_mapped()
    results = mapper.verify_all({"task_data": task_data, "solution": solution})
    failed_mandatory = tuple(r.req_id for r in mapper.mandatory_failures(results))
    failed_veto = tuple(r.req_id for r in results if (not r.passed) and (r.req_id in VETO_REQUIREMENT_IDS))
    passed_all = (not failed_mandatory) and (not failed_veto)
    return MappingAuditReport(
        results=tuple(results),
        unmapped_mandatory=(),
        failed_veto=failed_veto,
        failed_mandatory=failed_mandatory,
        passed_all=passed_all,
    )
