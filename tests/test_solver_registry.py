"""Unit and dry-run tests for P2-D2 Solver Registry (M5).

Covers:
- Default 14-item pairing table integrity (REGISTERED / PARTIAL / NOT_STARTED)
- list_solvers() filtering and register() validation
- 3-axis scoring math (discipline +2.0, task_type +3.0, action +1.5 cap +4.5, standard +1.0)
- Hard discipline gate and discipline-only non-dispatch
- Explicit fallback reasons (no_matching_solver, solver_not_started:<id>, ambiguous_tie:<ids>)
- Domain dispatch across all 14 REGISTERED solvers (P3-D3 complete)
- NOT_STARTED explicit fallback (synthetic spec; no real solver remains NOT_STARTED)
- invoke() deterministic execution, error/missing-input fallback, and non-exemption invariant
- execute_work_item_with_registry() staged-flow wiring + ledger evidence + verifier/Critic gate
- Simulated dry-run walkthroughs for T03 (electrical), T14 (civil_geotech), and T19 (MEP)
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from ple.solvers.registry import (
    MIN_DISPATCH_SCORE,
    PAIRING_TABLE,
    DispatchDecision,
    SolverExecutionResult,
    SolverRegistry,
    SolverSpec,
    dispatch,
    get_default_registry,
    list_solvers,
)
from ple.solvers.registry_wiring import (
    execute_work_item_with_registry,
    record_solver_evidence,
)


@dataclass
class _StubTaskPlan:
    task_id: str
    discipline: str
    governing_standard: str
    objective: str = ""
    constraints: tuple[str, ...] = ()


def test_pairing_table_has_all_14_authoritative_entries() -> None:
    """All 14 §三.2 pairing items must be present with exact agreed statuses."""
    assert len(PAIRING_TABLE) == 14
    by_code = {spec.pairing_code: spec for spec in PAIRING_TABLE}
    expected_codes = {
        "T03",
        "T14",
        "T19",
        "T21",
        "T27",
        "T28",
        "T29",
        "T22",
        "T23",
        "T24",
        "T25",
        "T13",
        "T02",
        "T12",
    }
    assert set(by_code.keys()) == expected_codes
    # P2-D5 verification fix F-2 (updated by F-5): D5 item 3 promoted T27 to
    # REGISTERED; verification completed the T24/T29 adapters and live-invoked
    # the real solvers, promoting them too. PARTIAL drops 9 -> 6.
    # P3-D3 step 1 promoted T03/T22/T23/T25 (dict/scalar entries verified live,
    # no adapter needed); PARTIAL drops 6 -> 2 (T19/T21 remain).
    # P3-D3 step 2 promoted T21 via input adapter (10 REGISTERED);
    # PARTIAL drops 2 -> 1 (T19 remains).
    # P3-D3 step 3 promoted T19 via solve_mep_routing wrapper + adapter
    # (11 REGISTERED); PARTIAL drops 1 -> 0.
    # P3-D3 step 4 promoted T02/T12/T13 (entrypoints recorded; T02/T13 via
    # input adapters, T12 dict-in); NOT_STARTED drops 3 -> 0.
    # All 14 pairing items are REGISTERED.
    assert {c for c, s in by_code.items() if s.status == "REGISTERED"} == {
        "T02",
        "T03",
        "T12",
        "T13",
        "T14",
        "T19",
        "T21",
        "T22",
        "T23",
        "T24",
        "T25",
        "T27",
        "T28",
        "T29",
    }
    assert {c for c, s in by_code.items() if s.status == "NOT_STARTED"} == set()
    assert len([s for s in PAIRING_TABLE if s.status == "PARTIAL"]) == 0


def test_list_solvers_excludes_not_started_by_default_and_filters_discipline() -> None:
    # P3-D3 step 4: default table has no NOT_STARTED left (14/14 REGISTERED),
    # so the default list now returns all 14; exclusion logic is unchanged.
    active = list_solvers()
    assert len(active) == 14
    assert all(s.status != "NOT_STARTED" for s in active)

    all_specs = list_solvers(include_not_started=True)
    assert len(all_specs) == 14

    structural = list_solvers(discipline="structural")
    assert {s.pairing_code for s in structural} == {"T27", "T28", "T29"}

    # Chinese discipline alias normalization
    geotech = list_solvers(discipline="土建")
    assert [s.pairing_code for s in geotech] == ["T14"]


def test_register_rejects_duplicate_and_invalid_specs() -> None:
    reg = SolverRegistry()
    spec = SolverSpec(
        solver_id="test.solver.one",
        name="Test Solver",
        pairing_code="TX1",
        discipline="electrical",
        task_types=("power_flow",),
        action_keywords=("ybus",),
        governing_standards=("IEEE 399",),
        module_path="ple.engineering.t03_power_delivery_study",
        entrypoint="solve_nr_power_flow",
        secondary_entrypoints=(),
        input_spec="dict",
        output_spec="dict",
        applicability="Unit test",
        status="PARTIAL",
    )
    reg.register(spec)
    with pytest.raises(ValueError, match="Duplicate solver_id"):
        reg.register(spec)

    # replace=True succeeds
    reg.register(spec, replace=True)
    assert reg.get("test.solver.one") == spec

    # Active solver without entrypoint is rejected
    with pytest.raises(ValueError, match="must define module_path and entrypoint"):
        SolverSpec(
            solver_id="bad.solver",
            name="Bad",
            pairing_code="TX2",
            discipline="electrical",
            task_types=("power_flow",),
            action_keywords=("ybus",),
            governing_standards=(),
            module_path="ple.engineering.t03_power_delivery_study",
            entrypoint="",
            secondary_entrypoints=(),
            input_spec="",
            output_spec="",
            applicability="",
            status="REGISTERED",
        )


def test_three_axis_scoring_math_and_action_cap() -> None:
    """Verify exact weights: discipline +2.0, task_type +3.0, action +1.5 (cap +4.5), std +1.0."""
    plan = _StubTaskPlan(
        task_id="T03",
        discipline="electrical",
        governing_standard="IEEE 399",
    )
    # Hits discipline (+2.0) + task_type (+3.0) + 4 action keywords (capped at +4.5) + standard (+1.0) = 10.5
    item = {
        "id": "w_t03_01",
        "title": "Run power_flow Newton-Raphson study",
        "description": "Build ybus matrix and verify bus voltage with 潮流计算",
        "depends_on": [],
    }
    decision = dispatch(item, task_plan=plan)
    assert decision.matched is True
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.pairing_code == "T03"
    assert decision.score == pytest.approx(2.0 + 3.0 + 4.5 + 1.0)


def test_discipline_only_match_does_not_dispatch() -> None:
    """Matching discipline (+2.0) with zero task_type/action hits must fall back."""
    plan = _StubTaskPlan(task_id="T99", discipline="electrical", governing_standard="IEEE 399")
    item = {
        "id": "w_generic",
        "title": "Write executive summary memo",
        "description": "Summarize project scope and review notes for client.",
        "depends_on": [],
    }
    decision = dispatch(item, task_plan=plan)
    assert decision.matched is False
    assert decision.route == "MODEL_WORKER"
    assert decision.solver is None
    assert decision.reason == "no_matching_solver"
    assert decision.score < MIN_DISPATCH_SCORE


def test_cross_discipline_hard_gate_blocks_mismatch() -> None:
    """Electrical discipline must never dispatch geotechnical settlement solver."""
    plan = _StubTaskPlan(task_id="T03", discipline="electrical", governing_standard="NFPA 70")
    item = {
        "id": "w_cross",
        "title": "Clay footing consolidation settlement check",
        "description": "Compute footing_settlement in clay strata",
        "depends_on": [],
    }
    decision = dispatch(item, task_plan=plan)
    assert decision.matched is False
    assert decision.route == "MODEL_WORKER"
    assert decision.reason == "no_matching_solver"


@pytest.mark.parametrize(
    ("discipline", "standard", "title", "description", "expected_code"),
    [
        (
            "electrical",
            "IEEE 399",
            "潮流计算",
            "执行牛顿-拉夫逊 power flow 与导纳矩阵计算",
            "T03",
        ),
        (
            "civil_geotech",
            "ASTM D2435",
            "基础沉降校核",
            "计算黏土地基 consolidation settlement 与 footing 沉降",
            "T14",
        ),
        (
            "mep",
            "TIA-942",
            "Data hall orthogonal stratified MEP routing",
            "Route CRAH supply/return headers with orthogonal stratified layout",
            "T19",
        ),
        (
            "mep",
            "ASME B31.9",
            "Staggered hall hydraulics and fabrication angle check",
            "Run Darcy-Weisbach hydraulics and verify fabrication angle constraints",
            "T21",
        ),
        (
            "structural",
            "ASCE 7-22",
            "屋面风荷载与隔板计算",
            "Calculate wind velocity pressure qz and kz for roof diaphragm",
            "T27",
        ),
        (
            "structural",
            "ASCE 7-22",
            "结构抗震基底剪力分析",
            "Compute seismic base shear and earthquake response spectrum",
            "T28",
        ),
        (
            "structural",
            "SDI",
            "屋面板极限状态优化",
            "Optimize roof deck design and check zone six limit state uplift",
            "T29",
        ),
        (
            "fire_safety",
            "NFPA 92",
            "FDS 网格收敛规划",
            "Run FDS fire dynamics grid sensitivity and convergence plan",
            "T22",
        ),
        (
            "fire_safety",
            "NIST FDS",
            "LES 嵌套网格与 D* 分辨率计算",
            "Calculate D* and design nested mesh multimesh for LES",
            "T23",
        ),
        (
            "hvac_economics",
            "NIST Handbook 135",
            "冷凝水全生命周期成本分析",
            "Run yearly LCCA and thermal utilities NPV for condensate recovery",
            "T24",
        ),
        (
            "commissioning_hydronics",
            "BSRIA BG 29",
            "PCW 管网冲洗最小流速计算",
            "Compute PCW flushing min velocity per BSRIA BG29",
            "T25",
        ),
        (
            "cost_estimation",
            "AACE 18R-97",
            "Forensic cost estimate audit",
            "Audit BOQ and cost_estimate deviations",
            "T13",
        ),
        (
            "commissioning_schedule",
            "ASHRAE Guideline 0",
            "Witness test commissioning schedule",
            "Prepare IST witness_schedule and test milestones",
            "T02",
        ),
        (
            "bim_ifc",
            "ISO 16739",
            "Data center site IFC model check",
            "Validate openBIM IFC geometry for datacenter site",
            "T12",
        ),
    ],
)
def test_all_14_active_solvers_dispatch_accurately(
    discipline: str,
    standard: str,
    title: str,
    description: str,
    expected_code: str,
) -> None:
    plan = _StubTaskPlan(
        task_id=expected_code,
        discipline=discipline,
        governing_standard=standard,
    )
    item = {"id": f"w_{expected_code.lower()}", "title": title, "description": description}
    decision = dispatch(item, task_plan=plan)
    assert decision.matched is True
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.pairing_code == expected_code


def test_not_started_solvers_explicitly_fallback_without_force_pairing() -> None:
    synthetic_id = "synthetic.placeholder.t99"
    synthetic_spec = SolverSpec(
        solver_id=synthetic_id,
        name="Synthetic Not-Started Placeholder Solver",
        pairing_code="T99",
        discipline="synthetic_discipline",
        task_types=("synthetic_placeholder",),
        action_keywords=("synthetic placeholder",),
        governing_standards=(),
        module_path="",
        entrypoint="",
        secondary_entrypoints=(),
        applicability="Synthetic spec for NOT_STARTED fallback regression test.",
        input_spec="",
        output_spec="",
        status="NOT_STARTED",
        notes="P3-D3: synthetic NOT_STARTED spec after all 14 real solvers reached REGISTERED.",
    )
    reg = SolverRegistry((synthetic_spec,))

    work_item = {
        "id": "WI-SYNTH-NOT-STARTED",
        "title": "Run synthetic placeholder verification",
        "description": "Dispatch test for a NOT_STARTED solver fallback path.",
        "discipline": "synthetic_discipline",
        "task_type": "synthetic_placeholder",
    }
    decision = reg.dispatch(work_item)
    assert decision.matched is False
    assert decision.route == "MODEL_WORKER"
    assert decision.solver is None
    assert decision.reason == f"solver_not_started:{synthetic_id}"


def test_ambiguous_tie_falls_back_explicitly() -> None:
    reg = SolverRegistry(
        (
            SolverSpec(
                solver_id="custom.alpha",
                name="Alpha",
                pairing_code="A1",
                discipline="structural",
                task_types=("beam_check",),
                action_keywords=("bending",),
                governing_standards=(),
                module_path="pkg.alpha",
                entrypoint="run",
                secondary_entrypoints=(),
                input_spec="dict",
                output_spec="dict",
                applicability="Alpha",
                status="REGISTERED",
            ),
            SolverSpec(
                solver_id="custom.beta",
                name="Beta",
                pairing_code="B1",
                discipline="structural",
                task_types=("beam_check",),
                action_keywords=("bending",),
                governing_standards=(),
                module_path="pkg.beta",
                entrypoint="run",
                secondary_entrypoints=(),
                input_spec="dict",
                output_spec="dict",
                applicability="Beta",
                status="REGISTERED",
            ),
        )
    )
    decision = reg.dispatch(
        {
            "id": "w_tie",
            "discipline": "structural",
            "title": "Run beam_check for bending",
            "description": "",
        }
    )
    assert decision.matched is False
    assert decision.route == "MODEL_WORKER"
    assert decision.solver is None
    assert decision.reason == "ambiguous_tie:custom.alpha,custom.beta"


def test_invoke_missing_inputs_and_runtime_error_fallback() -> None:
    reg = get_default_registry()
    plan = _StubTaskPlan(task_id="T28", discipline="structural", governing_standard="ASCE 7")
    decision = reg.dispatch(
        {
            "id": "w_t28",
            "title": "Compute seismic base shear",
            "description": "seismic_load analysis",
        },
        task_plan=plan,
    )
    assert decision.matched is True

    # Missing structured inputs -> explicit fallback
    res_missing = reg.invoke(decision, inputs=None)
    assert res_missing.ok is False
    assert res_missing.fallback_to_model is True
    assert res_missing.error == "missing_structured_inputs"
    assert res_missing.requires_verification is True

    # Runtime exception inside solver -> explicit fallback with error detail
    def _boom(data: dict[str, Any]) -> dict[str, Any]:
        raise ValueError(f"bad spectrum input: {list(data.keys())}")

    res_err = reg.invoke(decision, inputs={"sds": -1.0}, callable_override=_boom)
    assert res_err.ok is False
    assert res_err.fallback_to_model is True
    assert res_err.error is not None and "ValueError" in res_err.error
    assert res_err.requires_verification is True


def test_solver_result_cannot_be_exempted_from_verification() -> None:
    with pytest.raises(ValueError, match="cannot be exempted"):
        SolverExecutionResult(
            solver_id="structural.seismic.t28",
            ok=True,
            outputs={"base_shear_kn": 100.0},
            requires_verification=False,
        )


def test_staged_wiring_solver_path_records_ledger_and_skips_model_worker() -> None:
    ledger: dict[str, Any] = {}
    worker_called = False

    def _model_worker(
        work_item: Mapping[str, Any], decision: DispatchDecision, reason: str | None
    ) -> dict[str, Any]:
        nonlocal worker_called
        worker_called = True
        return {"fallback": reason}

    def _stub_t28(data: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ok", "base_shear_kn": data["weight_kn"] * data["cs"]}

    plan = _StubTaskPlan(task_id="T28", discipline="structural", governing_standard="ASCE 7-22")
    item = {
        "id": "wi_seismic_01",
        "title": "Calculate seismic base shear",
        "description": "Perform seismic_load check per ASCE 7-22",
    }
    outcome = execute_work_item_with_registry(
        item,
        task_plan=plan,
        structured_inputs={"weight_kn": 5000.0, "cs": 0.12},
        ledger=ledger,
        model_worker=_model_worker,
        callable_override=_stub_t28,
        evidence_level="E2",
    )

    assert worker_called is False
    assert outcome.executed_by == "SOLVER"
    assert outcome.fallback_reason is None
    assert outcome.requires_verification is True
    assert len(outcome.evidence_ids) == 1
    assert outcome.evidence_ids[0].startswith("ev_solver_t28_wi_seismic_01_")
    assert outcome.solver_result is not None
    assert outcome.solver_result.outputs == {"status": "ok", "base_shear_kn": 600.0}
    assert ledger["evidence_ids"] == list(outcome.evidence_ids)
    assert ledger["evidence"][0]["evidence_level"] == "E2"
    assert ledger["evidence"][0]["requires_verification"] is True


def test_staged_wiring_fallback_path_invokes_model_worker_never_silent_skip() -> None:
    ledger: dict[str, Any] = {}
    captured: list[tuple[str, str | None]] = []

    def _model_worker(
        work_item: Mapping[str, Any], decision: DispatchDecision, reason: str | None
    ) -> dict[str, Any]:
        captured.append((str(work_item["id"]), reason))
        return {"handled_by": "model_worker", "reason": reason}

    # Case 1: NOT_STARTED solver -> explicit fallback to model worker.
    # P3-D3 step 4: all 14 real solvers are REGISTERED, so use a synthetic
    # NOT_STARTED spec in its own registry to keep covering this path.
    synthetic_spec = SolverSpec(
        solver_id="synthetic.placeholder.t99",
        name="Synthetic Not-Started Placeholder Solver",
        pairing_code="T99",
        discipline="cost_estimation",
        task_types=("estimate_audit",),
        action_keywords=("estimate", "forensic", "cost audit", "boq"),
        governing_standards=("AACE 18R-97",),
        module_path="",
        entrypoint="",
        secondary_entrypoints=(),
        input_spec="",
        output_spec="",
        applicability="Synthetic spec for NOT_STARTED fallback regression test.",
        status="NOT_STARTED",
        notes="P3-D3: synthetic NOT_STARTED spec after all 14 real solvers reached REGISTERED.",
    )
    plan = _StubTaskPlan(task_id="T13", discipline="cost_estimation", governing_standard="AACE 18R-97")
    item = {
        "id": "wi_t13_01",
        "title": "Forensic cost estimate audit",
        "description": "Review BOQ cost_estimate variance",
    }
    outcome = execute_work_item_with_registry(
        item,
        task_plan=plan,
        registry=SolverRegistry((synthetic_spec,)),
        ledger=ledger,
        model_worker=_model_worker,
    )
    assert outcome.executed_by == "MODEL_WORKER"
    assert outcome.fallback_reason == "solver_not_started:synthetic.placeholder.t99"
    assert outcome.worker_output == {
        "handled_by": "model_worker",
        "reason": "solver_not_started:synthetic.placeholder.t99",
    }
    assert captured == [("wi_t13_01", "solver_not_started:synthetic.placeholder.t99")]
    assert outcome.requires_verification is True


def test_record_solver_evidence_supports_custom_new_evidence_fn() -> None:
    recorded: list[dict[str, Any]] = []

    def _custom_new_evidence(ledger: Any, payload: dict[str, Any]) -> str:
        recorded.append(payload)
        return f"ledger_ev::{payload['work_item_id']}::{payload['evidence_level']}"

    spec = get_default_registry().get("civil_geotech.settlement.t14")
    assert spec is not None
    decision = DispatchDecision(
        matched=True,
        route="SOLVER",
        solver=spec,
        score=6.5,
        matched_signals=("discipline:civil_geotech", "task_type:footing_settlement"),
        reason="matched:civil_geotech.settlement.t14",
    )
    result = SolverExecutionResult(
        solver_id=spec.solver_id,
        ok=True,
        outputs={"total_settlement_mm": 42.5},
        requires_verification=True,
    )
    ev_ids = record_solver_evidence(
        ledger=object(),
        work_item={"id": "wi_t14_01"},
        decision=decision,
        result=result,
        evidence_level="E2",
        new_evidence_fn=_custom_new_evidence,
    )
    assert ev_ids == ("ledger_ev::wi_t14_01::E2",)
    assert len(recorded) == 1
    assert recorded[0]["source"] == "ple.solvers.t14_clay_settlement_verifier:solve_footing_settlement"


def test_dry_run_end_to_end_simulation_t03_t14_t19() -> None:
    """Simulated dry-run (mock stubs only; zero real eval/model calls) for T03, T14, T19."""
    scenarios: list[dict[str, Any]] = [
        {
            "plan": _StubTaskPlan("T03", "electrical", "IEEE 399"),
            "item": {
                "id": "wi_t03_pf",
                "title": "Run Newton-Raphson power flow and bus voltage check",
                "description": "Execute power_flow and ybus voltage regulation check.",
            },
            "inputs": {"buses": 4, "tolerance": 1e-6},
            "stub": lambda buses, tolerance: {
                "converged": True,
                "iterations": 4,
                "min_bus_pu": 0.968,
                "max_bus_pu": 1.012,
                "tolerance": tolerance,
                "buses": buses,
            },
            "expected_code": "T03",
        },
        {
            "plan": _StubTaskPlan("T14", "civil_geotech", "ASTM D2435"),
            "item": {
                "id": "wi_t14_settle",
                "title": "Compute clay footing consolidation settlement",
                "description": "Verify footing_settlement across discretized clay sublayers.",
            },
            "inputs": {"cfg": {"width_m": 3.0, "q_net_kpa": 150.0}, "dz_m": 0.25},
            "stub": lambda cfg, dz_m=0.25: {
                "total_settlement_mm": 38.4,
                "sublayer_dz_m": dz_m,
                "width_m": cfg["width_m"],
            },
            "expected_code": "T14",
        },
        {
            "plan": _StubTaskPlan("T19", "mep", "TIA-942"),
            "item": {
                "id": "wi_t19_route",
                "title": "Generate orthogonal stratified MEP routing for data hall",
                "description": "Connect CRAH units with orthogonal stratified mep_routing.",
            },
            "inputs": {"crah_count": 21, "layers": 3},
            "stub": lambda crah_count, layers: {
                "connected_crah": crah_count,
                "layers_used": layers,
                "clashes": 0,
            },
            "expected_code": "T19",
        },
    ]

    for sc in scenarios:
        ledger: dict[str, Any] = {}
        logs: list[str] = []
        outcome = execute_work_item_with_registry(
            sc["item"],
            task_plan=sc["plan"],
            structured_inputs=sc["inputs"],
            ledger=ledger,
            callable_override=sc["stub"],
            log_fn=logs.append,
        )
        assert outcome.executed_by == "SOLVER"
        assert outcome.decision.solver is not None
        assert outcome.decision.solver.pairing_code == sc["expected_code"]
        assert len(outcome.evidence_ids) == 1
        assert outcome.requires_verification is True
        assert any("[M5-REGISTRY]" in line for line in logs)

        # Simulated verifier.py + UnifiedCritic gate (never bypassed)
        verifier_pass = (
            outcome.requires_verification
            and outcome.solver_result is not None
            and outcome.solver_result.ok
            and len(outcome.evidence_ids) > 0
        )
        assert verifier_pass is True
