"""P3-D3 Step 1 live verification tests for T03, T22, T23, and T25.

P3-D3 live test standard:
- Verify each newly promoted REGISTERED solver in the default registry without
  any mocks, monkeypatching, or fake modules (stdlib + pytest + real ple imports).
- Assert the registered SolverSpec has status == "REGISTERED".
- Dispatch a realistic work item (id, title carrying the action keyword,
  description, discipline, task_type) via ``reg.dispatch(...)`` and assert
  ``route == "SOLVER"`` with the exact expected ``solver_id``.
- Round-trip inputs through ``json.loads(json.dumps(...))`` to prove pure JSON
  compatibility, invoke through ``reg.invoke(...)``, and assert ``ok`` is True
  and ``error is None``.
- Invoke the underlying real solver function directly with identical
  (deep-copied where mutable) inputs and assert field-for-field equality
  (``==`` for dataclasses, dicts, and floats) against ``result.outputs``.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from decimal import Decimal
from typing import Any

from t02.test_t02_witness import HOLIDAYS_2026, WITNESS_DATE, _sample_inputs
from t03.test_t03_mv_conveyance import _sample_t03_network
from t12.test_t12_datacenter_site_ifc import _compliant_site_cfg
from t13.test_t13_auditor_verifier_solver import _synthetic_t13_fixture
from t19.unit.test_t19_mep_routing import _sample_t19_spec
from t22.test_t22_fire_convergence import (
    CRASH_LOG,
    GOOD_REPORT,
    ORIG_FDS,
    PATCHED_FDS_GOOD,
)
from t23.test_t23_les_mesh import _sample_t23_payload

from ple.engineering.les_mesh_solver import solve_t23_les_mesh
from ple.engineering.mep.mep_routing import (
    MepProblemSpec,
    OrthogonalStratifiedMepSolver,
    RackRowSpec,
)
from ple.engineering.mep.mep_verifier import AABB, ServiceSpec, SprinklerHead
from ple.engineering.t02_witness_solver import build_witness_package
from ple.engineering.t03_power_delivery_study import solve_nr_power_flow
from ple.engineering.t12_datacenter_site_ifc import validate_2d_zoning
from ple.engineering.t13_forensic_estimate_auditor import (
    LineItemAudit,
    MarkupRates,
    build_reconciliation_bridge,
)
from ple.engineering.t21_staggered_mep_optimizer import calc_hydraulics_dw
from ple.engineering.t25_pcw_flushing_calculator import bsria_bg29_min_velocity_m_s
from ple.solvers.fire_convergence_planner import run_t22_pipeline_offline
from ple.solvers.registry import (
    _coerce_t02_inputs,
    _coerce_t13_inputs,
    _coerce_t19_inputs,
    _coerce_t21_inputs,
    get_default_registry,
)


def test_t03_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "electrical.power_flow.t03"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T03",
        "title": "Run MV power flow study for conveyance network",
        "description": "Execute Newton-Raphson power flow analysis for MV power delivery.",
        "discipline": "electrical",
        "task_type": "power_flow",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    json_inputs = json.loads(json.dumps({"net": _sample_t03_network()}))
    direct_net = copy.deepcopy(json_inputs["net"])

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = solve_nr_power_flow(net=direct_net)
    assert invocation.outputs == direct_result


def test_t22_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "fire_safety.fds_convergence.t22"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T22",
        "title": "Verify fds convergence offline rerun artifact",
        "description": "Validate patched FDS input and convergence rerun report offline.",
        "discipline": "fire_safety",
        "task_type": "fds_convergence",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    raw_inputs = {
        "instruction_text": "FDS convergence rerun",
        "original_fds_text": ORIG_FDS,
        "crash_log_text": CRASH_LOG,
        "patched_fds_text": PATCHED_FDS_GOOD,
        "report_markdown": GOOD_REPORT,
        "t_end_s": 600.0,
    }
    json_inputs = json.loads(json.dumps(raw_inputs))
    direct_kwargs = copy.deepcopy(json_inputs)

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = run_t22_pipeline_offline(**direct_kwargs)
    assert invocation.outputs == direct_result


def test_t23_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "fire_safety.les_mesh.t23"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T23",
        "title": "Generate les multimesh domain configuration",
        "description": "Compute LES multi-mesh resolution and memory-bounded decomposition.",
        "discipline": "fire_safety",
        "task_type": "les_mesh",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    json_inputs = json.loads(json.dumps({"payload": _sample_t23_payload()}))
    direct_payload = copy.deepcopy(json_inputs["payload"])

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = solve_t23_les_mesh(direct_payload)
    assert invocation.outputs == direct_result


def test_t25_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "commissioning_hydronics.flushing.t25"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T25",
        "title": "Calculate pcw flushing minimum velocity",
        "description": "Determine BSRIA BG 29 minimum flushing velocity for 4-inch NPS pipe.",
        "discipline": "commissioning_hydronics",
        "task_type": "pcw_flushing",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    json_inputs = json.loads(json.dumps({"nps_in": 4.0}))

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = bsria_bg29_min_velocity_m_s(4.0)
    assert invocation.outputs == direct_result


def test_t21_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "mep.routing.t21"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T21",
        "title": "Check staggered MEP piping hydraulics pressure drop",
        "description": "Compute Darcy-Weisbach hydraulics for staggered MEP routing waypoints.",
        "discipline": "mep",
        "task_type": "mep_hydraulics",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    raw_inputs = {
        "waypoints": [
            [0.0, 0.0, 3.75],
            [10.0, 0.0, 3.75],
            [10.0, 1.0, 3.75],
            [14.0, 1.0, 3.75],
            [14.0, 0.0, 3.75],
            [25.0, 0.0, 3.75],
            [25.0, 1.0, 3.75],
            [29.0, 1.0, 3.75],
            [29.0, 0.0, 3.75],
            [40.0, 0.0, 3.75],
            [40.0, 1.0, 3.75],
            [44.0, 1.0, 3.75],
            [44.0, 0.0, 3.75],
            [60.0, 0.0, 3.75],
        ],
        "d_in_m": 0.2027,
        "flow_m3_s": 0.065,
        "k_map": {"90": 0.15},
    }
    json_inputs = json.loads(json.dumps(raw_inputs))

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_waypoints = [tuple(pt) for pt in json_inputs["waypoints"]]
    direct_result = calc_hydraulics_dw(
        waypoints=direct_waypoints,
        d_in_m=0.2027,
        flow_m3_s=0.065,
        k_map={90: 0.15},
    )
    assert invocation.outputs == direct_result


def test_t21_adapter_passthrough_and_normalization() -> None:
    raw: dict[str, Any] = {
        "waypoints": [[0.0, 0.0, 0.0]],
        "d_in_m": 0.2027,
        "flow_m3_s": 0.065,
        "k_map": {"45": 0.2, "90": 0.9},
        "extra_unknown_key": {"keep": True},
    }
    snapshot = copy.deepcopy(raw)

    coerced = _coerce_t21_inputs(raw)
    assert coerced["k_map"] == {45: 0.2, 90: 0.9}
    assert all(isinstance(k, int) for k in coerced["k_map"])
    assert coerced["waypoints"] == [(0.0, 0.0, 0.0)]
    assert isinstance(coerced["waypoints"][0], tuple)
    assert coerced["extra_unknown_key"] == {"keep": True}
    # 原 inputs dict（含嵌套容器）不被修改
    assert raw == snapshot
    assert all(isinstance(k, str) for k in raw["k_map"])
    assert isinstance(raw["waypoints"][0], list)

    # 已是 int 键与 tuple 航点时原样透传，未知键保留
    already_typed = {
        "waypoints": [(0.0, 0.0, 0.0)],
        "d_in_m": 0.2027,
        "flow_m3_s": 0.065,
        "k_map": {45: 0.2, 90: 0.9},
        "custom_tag": "passthrough",
    }
    already_snapshot = copy.deepcopy(already_typed)

    passed = _coerce_t21_inputs(already_typed)
    assert passed["k_map"] == {45: 0.2, 90: 0.9}
    assert passed["k_map"] is already_typed["k_map"]
    assert passed["waypoints"] == [(0.0, 0.0, 0.0)]
    assert passed["waypoints"] is already_typed["waypoints"]
    assert passed["custom_tag"] == "passthrough"
    assert already_typed == already_snapshot


def test_t19_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "mep.routing.t19"
    reg = get_default_registry()

    solver_spec = reg.get(solver_id)
    assert solver_spec is not None
    assert solver_spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T19",
        "title": "Run orthogonal stratified mep routing for data hall",
        "description": "Solve stratified data hall MEP routing with clash repair.",
        "discipline": "mep",
        "task_type": "mep_routing",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    problem_spec = _sample_t19_spec()
    inputs = {"spec": json.loads(json.dumps(dataclasses.asdict(problem_spec)))}

    invocation = reg.invoke(decision, inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = OrthogonalStratifiedMepSolver().solve(_sample_t19_spec())
    assert invocation.outputs == direct_result


def test_t19_adapter_passthrough_and_build() -> None:
    problem_spec = _sample_t19_spec()

    # 1) 已建 MepProblemSpec 实例原样透传（同一对象），其他键保留
    typed_inputs = {
        "spec": problem_spec,
        "max_repair_iters": 4,
        "custom_extra": "preserve",
    }
    passed = _coerce_t19_inputs(typed_inputs)
    assert passed["spec"] is problem_spec
    assert passed["max_repair_iters"] == 4
    assert passed["custom_extra"] == "preserve"

    # 2) asdict (+ JSON 往返) dict 构建出 MepProblemSpec，且不修改原 inputs
    raw_inputs = {
        "spec": json.loads(json.dumps(dataclasses.asdict(problem_spec))),
        "max_repair_iters": 6,
    }
    snapshot = copy.deepcopy(raw_inputs)

    coerced = _coerce_t19_inputs(raw_inputs)
    built = coerced["spec"]
    assert isinstance(built, MepProblemSpec)
    assert isinstance(built.services["CHW"], ServiceSpec)
    assert isinstance(built.rows[0], RackRowSpec)
    assert isinstance(built.service_sources["CHW"], tuple)
    assert all(isinstance(v, tuple) for v in built.crah_ports.values())
    assert all(
        isinstance(obs, AABB)
        and isinstance(obs.bmin, tuple)
        and isinstance(obs.bmax, tuple)
        for obs in built.obstacles
    )
    assert all(
        isinstance(spr, SprinklerHead) and isinstance(spr.pos, tuple)
        for spr in built.sprinklers
    )
    assert coerced["max_repair_iters"] == 6

    # 原 inputs dict 及其嵌套字段不被修改
    assert raw_inputs == snapshot
    assert isinstance(raw_inputs["spec"], dict)
    assert isinstance(raw_inputs["spec"]["service_sources"]["CHW"], list)


def test_t02_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "commissioning_schedule.witness.t02"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T02",
        "title": "Build commissioning witness schedule package",
        "description": "Generate deterministic witness test package and solar window schedule.",
        "discipline": "commissioning_schedule",
        "task_type": "witness_schedule",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    json_inputs = json.loads(
        json.dumps(
            {
                "inputs": _sample_inputs(),
                "witness_date_iso": WITNESS_DATE,
                "holidays_iso": HOLIDAYS_2026,
                "solar_window": ["10:00", "14:30"],
            }
        )
    )

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = build_witness_package(
        _sample_inputs(),
        WITNESS_DATE,
        HOLIDAYS_2026,
        solar_window=("10:00", "14:30"),
    )
    assert invocation.outputs == direct_result


def test_t12_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "bim_ifc.datacenter_site.t12"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T12",
        "title": "Audit data center site ifc 2D zoning compliance",
        "description": "Run deterministic 2D zoning audit on site configuration.",
        "discipline": "bim_ifc",
        "task_type": "ifc_model",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    json_cfg = json.loads(json.dumps(_compliant_site_cfg()))
    direct_cfg = copy.deepcopy(json_cfg)

    invocation = reg.invoke(decision, {"site_cfg": json_cfg})
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = validate_2d_zoning(direct_cfg)
    assert invocation.outputs == direct_result


def test_t13_live_registered_json_invoke_matches_direct_call() -> None:
    solver_id = "cost_estimation.forensic.t13"
    reg = get_default_registry()

    spec = reg.get(solver_id)
    assert spec is not None
    assert spec.status == "REGISTERED"

    work_item = {
        "id": "WI-P3D3-T13",
        "title": "Run forensic estimate audit reconciliation bridge",
        "description": "Reconcile contractor estimate line items and markups.",
        "discipline": "cost_estimation",
        "task_type": "estimate_audit",
    }
    decision = reg.dispatch(work_item)
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == solver_id

    items, orig_markups = _synthetic_t13_fixture()
    rates = MarkupRates(
        gc_rate=Decimal("0.10"),
        ohp_rate=Decimal("0.10"),
        contingency_rate=Decimal("0.20"),
        escalation_factor=Decimal("1.05"),
        soft_cost_rate=Decimal("0.15"),
        bond_coi_rate=Decimal("0.02"),
    )

    serialized_items = [
        {
            k: str(v) if isinstance(v, Decimal) else v
            for k, v in dataclasses.asdict(item).items()
        }
        for item in items
    ]
    serialized_markups = {k: str(v) for k, v in orig_markups.items()}
    serialized_rates = {
        k: str(v) for k, v in dataclasses.asdict(rates).items()
    }

    json_inputs = json.loads(
        json.dumps(
            {
                "items": serialized_items,
                "orig_markups_dollars": serialized_markups,
                "audited_rates": serialized_rates,
            }
        )
    )

    invocation = reg.invoke(decision, json_inputs)
    assert invocation.ok is True
    assert invocation.error is None

    direct_result = build_reconciliation_bridge(items, orig_markups, rates)
    assert invocation.outputs == direct_result


def test_t02_adapter_solar_window_tuple() -> None:
    raw = {"solar_window": ["09:00", "15:00"], "ramp_time_s": 90}
    snapshot = copy.deepcopy(raw)

    coerced = _coerce_t02_inputs(raw)
    assert coerced["solar_window"] == ("09:00", "15:00")
    assert isinstance(coerced["solar_window"], tuple)
    assert coerced["ramp_time_s"] == 90
    assert raw == snapshot
    assert isinstance(raw["solar_window"], list)

    already_tuple = ("09:00", "15:00")
    typed = {"solar_window": already_tuple, "witness_date_iso": "2026-06-15"}
    typed_snapshot = copy.deepcopy(typed)

    passed = _coerce_t02_inputs(typed)
    assert passed["solar_window"] is already_tuple
    assert passed["witness_date_iso"] == "2026-06-15"
    assert typed == typed_snapshot


def test_t13_adapter_decimal_coercion() -> None:
    raw_inputs: dict[str, Any] = {
        "items": [
            {
                "row": 1,
                "code": "DIV-26-01",
                "desc": "Switchgear assembly",
                "orig_qty": "2",
                "orig_unit": "EA",
                "orig_rate": "125000.50",
                "orig_ext_reported": "250001.00",
                "orig_formula": "=C2*E2",
                "audit_qty": "2",
                "audit_unit": "EA",
                "audit_rate": "120000.25",
                "is_om_non_capital": False,
                "finding_type": "Rate Adjusted",
                "evidence": "Vendor quote Q-101",
            }
        ],
        "orig_markups_dollars": {
            "gc": "25000.10",
            "ohp": "27500.11",
        },
        "audited_rates": {
            "gc_rate": "0.10",
            "ohp_rate": "0.10",
            "contingency_rate": "0.20",
            "escalation_factor": "1.05",
            "soft_cost_rate": "0.15",
            "bond_coi_rate": "0.02",
        },
        "extra_note": "keep",
    }
    snapshot = copy.deepcopy(raw_inputs)

    coerced = _coerce_t13_inputs(raw_inputs)
    assert len(coerced["items"]) == 1
    item = coerced["items"][0]
    assert isinstance(item, LineItemAudit)
    assert item.orig_qty == Decimal("2")
    assert item.orig_rate == Decimal("125000.50")
    assert item.orig_ext_reported == Decimal("250001.00")
    assert item.audit_qty == Decimal("2")
    assert item.audit_rate == Decimal("120000.25")
    assert all(
        isinstance(v, Decimal)
        for v in (
            item.orig_qty,
            item.orig_rate,
            item.orig_ext_reported,
            item.audit_qty,
            item.audit_rate,
        )
    )

    assert coerced["orig_markups_dollars"] == {
        "gc": Decimal("25000.10"),
        "ohp": Decimal("27500.11"),
    }
    assert all(
        isinstance(v, Decimal) for v in coerced["orig_markups_dollars"].values()
    )

    rates = coerced["audited_rates"]
    assert isinstance(rates, MarkupRates)
    assert rates == MarkupRates(
        gc_rate=Decimal("0.10"),
        ohp_rate=Decimal("0.10"),
        contingency_rate=Decimal("0.20"),
        escalation_factor=Decimal("1.05"),
        soft_cost_rate=Decimal("0.15"),
        bond_coi_rate=Decimal("0.02"),
    )
    assert coerced["extra_note"] == "keep"

    # 原 dict 及其嵌套内容不被修改
    assert raw_inputs == snapshot
    assert isinstance(raw_inputs["items"][0], dict)
    assert isinstance(raw_inputs["orig_markups_dollars"]["gc"], str)
    assert isinstance(raw_inputs["audited_rates"], dict)

    # 已建实例原样透传
    typed_items = [item]
    typed_markups = {
        "gc": Decimal("25000.10"),
        "ohp": Decimal("27500.11"),
    }
    typed_inputs = {
        "items": typed_items,
        "orig_markups_dollars": typed_markups,
        "audited_rates": rates,
    }
    typed_snapshot = copy.deepcopy(typed_inputs)

    passed = _coerce_t13_inputs(typed_inputs)
    assert passed["items"] is typed_items
    assert passed["orig_markups_dollars"] is typed_markups
    assert passed["audited_rates"] is rates
    assert typed_inputs == typed_snapshot
