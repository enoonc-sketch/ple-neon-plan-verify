"""T26 Structural Change-Control & Cross-Package ICD Verifier.

Implements the four veto gates and six pitfall assertions defined in T26:
  Gate 1: check_comment_coverage (100% PE/SE closure + anti-deferral interception)
  Gate 2: propagate_impact_graph (cross-package closure + 4-way Plan/Schedule/Detail/Spec + Delta)
  Gate 3: audit_cross_package_icd (TOC+grout==BOB, anchor, reaction, material, poured-foundation)
  Gate 4: verify_revised_calcs (post-revision DCR <= 1.00, ACI 318 Ch. 17 cracked + SDC)
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


class ImpactPropagationGraph:
    """Directed graph V = V_BP1 U V_BP2 U V_Spec for cross-package change closure."""

    def __init__(self, edges: Iterable[tuple[str, str]] = ()) -> None:
        self._adj: dict[str, set[str]] = {}
        for src, dst in edges:
            self.add_edge(src, dst)

    def add_edge(self, src: str, dst: str) -> None:
        self._adj.setdefault(src, set()).add(dst)
        self._adj.setdefault(dst, set())

    def reachable_closure(self, seed_nodes: Iterable[str]) -> set[str]:
        visited: set[str] = set()
        q: deque[str] = deque()
        for s in seed_nodes:
            if s not in visited:
                visited.add(s)
                q.append(s)
        while q:
            cur = q.popleft()
            for nxt in self._adj.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        return visited

    def compute_all_closures(
        self,
        seeds_by_comment: Mapping[str, Sequence[str]],
    ) -> dict[str, set[str]]:
        return {cid: self.reachable_closure(seeds) for cid, seeds in seeds_by_comment.items()}

_DEFERRAL_REGEX = re.compile(
    r"\b(?:defer(?:red)?\s+to\s+shop\s+drawings?|by\s+contractor|"
    r"contractor\s+to\s+(?:design|verify|resolve)|"
    r"tbd|to\s+be\s+determined|resolve\s+in\s+field)\b|"
    r"(?:交由施工方|深化图解决|施工单位自行|待定)",
    re.IGNORECASE,
)

_VALID_DISPOSITIONS = {
    "accepted & revised",
    "accepted and revised",
    "clarification — no change required",
    "clarification - no change required",
    "clarification",
}

_REQUIRED_FOUR_WAY_ARTIFACTS = ("plan", "schedule", "detail", "spec")
_DCR_SELF_REPORT_TOL = 0.05


@dataclass(frozen=True)
class Defect:
    gate: str
    code: str
    severity: str  # VETO | WARNING
    entity_id: str
    message: str


@dataclass(frozen=True)
class GateSummary:
    passed: bool
    defects: tuple[Defect, ...] = field(default_factory=tuple)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def veto_defects(self) -> tuple[Defect, ...]:
        return tuple(d for d in self.defects if d.severity == "VETO")


def _norm_spec(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


# ---------------------------------------------------------------------------
# Gate 1: 100% PE/SE Comment Coverage & Anti-Deferral Interception
# ---------------------------------------------------------------------------
def check_comment_coverage(
    orig_comment_ids: Sequence[str],
    responses: Sequence[Mapping[str, Any]],
) -> GateSummary:
    defects: list[Defect] = []
    expected = {c.strip() for c in orig_comment_ids if c.strip()}
    seen: set[str] = set()

    for row in responses:
        cid = str(row.get("id", "")).strip()
        if not cid:
            defects.append(
                Defect(
                    "G1_COVERAGE",
                    "ERR_MISSING_ID",
                    "VETO",
                    "<empty>",
                    "Response row missing comment id.",
                )
            )
            continue
        if cid in seen:
            defects.append(
                Defect(
                    "G1_COVERAGE",
                    "ERR_DUPLICATE_ID",
                    "VETO",
                    cid,
                    f"Duplicate response for {cid}.",
                )
            )
        seen.add(cid)

        disp = str(row.get("disposition", "")).strip()
        if disp.lower() not in _VALID_DISPOSITIONS:
            defects.append(
                Defect(
                    "G1_COVERAGE",
                    "ERR_INVALID_DISPOSITION",
                    "VETO",
                    cid,
                    f"Invalid disposition '{disp}'.",
                )
            )

        response_text = " ".join(
            str(row.get(k, "")) for k in ("response_text", "resolution", "notes", "issue")
        )
        is_primary = bool(row.get("primary_structural", True))
        if is_primary and _DEFERRAL_REGEX.search(response_text):
            defects.append(
                Defect(
                    "G1_COVERAGE",
                    "ERR_FORBIDDEN_DEFERRAL",
                    "VETO",
                    cid,
                    f"Primary structural comment {cid} contains forbidden deferral phrase.",
                )
            )

        if "clarification" in disp.lower():
            if not row.get("evidence_refs"):
                defects.append(
                    Defect(
                        "G1_COVERAGE",
                        "ERR_CLARIFICATION_NO_EVIDENCE",
                        "VETO",
                        cid,
                        f"Clarification for {cid} lacks sheet/code/calc evidence references.",
                    )
                )
        elif not row.get("delta_tag"):
            defects.append(
                Defect(
                    "G1_COVERAGE",
                    "ERR_MISSING_DELTA_TAG",
                    "VETO",
                    cid,
                    f"Revised comment {cid} missing Addendum / Delta tag.",
                )
            )

    missing = sorted(expected - seen)
    for cid in missing:
        defects.append(
            Defect(
                "G1_COVERAGE",
                "ERR_UNANSWERED_COMMENT",
                "VETO",
                cid,
                f"PE comment {cid} has no response.",
            )
        )

    coverage_ratio = (len(expected & seen) / len(expected)) if expected else 1.0
    return GateSummary(
        passed=not any(d.severity == "VETO" for d in defects),
        defects=tuple(defects),
        metrics={
            "expected": len(expected),
            "answered": len(expected & seen),
            "coverage_ratio": coverage_ratio,
        },
    )


# ---------------------------------------------------------------------------
# Gate 2: Directed Impact Propagation Closure + 4-Way & Delta Indexing
# ---------------------------------------------------------------------------
def propagate_impact_graph(
    comments: Sequence[Mapping[str, Any]],
    dependency_edges: Sequence[tuple[str, str]],
    revision_logs: Mapping[str, Sequence[Mapping[str, Any]]],
) -> GateSummary:
    """Checks that every node in U*(c_k) is logged in BP-1 / BP-2 / Spec revision logs."""
    defects: list[Defect] = []
    graph = ImpactPropagationGraph(dependency_edges)

    logged_targets: set[str] = set()
    for pkg, entries in revision_logs.items():
        for entry in entries:
            target = str(entry.get("node_id") or entry.get("sheet") or "").strip()
            if target:
                logged_targets.add(target)
            for req_field in ("sheet", "grid", "delta_tag"):
                if not str(entry.get(req_field, "")).strip():
                    defects.append(
                        Defect(
                            "G2_PROPAGATION",
                            "ERR_INCOMPLETE_REVISION_INDEX",
                            "VETO",
                            f"{pkg}:{target or '<unknown>'}",
                            f"Revision entry in {pkg} missing required field '{req_field}'.",
                        )
                    )
            checked_ways = entry.get("four_way_check")
            if isinstance(checked_ways, Mapping):
                missing_ways = [
                    k for k in _REQUIRED_FOUR_WAY_ARTIFACTS if k not in checked_ways
                ]
                if missing_ways:
                    defects.append(
                        Defect(
                            "G2_PROPAGATION",
                            "ERR_FOUR_WAY_INCOMPLETE",
                            "VETO",
                            f"{pkg}:{target}",
                            f"4-way consistency check missing keys: {missing_ways}.",
                        )
                    )
            else:
                defects.append(
                    Defect(
                        "G2_PROPAGATION",
                        "ERR_FOUR_WAY_MISSING",
                        "VETO",
                        f"{pkg}:{target}",
                        "Revision entry missing four_way_check (plan/schedule/detail/spec).",
                    )
                )

    closure_total = 0
    closure_covered = 0
    for c in comments:
        cid = str(c.get("id", "")).strip()
        if "clarification" in str(c.get("disposition", "")).lower():
            continue
        seeds = list(c.get("seed_nodes") or [])
        if not seeds:
            seeds = list(c.get("bp1_impacts", [])) + list(c.get("bp2_impacts", []))
        closure = graph.reachable_closure(seeds)
        closure_total += len(closure)
        for node in sorted(closure):
            if node in logged_targets:
                closure_covered += 1
            else:
                defects.append(
                    Defect(
                        "G2_PROPAGATION",
                        "ERR_MISSED_CASCADED_NODE",
                        "VETO",
                        cid,
                        f"Cascaded node '{node}' in U*({cid}) is missing from revision logs.",
                    )
                )

    return GateSummary(
        passed=not any(d.severity == "VETO" for d in defects),
        defects=tuple(defects),
        metrics={"closure_nodes": closure_total, "covered_nodes": closure_covered},
    )


# ---------------------------------------------------------------------------
# Gate 3: Cross-Package ICD Byte-Level Reconciliation (Conflicts == 0)
# ---------------------------------------------------------------------------
def audit_cross_package_icd(
    shared_interfaces: Sequence[Mapping[str, Any]],
    material_sources: Sequence[Mapping[str, Any]] = (),
    elev_tol_m: float = 1e-4,
    force_tol_kn: float = 1e-3,
) -> GateSummary:
    defects: list[Defect] = []

    for row in shared_interfaces:
        grid = str(row.get("grid", "<unknown>")).strip()

        toc = float(row["toc_elev_m"])
        bob = float(row["bob_elev_m"])
        grout_m = float(row["grout_mm"]) / 1000.0
        elev_err = abs((bob - toc) - grout_m)
        if elev_err >= elev_tol_m:
            defects.append(
                Defect(
                    "G3_ICD",
                    "ERR_ELEVATION_MISMATCH",
                    "VETO",
                    grid,
                    (
                        f"Grid {grid}: (BOB {bob:.4f} - TOC {toc:.4f}) "
                        f"!= grout {grout_m:.4f} m (err={elev_err:.4f} m)."
                    ),
                )
            )

        a1 = _norm_spec(str(row.get("anchor_spec_bp1", "")))
        a2 = _norm_spec(str(row.get("anchor_spec_bp2", "")))
        if not a1 or a1 != a2:
            defects.append(
                Defect(
                    "G3_ICD",
                    "ERR_ANCHOR_SPEC_MISMATCH",
                    "VETO",
                    grid,
                    (
                        f"Grid {grid}: BP-1 anchor '{row.get('anchor_spec_bp1')}' "
                        f"!= BP-2 '{row.get('anchor_spec_bp2')}'."
                    ),
                )
            )

        for pair in (
            ("max_uplift_kn_bp1", "max_uplift_kn_bp2", "uplift"),
            ("max_shear_kn_bp1", "max_shear_kn_bp2", "shear"),
            ("max_comp_kn_bp1", "max_comp_kn_bp2", "compression"),
        ):
            k1, k2, label = pair
            if k1 in row or k2 in row:
                v1 = float(row.get(k1, float("nan")))
                v2 = float(row.get(k2, float("nan")))
                if abs(v1 - v2) > force_tol_kn:
                    defects.append(
                        Defect(
                            "G3_ICD",
                            "ERR_REACTION_MISMATCH",
                            "VETO",
                            grid,
                            f"Grid {grid}: BP-1 {label}={v1} kN != BP-2 {label}={v2} kN.",
                        )
                    )

        if (
            bool(row.get("foundation_already_poured", False))
            and not str(row.get("retrofit_scheme", "")).strip()
        ):
            defects.append(
                Defect(
                    "G3_ICD",
                    "ERR_POURED_FOUNDATION_NO_RETROFIT",
                    "VETO",
                    grid,
                    (
                        f"Grid {grid}: foundation already poured, "
                        "must specify post-installed/retrofit scheme."
                    ),
                )
            )

    for mat in material_sources:
        item = str(mat.get("material_id", "<material>"))
        vals = {
            src: _norm_spec(str(mat[src]))
            for src in ("notes", "specs", "schedules", "calcs")
            if src in mat
        }
        if len(set(vals.values())) > 1:
            defects.append(
                Defect(
                    "G3_ICD",
                    "ERR_MATERIAL_GRADE_CONFLICT",
                    "VETO",
                    item,
                    f"Material '{item}' conflicts across sources: {vals}.",
                )
            )

    return GateSummary(
        passed=not any(d.severity == "VETO" for d in defects),
        defects=tuple(defects),
        metrics={"interfaces_checked": len(shared_interfaces), "conflicts": len(defects)},
    )


# ---------------------------------------------------------------------------
# Gate 4: Independent Structural Calc Verification (DCR <= 1.00 & ACI/AISC Rules)
# ---------------------------------------------------------------------------
def verify_revised_calcs(calc_items: Sequence[Mapping[str, Any]]) -> GateSummary:
    defects: list[Defect] = []
    max_dcr = 0.0

    for item in calc_items:
        cid = str(item.get("calc_id") or item.get("comment_id") or "<calc>")
        dcr_post = float(item.get("dcr_post", 999.0))
        max_dcr = max(max_dcr, dcr_post)

        if dcr_post > 1.0:
            defects.append(
                Defect(
                    "G4_CALCS",
                    "ERR_DCR_EXCEEDS_UNITY",
                    "VETO",
                    cid,
                    f"Revised member {cid} fails unity check: DCR_post={dcr_post:.3f} > 1.00.",
                )
            )

        if item.get("element_type") == "anchor_group":
            if not bool(item.get("cracked_concrete", False)):
                defects.append(
                    Defect(
                        "G4_CALCS",
                        "ERR_UNCRACKED_CONCRETE_ASSUMED",
                        "VETO",
                        cid,
                        (
                            f"Anchor calc {cid} assumed uncracked concrete; "
                            "ACI 318 Ch. 17 requires cracked concrete default."
                        ),
                    )
                )

            sdc = str(item.get("seismic_design_category", "")).upper()
            if sdc in ("C", "D", "E", "F") and not bool(
                item.get("seismic_ductility_or_omega0_checked", False)
            ):
                defects.append(
                    Defect(
                        "G4_CALCS",
                        "ERR_SEISMIC_ANCHOR_UNCHECKED",
                        "VETO",
                        cid,
                        (
                            f"Anchor calc {cid} in SDC {sdc} missing "
                            "ACI 318 17.10.5 ductility / Omega_0 verification."
                        ),
                    )
                )

            if all(k in item for k in ("n_ua_kn", "phi_nn_kn", "v_ua_kn", "phi_vn_kn")):
                n_ratio = float(item["n_ua_kn"]) / max(float(item["phi_nn_kn"]), 1e-9)
                v_ratio = float(item["v_ua_kn"]) / max(float(item["phi_vn_kn"]), 1e-9)
                interaction_53 = (n_ratio ** (5.0 / 3.0)) + (v_ratio ** (5.0 / 3.0))
                if interaction_53 > 1.0 + 1e-6:
                    defects.append(
                        Defect(
                            "G4_CALCS",
                            "ERR_ANCHOR_INTERACTION_FAIL",
                            "VETO",
                            cid,
                            (
                                f"Anchor {cid} ACI 318 Ch. 17 interaction = "
                                f"{interaction_53:.3f} > 1.00 "
                                f"(N_ratio={n_ratio:.3f}, V_ratio={v_ratio:.3f})."
                            ),
                        )
                    )
                if (
                    abs(interaction_53 - dcr_post) > _DCR_SELF_REPORT_TOL
                    and dcr_post < interaction_53
                ):
                    defects.append(
                        Defect(
                            "G4_CALCS",
                            "ERR_DCR_SELF_REPORT_INCONSISTENT",
                            "VETO",
                            cid,
                            (
                                f"Anchor {cid} reported DCR_post={dcr_post:.3f} "
                                f"< recomputed interaction {interaction_53:.3f}."
                            ),
                        )
                    )

        if (
            item.get("element_type") == "base_plate"
            and bool(item.get("oversized_holes", False))
            and not bool(item.get("plate_washer_weld_checked", False))
        ):
            defects.append(
                Defect(
                    "G4_CALCS",
                    "ERR_OVERSIZED_HOLE_NO_WASHER_WELD",
                    "VETO",
                    cid,
                    (
                        f"Base plate {cid} uses oversized holes "
                        "without welded plate washer verification."
                    ),
                )
            )

    return GateSummary(
        passed=not any(d.severity == "VETO" for d in defects),
        defects=tuple(defects),
        metrics={"calcs_checked": len(calc_items), "max_dcr_post": round(max_dcr, 4)},
    )


def run_t26_verification_gates(
    orig_comment_ids: Sequence[str],
    change_ctrl: Mapping[str, Any],
    dependency_edges: Sequence[tuple[str, str]],
    revision_logs: Mapping[str, Sequence[Mapping[str, Any]]],
    calc_items: Sequence[Mapping[str, Any]],
) -> GateSummary:
    """Runs all four T26 quantitative veto gates and aggregates results."""
    g1 = check_comment_coverage(orig_comment_ids, change_ctrl.get("comments", ()))
    g2 = propagate_impact_graph(
        change_ctrl.get("comments", ()),
        dependency_edges,
        revision_logs,
    )
    g3 = audit_cross_package_icd(
        change_ctrl.get("shared_interfaces", ()),
        change_ctrl.get("material_sources", ()),
    )
    g4 = verify_revised_calcs(calc_items)

    all_defects = g1.defects + g2.defects + g3.defects + g4.defects
    return GateSummary(
        passed=g1.passed and g2.passed and g3.passed and g4.passed,
        defects=all_defects,
        metrics={
            "G1_COVERAGE": g1.metrics,
            "G2_PROPAGATION": g2.metrics,
            "G3_ICD": g3.metrics,
            "G4_CALCS": g4.metrics,
            "veto_count": sum(1 for d in all_defects if d.severity == "VETO"),
        },
    )
