from __future__ import annotations

import pytest

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)
from ple.quality.t18_requirement_bindings import build_t18_requirement_mapper


def test_parser_extracts_t18_standards_files_and_constraints() -> None:
    text = (
        "Verify and reconstruct emergency spillway rating curve per USDA NRCS TR-60, "
        "USBR Design of Small Dams, HEC-HMS, HEC-RAS, and FEMA P-94 using spillway_t18.json. "
        "Enforce mass_err < 1e-4, dZ < 0.01 m, and FB >= 0.60 m. Output report.pdf and summary.csv."
    )
    parsed = parse_instruction(text)
    assert "spillway_t18.json" in parsed.files
    assert "summary.csv" in parsed.files and "pdf" in parsed.formats and "json" in parsed.formats
    assert "verify" in parsed.verbs
    assert any("0.60" in c or "0.01" in c for c in parsed.constraints)


def test_dag_t18_topological_order_blocked_and_cycle_error() -> None:
    dag = WorkDAG(
        [
            WorkNode("W1_EXTRACT", "Extract SI schema", phase="PLAN"),
            WorkNode("W2_RATING_CURVE", "Rating curve", phase="WORK", depends_on=["W1_EXTRACT"]),
            WorkNode("W3_ROUTING_DUAL", "Dual routing", phase="WORK", depends_on=["W2_RATING_CURVE"], max_retries=0),
            WorkNode("W4_EROSION_RETROFIT", "Erosion & retrofit", phase="WORK", depends_on=["W3_ROUTING_DUAL"]),
            WorkNode("W5_REPORT_GEN", "Report generation", phase="WORK", depends_on=["W4_EROSION_RETROFIT"]),
            WorkNode("W6_VERIFY_GATES", "Verify G1-G7", phase="VERIFY", depends_on=["W5_REPORT_GEN"]),
            WorkNode("W7_FINALIZE", "Finalize", phase="FINALIZE", depends_on=["W6_VERIFY_GATES"]),
        ]
    )
    order = dag.validate_acyclic()
    assert order == [
        "W1_EXTRACT",
        "W2_RATING_CURVE",
        "W3_ROUTING_DUAL",
        "W4_EROSION_RETROFIT",
        "W5_REPORT_GEN",
        "W6_VERIFY_GATES",
        "W7_FINALIZE",
    ]

    blocked = dag.mark_failed("W3_ROUTING_DUAL", "mass balance exceeded")
    assert "W4_EROSION_RETROFIT" in blocked and "W7_FINALIZE" in blocked
    assert dag.get("W7_FINALIZE").status == NodeStatus.BLOCKED

    with pytest.raises(CycleError):
        WorkDAG(
            [
                WorkNode("A", "step A", phase="WORK", depends_on=["B"]),
                WorkNode("B", "step B", phase="WORK", depends_on=["A"]),
            ]
        )


def test_budget_manager_canonical_21600s_split_and_cancel() -> None:
    now = [0.0]
    mgr = BudgetManager(total_timeout_s=21600.0, split=BudgetSplit(), clock=lambda: now[0])
    assert mgr.phase_budget_s("PLAN") == pytest.approx(2160.0)
    assert mgr.phase_budget_s("WORK") == pytest.approx(14040.0)
    assert mgr.phase_budget_s("VERIFY") == pytest.approx(3672.0)
    assert mgr.phase_budget_s("FINALIZE") == pytest.approx(300.0)

    assert mgr.can_start_work_item(600.0) is True
    now[0] = 21350.0
    assert mgr.must_enter_finalize() is True
    assert mgr.safe_call_timeout_s(300.0, "FINALIZE") <= mgr.remaining_s()

    mgr.mark_cancelled()
    assert mgr.must_enter_finalize() is True
    assert mgr.can_start_verify() is False


def test_requirement_mapper_unmapped_error_and_t18_12_of_12_pass() -> None:
    raw_mapper = RequirementMapper()
    with pytest.raises(UnmappedMandatoryRequirementError):
        raw_mapper.register(
            ExecutableRequirement(
                req_id="REQ-UNMAPPED",
                description="Missing predicate",
                target_artifact="report.md",
                locator="Section 1",
                mandatory=True,
                predicate=None,
            )
        )

    mapper = build_t18_requirement_mapper()
    bundle = {
        "spillway_review_report.md": (
            "# Section 1 Executive Findings\n"
            "## Section 2 Review Comment Root-Cause Matrix\n"
            "## Section 3 Reconstructed Stage-Discharge Rating Curve\n"
            "## Section 4 Reservoir Flood Routing & Freeboard Verification\n"
            "## Section 5 Exit Channel Stability\n"
        ),
        "reconstructed_rating_curve.csv": (
            "wse_m,h_res_m,q_energy_n_high_m3s,q_energy_n_low_m3s,q_naive_weir_m3s,overest_pct\n"
            "109.2,1.0,17.2,18.4,20.4,18.6\n"
        ),
        "flood_routing_summary.csv": (
            "case_id,clogging_frac,manning_n,z_peak_mp_m,z_peak_rk4_m,freeboard_m,v_max_m_s,tau0_pa,overall_pass\n"
            "Case_3,1.0,0.048,109.34,109.34,0.66,3.12,192.0,True\n"
        ),
        "spillway_verification_ledger.json": {
            "gates": {
                "dual_solver_pass": True,
                "dual_roughness_pass": True,
                "clogging_matrix_pass": True,
                "erosion_checked": True,
                "retrofit_verified_pass": True,
            }
        },
    }
    results = mapper.verify_all(bundle)
    assert len(results) == 12
    assert RequirementMapper.mandatory_failures(results) == []
