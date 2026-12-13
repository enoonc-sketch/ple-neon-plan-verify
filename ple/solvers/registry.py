"""PLE Solver Registry (M5) — Deterministic domain solver catalog and dispatcher.

Implements P2 Taskbook §三.2 (Overall Plan M5): every cognitive stage pairs with
a specialized deterministic tool rather than relying solely on the LLM worker.

================================================================================
M5 SOLVER PAIRING TABLE (14 ITEMS — AUTHORITATIVE AUDIT RECORD)
================================================================================
Note on unprovided signatures:
- Entries marked REGISTERED have verified module paths, entrypoints, and full
  parameter/return signatures from disk inspection.
- Entries marked PARTIAL (none remain after P3-D3) had verified module paths
  and entrypoint names with parameter lists not yet verified.
- Entries marked NOT_STARTED (none remain in the default table after P3-D3;
  the status is retained for synthetic/future specs) explicitly fall back to
  the model worker with reason `solver_not_started:<solver_id>`.

1. [REGISTERED]  电气 T03 潮流 (electrical)
  - Module: ple.engineering.t03_power_delivery_study
  - Entry:  solve_nr_power_flow(...), build_ybus(...)
2. [REGISTERED]  土建 T14 沉降 (civil_geotech)
  - Module: ple.solvers.t14_clay_settlement_verifier
  - Entry:  solve_footing_settlement(cfg: SettlementConfig, dz_m=0.25) -> SettlementResult
3. [REGISTERED]  MEP T19 路由 (mep)
  - Module: ple.engineering.mep.mep_routing
  - Entry:  OrthogonalStratifiedMepSolver.solve(...)
  - Aux:    ple.engineering.mep.mep_workflow:run_mep_pipeline(...),
              build_mep_work_dag(), build_mep_requirement_mapper()
4. [REGISTERED]  MEP T21 路由 (mep)
- Module: ple.engineering.t21_staggered_mep_optimizer
  - Entry:  StaggeredHallModel, calc_hydraulics_dw(...), verify_fabrication_angles(...)
5. [REGISTERED]  结构 T27 荷载 — 风荷载/隔板 (structural)
- Module: ple.engineering.wind_diaphragm
  - Entry:  calc_qz_kpa(z_m: float, site: SiteSpec, edition: str = "7-16") -> float
6. [REGISTERED]  结构 T28 荷载 — 抗震 (structural)
- Module: ple.engineering.seismic_t28
  - Entry:  solve_t28_seismic(data: dict) -> dict
7. [REGISTERED]  结构 T29 荷载 — 屋面板 (structural)
- Module: ple.engineering.roof_deck_t29
  - Entry:  optimize_roof_deck_design(...), check_zone_six_limit_states(...)
8. [REGISTERED]  消防 T22 FDS 收敛规划 (fire_safety)
- Module: ple.solvers.fire_convergence_planner
  - Entry:  run_t22_pipeline_offline(...), build_t22_dag(), build_t22_requirement_mapper()
9. [REGISTERED]  消防 T23 LES 网格 (fire_safety)
- Module: ple.engineering.les_mesh_solver
  - Entry:  solve_t23_les_mesh(...), calc_d_star(...), design_nested_multimesh(...)
10. [REGISTERED]  T24 冷凝水 LCC (hvac_economics)
- Module: ple.engineering.t24_condensate_lcca
  - Entry:  run_lcca_yearly(...), calc_thermal_utilities(...)
11. [REGISTERED]  T25 PCW 冲洗 (commissioning_hydronics)
- Module: ple.engineering.t25_pcw_flushing_calculator
  - Entry:  bsria_bg29_min_velocity_m_s(...), water_properties(...)
12. [REGISTERED]  T13 估算 (cost_estimation)
- Module: ple.engineering.t13_forensic_estimate_auditor / ple.tasks.t13_solver
  - Entry:  build_reconciliation_bridge(items, orig_markups_dollars, audited_rates)
13. [REGISTERED]  T02 见证排期 (commissioning_schedule)
- Module: ple.engineering.t02_witness_solver
  - Entry:  build_witness_package(inputs, witness_date_iso, holidays_iso, ...)
14. [REGISTERED]  T12 IFC (bim_ifc)
- Module: ple.engineering.t12_datacenter_site_ifc
  - Entry:  validate_2d_zoning(site_cfg), solve_grading_and_detention(site_cfg)
================================================================================
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

SolverStatus = Literal["REGISTERED", "PARTIAL", "NOT_STARTED"]
DispatchRoute = Literal["SOLVER", "MODEL_WORKER"]

# Scoring weights (initial engineering weights, not physical constants).
DISCIPLINE_WEIGHT: float = 2.0
TASK_TYPE_WEIGHT: float = 3.0
ACTION_KEYWORD_WEIGHT: float = 1.5
ACTION_KEYWORD_CAP: float = 4.5
STANDARD_BONUS_WEIGHT: float = 1.0
MIN_DISPATCH_SCORE: float = 3.5

_DISCIPLINE_ALIASES: dict[str, str] = {
    "electrical": "electrical",
    "power": "electrical",
    "power_systems": "electrical",
    "电气": "electrical",
    "电力": "electrical",
    "civil": "civil_geotech",
    "geotech": "civil_geotech",
    "geotechnical": "civil_geotech",
    "civil_geotech": "civil_geotech",
    "土建": "civil_geotech",
    "岩土": "civil_geotech",
    "地基": "civil_geotech",
    "mep": "mep",
    "mechanical": "mep",
    "hvac": "mep",
    "plumbing": "mep",
    "暖通": "mep",
    "机电": "mep",
    "structural": "structural",
    "structure": "structural",
    "结构": "structural",
    "fire": "fire_safety",
    "fire_safety": "fire_safety",
    "fire_protection": "fire_safety",
    "消防": "fire_safety",
    "hvac_economics": "hvac_economics",
    "lcc": "hvac_economics",
    "lcca": "hvac_economics",
    "life_cycle_cost": "hvac_economics",
    "全生命周期成本": "hvac_economics",
    "commissioning_hydronics": "commissioning_hydronics",
    "hydronics": "commissioning_hydronics",
    "flushing": "commissioning_hydronics",
    "冲洗": "commissioning_hydronics",
    "cost_estimation": "cost_estimation",
    "estimation": "cost_estimation",
    "cost": "cost_estimation",
    "估算": "cost_estimation",
    "造价": "cost_estimation",
    "commissioning_schedule": "commissioning_schedule",
    "commissioning": "commissioning_schedule",
    "witness": "commissioning_schedule",
    "见证排期": "commissioning_schedule",
    "bim_ifc": "bim_ifc",
    "bim": "bim_ifc",
    "ifc": "bim_ifc",
}


def normalize_discipline(raw: str | None) -> str:
    """Normalize a discipline label into a canonical registry key."""
    if not raw:
        return ""
    cleaned = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in _DISCIPLINE_ALIASES:
        return _DISCIPLINE_ALIASES[cleaned]
    for alias, canonical in _DISCIPLINE_ALIASES.items():
        if alias in cleaned:
            return canonical
    return cleaned


@dataclass(frozen=True)
class SolverSpec:
    """Metadata and lazy-binding descriptor for one deterministic solver."""

    solver_id: str
    name: str
    pairing_code: str
    discipline: str
    task_types: tuple[str, ...]
    action_keywords: tuple[str, ...]
    governing_standards: tuple[str, ...]
    module_path: str
    entrypoint: str
    secondary_entrypoints: tuple[str, ...]
    input_spec: str
    output_spec: str
    applicability: str
    status: SolverStatus
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.solver_id.strip():
            raise ValueError("solver_id must be a non-empty string")
        if not self.name.strip():
            raise ValueError("name must be a non-empty string")
        if not self.discipline.strip():
            raise ValueError("discipline must be a non-empty string")
        if self.status != "NOT_STARTED" and (
            not self.module_path.strip() or not self.entrypoint.strip()
        ):
            raise ValueError(
                f"Active solver '{self.solver_id}' must define module_path and entrypoint"
            )


@dataclass(frozen=True)
class DispatchDecision:
    """Deterministic routing outcome for a single work_item."""

    matched: bool
    route: DispatchRoute
    solver: SolverSpec | None
    score: float
    matched_signals: tuple[str, ...] = field(default_factory=tuple)
    reason: str = ""


@dataclass(frozen=True)
class SolverExecutionResult:
    """Result of executing a dispatched solver.

    Invariant: `requires_verification` is always True; deterministic solver
    outputs must still pass `ple/quality/verifier.py` and `UnifiedCritic`.
    """

    solver_id: str
    ok: bool
    outputs: Any
    evidence_ids: tuple[str, ...] = field(default_factory=tuple)
    fallback_to_model: bool = False
    error: str | None = None
    requires_verification: bool = True

    def __post_init__(self) -> None:
        if not self.requires_verification:
            raise ValueError(
                "Solver outputs cannot be exempted from verifier.py + UnifiedCritic"
            )


def _coerce_t14_inputs(
    inputs: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Builds SettlementConfig dataclasses from JSON-style dict inputs.

    The live path only ever carries JSON structured inputs (planner
    output), while ``solve_footing_settlement`` takes dataclass
    instances (``SettlementConfig`` / ``FootingSpec`` / ``SoilLayer``).
    Without this adapter a dispatched T14 item could never invoke from
    the staged flow: the registry would match, ``_invoke_callable``
    would pass a plain dict as ``cfg``, and attribute access inside the
    solver would raise ``AttributeError`` (verified locally). The import
    stays lazy so the registry itself imports no solver modules.
    """
    from ple.solvers.t14_clay_settlement_verifier import (
        FootingSpec,
        SettlementConfig,
        SoilLayer,
    )

    cfg_raw = inputs.get("cfg")
    if not isinstance(cfg_raw, Mapping):
        return inputs
    footing_raw = dict(cfg_raw.get("footing") or {})
    layers_raw = list(cfg_raw.get("layers") or [])
    rest = {
        key: value
        for key, value in cfg_raw.items()
        if key not in ("footing", "layers")
    }
    cfg = SettlementConfig(
        footing=FootingSpec(**footing_raw),
        layers=tuple(SoilLayer(**layer) for layer in layers_raw),
        **rest,
    )
    coerced = dict(inputs)
    coerced["cfg"] = cfg
    return coerced


def _coerce_t27_inputs(
    inputs: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Builds ``SiteSpec`` from JSON-style dict inputs for T27 ``calc_qz_kpa``.

    P2-D5 (D2 gap G-5): ``calc_qz_kpa(z_m: float, site: SiteSpec, edition: str = "7-16")``
    expects a ``SiteSpec`` dataclass instance. Lazy import keeps the registry
    decoupled from solver modules.
    """
    from ple.engineering.wind_diaphragm import SiteSpec

    site_raw = inputs.get("site")
    if not isinstance(site_raw, Mapping):
        return inputs
    coerced = dict(inputs)
    coerced["site"] = SiteSpec(**dict(site_raw))
    return coerced


def _coerce_t24_inputs(
    inputs: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Builds T24 dataclasses from JSON dict inputs for ``run_lcca_yearly``.

    P2-D5 (D2 gap G-5): coerces ``alt`` via ``AlternativeConfig.from_dict``,
    ``fin`` via ``FinancialConfig.from_dict``, and ``util`` via
    ``UtilityResult(**dict)`` — all three field sets verified on disk in
    ``ple/engineering/t24_condensate_lcca.py`` (verification fix F-5; the D5
    dialogue left ``util``/``fin`` uncoerced because their schemas were not
    in its context). Each field is coerced only when it arrives as a Mapping;
    already-built dataclass instances pass through untouched.
    """
    from ple.engineering.t24_condensate_lcca import (
        AlternativeConfig,
        FinancialConfig,
        UtilityResult,
    )

    coerced = dict(inputs)
    alt_raw = inputs.get("alt")
    if isinstance(alt_raw, Mapping):
        coerced["alt"] = AlternativeConfig.from_dict(dict(alt_raw))
    fin_raw = inputs.get("fin")
    if isinstance(fin_raw, Mapping):
        # JSON null for an optional field means "absent": from_dict treats
        # key *presence* as a value (float(None) raises), while a dataclasses
        # round-trip emits explicit nulls for the unset water/sewer split
        # (see F-5 live test). Strip nulls so the round-trip survives.
        coerced["fin"] = FinancialConfig.from_dict(
            {k: v for k, v in dict(fin_raw).items() if v is not None}
        )
    util_raw = inputs.get("util")
    if isinstance(util_raw, Mapping):
        coerced["util"] = UtilityResult(**dict(util_raw))
    return coerced


def _coerce_t29_inputs(
    inputs: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Builds T29 dataclasses from JSON dict inputs for ``optimize_roof_deck_design``.

    P2-D5 (D2 gap G-5): coerces mapping entries in ``deck_catalog`` into
    ``DeckSectionProps``, ``fastener_catalog_by_gauge`` entries into
    ``FastenerCandidate`` (JSON string gauge keys normalized back to int —
    JSON round-trips turn ``{20: [...]}`` into ``{"20": [...]}`` while the
    solver looks up ``deck.gauge`` as int), and ``zones`` into
    ``RoofZoneInput`` — all field sets verified on disk in
    ``ple/engineering/roof_deck_t29.py`` (verification fix F-5; the D5
    dialogue left fasteners/zones uncoerced because their schemas were not
    in its context). Each field is coerced only when it arrives in the
    expected container shape; already-built instances pass through untouched.
    ``diaph_geom`` stays a plain ``dict[str, float]`` (already the right type).
    """
    from ple.engineering.roof_deck_t29 import (
        DeckSectionProps,
        FastenerCandidate,
        RoofZoneInput,
    )

    coerced = dict(inputs)
    catalog_raw = inputs.get("deck_catalog")
    if isinstance(catalog_raw, (list, tuple)):
        coerced["deck_catalog"] = [
            DeckSectionProps(**dict(entry)) if isinstance(entry, Mapping) else entry
            for entry in catalog_raw
        ]
    fasteners_raw = inputs.get("fastener_catalog_by_gauge")
    if isinstance(fasteners_raw, Mapping):
        coerced["fastener_catalog_by_gauge"] = {
            (int(key) if isinstance(key, str) and key.lstrip("-").isdigit() else key): [
                FastenerCandidate(**dict(entry)) if isinstance(entry, Mapping) else entry
                for entry in value
            ]
            if isinstance(value, (list, tuple))
            else value
            for key, value in fasteners_raw.items()
        }
    zones_raw = inputs.get("zones")
    if isinstance(zones_raw, (list, tuple)):
        coerced["zones"] = [
            RoofZoneInput(**dict(entry)) if isinstance(entry, Mapping) else entry
            for entry in zones_raw
        ]
    return coerced


def _coerce_t21_inputs(inputs: Mapping[str, Any]) -> Mapping[str, Any]:
    """Coerce JSON-shaped inputs for T21 (mep.routing.t21 / calc_hydraulics_dw).

    P3-D3: JSON objects serialize integer dictionary keys as strings (e.g.
    ``k_map={"90": 0.15}``). ``calc_hydraulics_dw`` looks up integer bend
    angles in ``k_map``, so string keys are silently ignored and fall back to
    default K values, yielding a different pressure drop than direct Python
    calls with integer keys.

    This adapter copies the input mapping without mutating the caller's dict,
    normalizes numeric string keys in ``k_map`` back to ``int`` (guarded by
    ``key.lstrip("-").isdigit()``), converts list/tuple waypoint entries in
    ``waypoints`` to ``tuple``, passes already-typed containers through as-is,
    and preserves all unknown keys.
    """
    out: dict[str, Any] = dict(inputs)

    raw_k_map = out.get("k_map")
    if isinstance(raw_k_map, Mapping):
        needs_key_coercion = any(
            isinstance(k, str) and k.lstrip("-").isdigit() for k in raw_k_map
        )
        if needs_key_coercion or not isinstance(raw_k_map, dict):
            coerced_k_map: dict[Any, Any] = {}
            for k, v in raw_k_map.items():
                if isinstance(k, str) and k.lstrip("-").isdigit():
                    try:
                        coerced_k_map[int(k)] = v
                    except ValueError:
                        coerced_k_map[k] = v
                else:
                    coerced_k_map[k] = v
            out["k_map"] = coerced_k_map

    raw_waypoints = out.get("waypoints")
    if isinstance(raw_waypoints, (list, tuple)):
        already_list_of_tuples = isinstance(raw_waypoints, list) and all(
            isinstance(pt, tuple) for pt in raw_waypoints
        )
        if not already_list_of_tuples:
            out["waypoints"] = [
                tuple(pt) if isinstance(pt, (list, tuple)) else pt
                for pt in raw_waypoints
            ]

    return out


def _coerce_t19_inputs(inputs: Mapping[str, Any]) -> Mapping[str, Any]:
    """Coerce JSON-shaped inputs for T19 (mep.routing.t19 / solve_mep_routing).

    P3-D3: builds ``MepProblemSpec`` and its nested dataclasses
    (``ServiceSpec``, ``RackRowSpec``, ``AABB``, ``SprinklerHead``) plus
    ``Vec3`` tuples from a JSON-compatible mapping without mutating the
    caller's input dict. Already-constructed ``MepProblemSpec`` instances and
    other keys (such as ``max_repair_iters``) are passed through unchanged.
    """
    out: dict[str, Any] = dict(inputs)

    raw_spec = out.get("spec")
    if isinstance(raw_spec, Mapping):
        from ple.engineering.mep.mep_routing import MepProblemSpec, RackRowSpec
        from ple.engineering.mep.mep_verifier import AABB, ServiceSpec, SprinklerHead

        def _as_vec3(value: Any) -> Any:
            if isinstance(value, tuple):
                return value
            if isinstance(value, list):
                return tuple(value)
            return value

        spec_kwargs: dict[str, Any] = dict(raw_spec)

        raw_elevations = spec_kwargs.get("elevations_mm")
        if isinstance(raw_elevations, Mapping):
            spec_kwargs["elevations_mm"] = dict(raw_elevations)

        raw_services = spec_kwargs.get("services")
        if isinstance(raw_services, Mapping):
            spec_kwargs["services"] = {
                k: ServiceSpec(**dict(v)) if isinstance(v, Mapping) else v
                for k, v in raw_services.items()
            }

        raw_sources = spec_kwargs.get("service_sources")
        if isinstance(raw_sources, Mapping):
            spec_kwargs["service_sources"] = {
                k: _as_vec3(v) for k, v in raw_sources.items()
            }

        raw_rows = spec_kwargs.get("rows")
        if isinstance(raw_rows, (list, tuple)):
            coerced_rows: list[Any] = []
            for row in raw_rows:
                if isinstance(row, Mapping):
                    row_kwargs = dict(row)
                    raw_drops = row_kwargs.get("service_drop_xs_mm")
                    if isinstance(raw_drops, Mapping):
                        row_kwargs["service_drop_xs_mm"] = {
                            k: list(v) if isinstance(v, (list, tuple)) else v
                            for k, v in raw_drops.items()
                        }
                    coerced_rows.append(RackRowSpec(**row_kwargs))
                else:
                    coerced_rows.append(row)
            spec_kwargs["rows"] = coerced_rows

        raw_ports = spec_kwargs.get("crah_ports")
        if isinstance(raw_ports, Mapping):
            spec_kwargs["crah_ports"] = {
                k: _as_vec3(v) for k, v in raw_ports.items()
            }

        raw_obstacles = spec_kwargs.get("obstacles")
        if isinstance(raw_obstacles, (list, tuple)):
            coerced_obstacles: list[Any] = []
            for obs in raw_obstacles:
                if isinstance(obs, Mapping):
                    obs_kwargs = dict(obs)
                    if "bmin" in obs_kwargs:
                        obs_kwargs["bmin"] = _as_vec3(obs_kwargs["bmin"])
                    if "bmax" in obs_kwargs:
                        obs_kwargs["bmax"] = _as_vec3(obs_kwargs["bmax"])
                    coerced_obstacles.append(AABB(**obs_kwargs))
                else:
                    coerced_obstacles.append(obs)
            spec_kwargs["obstacles"] = coerced_obstacles

        raw_sprinklers = spec_kwargs.get("sprinklers")
        if isinstance(raw_sprinklers, (list, tuple)):
            coerced_sprinklers: list[Any] = []
            for spr in raw_sprinklers:
                if isinstance(spr, Mapping):
                    spr_kwargs = dict(spr)
                    if "pos" in spr_kwargs:
                        spr_kwargs["pos"] = _as_vec3(spr_kwargs["pos"])
                    coerced_sprinklers.append(SprinklerHead(**spr_kwargs))
                else:
                    coerced_sprinklers.append(spr)
            spec_kwargs["sprinklers"] = coerced_sprinklers

        out["spec"] = MepProblemSpec(**spec_kwargs)

    return out



def _coerce_t02_inputs(inputs: Mapping[str, Any]) -> Mapping[str, Any]:
    """Coerce JSON-shaped inputs for T02 (commissioning_schedule.witness.t02).

    P3-D3: JSON serializes ``solar_window: tuple[str, str]`` as a list.
    Converts ``solar_window`` from ``list`` to ``tuple`` without mutating the
    caller's dict; already-tuple values and all other keys pass through as-is.
    """
    out: dict[str, Any] = dict(inputs)

    raw_window = out.get("solar_window")
    if isinstance(raw_window, list):
        out["solar_window"] = tuple(raw_window)

    return out


_T13_LINE_ITEM_DECIMAL_FIELDS: tuple[str, ...] = (
    "orig_qty",
    "orig_rate",
    "orig_ext_reported",
    "audit_qty",
    "audit_rate",
)

_T13_MARKUP_RATE_DECIMAL_FIELDS: tuple[str, ...] = (
    "gc_rate",
    "ohp_rate",
    "contingency_rate",
    "escalation_factor",
    "soft_cost_rate",
    "bond_coi_rate",
)


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _coerce_t13_inputs(inputs: Mapping[str, Any]) -> Mapping[str, Any]:
    """Coerce JSON-shaped inputs for T13 (cost_estimation.forensic.t13).

    P3-D3: builds ``LineItemAudit`` / ``MarkupRates`` and converts numeric/string
    values in ``items``, ``orig_markups_dollars``, and ``audited_rates`` to
    ``Decimal`` via ``Decimal(str(v))`` without mutating the caller's dict.
    Already-constructed dataclass/Decimal inputs pass through unchanged.
    """
    out: dict[str, Any] = dict(inputs)

    raw_items = out.get("items")
    has_mapping_items = isinstance(raw_items, list) and any(
        isinstance(item, Mapping) for item in raw_items
    )
    raw_rates = out.get("audited_rates")
    has_mapping_rates = isinstance(raw_rates, Mapping)

    if has_mapping_items or has_mapping_rates:
        from ple.engineering.t13_forensic_estimate_auditor import (
            LineItemAudit,
            MarkupRates,
        )

        if has_mapping_items and isinstance(raw_items, list):
            coerced_items: list[Any] = []
            for item in raw_items:
                if isinstance(item, Mapping):
                    item_kwargs: dict[str, Any] = dict(item)
                    for field_name in _T13_LINE_ITEM_DECIMAL_FIELDS:
                        if field_name in item_kwargs:
                            item_kwargs[field_name] = _to_decimal(
                                item_kwargs[field_name]
                            )
                    coerced_items.append(LineItemAudit(**item_kwargs))
                else:
                    coerced_items.append(item)
            out["items"] = coerced_items

        if has_mapping_rates and isinstance(raw_rates, Mapping):
            rate_kwargs: dict[str, Any] = dict(raw_rates)
            for field_name in _T13_MARKUP_RATE_DECIMAL_FIELDS:
                if field_name in rate_kwargs:
                    rate_kwargs[field_name] = _to_decimal(rate_kwargs[field_name])
            out["audited_rates"] = MarkupRates(**rate_kwargs)

    raw_markups = out.get("orig_markups_dollars")
    if isinstance(raw_markups, Mapping):
        needs_markup_coercion = (not isinstance(raw_markups, dict)) or any(
            not isinstance(v, Decimal) for v in raw_markups.values()
        )
        if needs_markup_coercion:
            out["orig_markups_dollars"] = {
                k: _to_decimal(v) for k, v in raw_markups.items()
            }

    return out


_SOLVER_INPUT_ADAPTERS: dict[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]] = {
    "civil_geotech.settlement.t14": _coerce_t14_inputs,
    "structural.wind_diaphragm.t27": _coerce_t27_inputs,
    "hvac_economics.lcca.t24": _coerce_t24_inputs,
    "structural.roof_deck.t29": _coerce_t29_inputs,
    "mep.routing.t21": _coerce_t21_inputs,
    "mep.routing.t19": _coerce_t19_inputs,
    "commissioning_schedule.witness.t02": _coerce_t02_inputs,
    "cost_estimation.forensic.t13": _coerce_t13_inputs,
}


def _resolve_callable(module_path: str, entrypoint: str) -> Callable[..., Any]:
    """Lazily import `module_path` and resolve `entrypoint` (supports Class.method)."""
    module = importlib.import_module(module_path)
    target: Any = module
    for attr in entrypoint.split("."):
        target = getattr(target, attr)
    if not callable(target):
        raise TypeError(f"Resolved entrypoint '{module_path}:{entrypoint}' is not callable")
    return target  # type: ignore[no-any-return]


def _invoke_callable(
    func: Callable[..., Any],
    inputs: Mapping[str, Any],
) -> Any:
    """Invoke a resolved solver callable with structured inputs.

    Supports either passing `inputs` as a single dict argument (when the target
    signature expects a single positional dict parameter such as
    `solve_t28_seismic(data: dict)`) or unpacking keyword arguments.
    """
    if "args" in inputs or "kwargs" in inputs:
        args = tuple(inputs.get("args", ()))
        kwargs = dict(inputs.get("kwargs", {}))
        return func(*args, **kwargs)

    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return func(**dict(inputs))

    params = list(sig.parameters.values())
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    if (
        len(params) == 1
        and params[0].kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and params[0].name not in inputs
    ):
        return func(dict(inputs))

    if has_var_kw:
        return func(**dict(inputs))

    accepted = {
        p.name
        for p in params
        if p.kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    filtered = {k: v for k, v in inputs.items() if k in accepted}
    if not filtered and inputs:
        raise ValueError(
            f"None of the provided input keys {sorted(inputs.keys())} match "
            f"target signature {sig}"
        )
    return func(**filtered)


class SolverRegistry:
    """Registry and 3-axis deterministic dispatcher for PLE domain solvers."""

    def __init__(self, specs: tuple[SolverSpec, ...] = ()) -> None:
        self._specs: dict[str, SolverSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: SolverSpec, *, replace: bool = False) -> None:
        """Register a SolverSpec. Rejects duplicates unless replace=True."""
        if not replace and spec.solver_id in self._specs:
            raise ValueError(f"Duplicate solver_id: '{spec.solver_id}'")
        self._specs[spec.solver_id] = spec

    def get(self, solver_id: str) -> SolverSpec | None:
        """Retrieve a SolverSpec by its unique solver_id."""
        return self._specs.get(solver_id)

    def list_solvers(
        self,
        *,
        discipline: str | None = None,
        include_not_started: bool = False,
    ) -> list[SolverSpec]:
        """List registered solvers, optionally filtered by discipline."""
        norm_disc = normalize_discipline(discipline) if discipline else ""
        results: list[SolverSpec] = []
        for spec in self._specs.values():
            if not include_not_started and spec.status == "NOT_STARTED":
                continue
            if norm_disc and normalize_discipline(spec.discipline) != norm_disc:
                continue
            results.append(spec)
        return results

    def dispatch(
        self,
        work_item: Mapping[str, Any],
        *,
        task_plan: Any | None = None,
    ) -> DispatchDecision:
        """Select a deterministic solver for `work_item` or explicitly fall back.

        Scoring axes (total threshold >= MIN_DISPATCH_SCORE = 3.5):
1. Discipline compatibility: hard gate when discipline is provided; +2.0 on match.
2. Task type match: +3.0 when work_item task_type/text matches spec.task_types.
3. Action keyword match: +1.5 per distinct keyword hit in title/description, capped at +4.5.
4. Governing standard tie-breaker: +1.0 when governing_standard matches.

        Discipline match alone is never sufficient (requires >= 1 task_type or
        action_keyword hit). Unmatched, NOT_STARTED, or tied candidates always
        return an explicit MODEL_WORKER fallback reason (never silently skipped).
        """
        title = str(work_item.get("title") or "")
        description = str(work_item.get("description") or "")
        explicit_task_type = str(work_item.get("task_type") or "").strip().lower()
        raw_discipline = str(
            work_item.get("discipline")
            or (getattr(task_plan, "discipline", "") if task_plan is not None else "")
            or ""
        )
        raw_standard = str(
            work_item.get("governing_standard")
            or (
                getattr(task_plan, "governing_standard", "")
                if task_plan is not None
                else ""
            )
            or ""
        )

        norm_item_disc = normalize_discipline(raw_discipline)
        searchable_text = f"{title} {description} {explicit_task_type}".lower()
        norm_standard = raw_standard.lower()

        scored: list[tuple[float, SolverSpec, tuple[str, ...]]] = []

        for spec in self._specs.values():
            spec_disc = normalize_discipline(spec.discipline)
            signals: list[str] = []
            score = 0.0

            # Axis 1: Discipline gate & base score
            if norm_item_disc:
                if norm_item_disc != spec_disc:
                    continue
                score += DISCIPLINE_WEIGHT
                signals.append(f"discipline:{spec_disc}")

            # Axis 2: Task type match
            task_type_hit = False
            for ttype in spec.task_types:
                ttype_low = ttype.lower()
                if (
                    explicit_task_type == ttype_low
                    or ttype_low in searchable_text
                    or ttype_low.replace("_", " ") in searchable_text
                ):
                    task_type_hit = True
                    score += TASK_TYPE_WEIGHT
                    signals.append(f"task_type:{ttype}")
                    break

            # Axis 3: Action keyword hits (+1.5 each, capped at +4.5)
            action_hits: list[str] = []
            for kw in spec.action_keywords:
                if kw.lower() in searchable_text:
                    action_hits.append(kw)
            if action_hits:
                action_score = min(
                    len(action_hits) * ACTION_KEYWORD_WEIGHT, ACTION_KEYWORD_CAP
                )
                score += action_score
                for kw in action_hits[:3]:
                    signals.append(f"action:{kw}")

            # Discipline alone cannot dispatch a solver
            if not task_type_hit and not action_hits:
                continue

            # Axis 4: Governing standard disambiguation bonus
            if norm_standard:
                for std in spec.governing_standards:
                    if std.lower() in norm_standard:
                        score += STANDARD_BONUS_WEIGHT
                        signals.append(f"standard:{std}")
                        break

            if score >= MIN_DISPATCH_SCORE:
                scored.append((score, spec, tuple(signals)))

        if not scored:
            return DispatchDecision(
                matched=False,
                route="MODEL_WORKER",
                solver=None,
                score=0.0,
                matched_signals=(),
                reason="no_matching_solver",
            )

        scored.sort(key=lambda entry: entry[0], reverse=True)
        top_score, top_spec, top_signals = scored[0]

        # Check for tie at top score
        tied = [entry for entry in scored if entry[0] == top_score]
        if len(tied) > 1:
            tied_ids = ",".join(sorted(entry[1].solver_id for entry in tied))
            return DispatchDecision(
                matched=False,
                route="MODEL_WORKER",
                solver=None,
                score=top_score,
                matched_signals=top_signals,
                reason=f"ambiguous_tie:{tied_ids}",
            )

        if top_spec.status == "NOT_STARTED":
            return DispatchDecision(
                matched=False,
                route="MODEL_WORKER",
                solver=None,
                score=top_score,
                matched_signals=top_signals,
                reason=f"solver_not_started:{top_spec.solver_id}",
            )

        return DispatchDecision(
            matched=True,
            route="SOLVER",
            solver=top_spec,
            score=top_score,
            matched_signals=top_signals,
            reason=f"matched:{top_spec.solver_id}",
        )

    def invoke(
        self,
        decision: DispatchDecision,
        inputs: Mapping[str, Any] | None,
        *,
        callable_override: Callable[..., Any] | None = None,
    ) -> SolverExecutionResult:
        """Execute a dispatched solver deterministically, with explicit fallback on error."""
        if not decision.matched or decision.route != "SOLVER" or decision.solver is None:
            return SolverExecutionResult(
                solver_id="",
                ok=False,
                outputs=None,
                evidence_ids=(),
                fallback_to_model=True,
                error=f"Cannot invoke non-solver decision: {decision.reason}",
                requires_verification=True,
            )

        spec = decision.solver
        if spec.status == "NOT_STARTED":
            return SolverExecutionResult(
                solver_id=spec.solver_id,
                ok=False,
                outputs=None,
                evidence_ids=(),
                fallback_to_model=True,
                error=f"solver_not_started:{spec.solver_id}",
                requires_verification=True,
            )

        if inputs is None or not isinstance(inputs, Mapping) or len(inputs) == 0:
            return SolverExecutionResult(
                solver_id=spec.solver_id,
                ok=False,
                outputs=None,
                evidence_ids=(),
                fallback_to_model=True,
                error="missing_structured_inputs",
                requires_verification=True,
            )

        try:
            func = (
                callable_override
                if callable_override is not None
                else _resolve_callable(spec.module_path, spec.entrypoint)
            )
            call_inputs = inputs
            adapter = _SOLVER_INPUT_ADAPTERS.get(spec.solver_id)
            if adapter is not None and callable_override is None:
                call_inputs = adapter(inputs)
            outputs = _invoke_callable(func, call_inputs)
        except Exception as exc:  # noqa: BLE001 — explicit fallback boundary
            return SolverExecutionResult(
                solver_id=spec.solver_id,
                ok=False,
                outputs=None,
                evidence_ids=(),
                fallback_to_model=True,
                error=f"{type(exc).__name__}: {exc}",
                requires_verification=True,
            )

        return SolverExecutionResult(
            solver_id=spec.solver_id,
            ok=True,
            outputs=outputs,
            evidence_ids=(),
            fallback_to_model=False,
            error=None,
            requires_verification=True,
        )


# Authoritative 14-item M5 pairing table (strictly grounded in verified entrypoints).
PAIRING_TABLE: tuple[SolverSpec, ...] = (
    SolverSpec(
        solver_id="electrical.power_flow.t03",
        name="T03 Electrical Power Flow & Y-Bus Solver",
        pairing_code="T03",
        discipline="electrical",
        task_types=("power_flow", "load_flow", "power_delivery_study"),
        action_keywords=(
            "power flow",
            "newton-raphson",
            "ybus",
            "bus voltage",
            "潮流",
            "潮流计算",
            "导纳矩阵",
        ),
        governing_standards=("IEEE 399", "IEEE 141", "NFPA 70"),
        module_path="ple.engineering.t03_power_delivery_study",
        entrypoint="solve_nr_power_flow",
        secondary_entrypoints=("build_ybus",),
        input_spec=(
            "net: dict, case_id: str = 'Case_1', mode: str = 'future', "
            "is_contingency: bool = False, light_load_scale: float = 0.3, "
            "tol: float = 1e-09, max_iter: int = 50"
        ),
        output_spec="PowerFlowResult",
        applicability="Electrical power delivery study requiring Newton-Raphson power flow / Y-bus analysis.",
        status="REGISTERED",
        notes=(
            "P3-D3: dict-in entry verified live "
            "(dispatch + invoke with JSON inputs matches direct call); "
            "no input adapter needed."
        ),
    ),
    SolverSpec(
        solver_id="civil_geotech.settlement.t14",
        name="T14 Clay Footing Settlement Verifier",
        pairing_code="T14",
        discipline="civil_geotech",
        task_types=("clay_settlement", "footing_settlement", "consolidation_settlement"),
        action_keywords=(
            "settlement",
            "clay",
            "footing",
            "consolidation",
            "沉降",
            "固结沉降",
            "基础沉降",
        ),
        governing_standards=("ASTM D2435", "AASHTO", "Eurocode 7"),
        module_path="ple.solvers.t14_clay_settlement_verifier",
        entrypoint="solve_footing_settlement",
        secondary_entrypoints=(),
        input_spec="cfg: SettlementConfig, dz_m: float = 0.25",
        output_spec="SettlementResult",
        applicability="Geotechnical shallow footing consolidation settlement calculation in clay strata.",
        status="REGISTERED",
        notes="Full signature verified on disk.",
    ),
    SolverSpec(
        solver_id="mep.routing.t19",
        name="T19 Orthogonal Stratified MEP Routing Solver",
        pairing_code="T19",
        discipline="mep",
        task_types=("mep_routing", "orthogonal_mep_routing", "data_hall_mep_routing"),
        action_keywords=(
            "orthogonal",
            "stratified",
            "crah",
            "data hall",
            "mep routing",
            "正交路由",
            "分层路由",
            "管线路由",
        ),
        governing_standards=("ASHRAE", "TIA-942", "NFPA 75"),
        module_path="ple.engineering.mep.mep_routing",
        entrypoint="solve_mep_routing",
        secondary_entrypoints=(
            "ple.engineering.mep.mep_workflow:run_mep_pipeline",
            "ple.engineering.mep.mep_workflow:build_mep_work_dag",
            "ple.engineering.mep.mep_workflow:build_mep_requirement_mapper",
        ),
        input_spec="spec: MepProblemSpec, max_repair_iters: int = 6",
        output_spec="MepSolution",
        applicability="Data hall orthogonal stratified MEP routing and workflow verification.",
        status="REGISTERED",
        notes=(
            "P3-D3: module-level solve_mep_routing wrapper + adapter building "
            "MepProblemSpec from JSON dict; live-verified against direct call. "
            "Route-length optimization remains P4/P6."
        ),
    ),
    SolverSpec(
        solver_id="mep.routing.t21",
        name="T21 Staggered Hall MEP Optimizer & Hydraulics",
        pairing_code="T21",
        discipline="mep",
        task_types=("staggered_mep_routing", "mep_hydraulics", "fabrication_angle_check"),
        action_keywords=(
            "staggered",
            "hydraulics",
            "darcy-weisbach",
            "fabrication angle",
            "错列",
            "水力计算",
            "加工角度",
        ),
        governing_standards=("ASHRAE", "ASME B31.9"),
        module_path="ple.engineering.t21_staggered_mep_optimizer",
        entrypoint="calc_hydraulics_dw",
        secondary_entrypoints=("StaggeredHallModel", "verify_fabrication_angles"),
        input_spec=(
            "waypoints: list[Vec3], d_in_m: float, flow_m3_s: float, "
            "rho: float = 999.9, mu: float = 0.001428, rough_m: float = 4.5e-05, "
            "k_map: dict[int, float] | None = None"
        ),
        output_spec="dict",
        applicability="Staggered data hall MEP layout optimization, Darcy-Weisbach hydraulics, and fabrication angles.",
        status="REGISTERED",
        notes=(
            "P3-D3: adapter normalizes JSON string k_map keys back to int "
            "(string keys were silently ignored); live-verified against direct call."
        ),
    ),
    SolverSpec(
        solver_id="structural.wind_diaphragm.t27",
        name="T27 Wind Load & Diaphragm Solver",
        pairing_code="T27",
        discipline="structural",
        task_types=("wind_load", "wind_diaphragm", "mwfrs_wind"),
        action_keywords=(
            "wind",
            "diaphragm",
            "velocity pressure",
            "qz",
            "kz",
            "风荷载",
            "屋面隔板",
        ),
        governing_standards=("ASCE 7", "ASCE 7-22", "ASCE 7-16"),
        module_path="ple.engineering.wind_diaphragm",
        entrypoint="calc_qz_kpa",
        secondary_entrypoints=("WindTaskInput", "calc_kz"),
        input_spec="z_m: float, site: SiteSpec, edition: str = '7-16'",
        output_spec="float (velocity pressure qz in kPa)",
        applicability="Structural wind velocity pressure and roof diaphragm load analysis per ASCE 7.",
        status="REGISTERED",
        notes="Full calc_qz_kpa + SiteSpec signature verified on disk; D5 dataclass adapter wired.",
    ),
    SolverSpec(
        solver_id="structural.seismic.t28",
        name="T28 Seismic Load & Response Solver",
        pairing_code="T28",
        discipline="structural",
        task_types=("seismic_load", "seismic_analysis", "earthquake_load"),
        action_keywords=(
            "seismic",
            "earthquake",
            "base shear",
            "response spectrum",
            "抗震",
            "地震荷载",
            "基底剪力",
        ),
        governing_standards=("ASCE 7", "ASCE 7-22", "IBC"),
        module_path="ple.engineering.seismic_t28",
        entrypoint="solve_t28_seismic",
        secondary_entrypoints=(),
        input_spec="data: dict",
        output_spec="dict",
        applicability="Structural seismic load and equivalent lateral force / response analysis.",
        status="REGISTERED",
        notes="Full signature verified on disk.",
    ),    SolverSpec(
        solver_id="structural.roof_deck.t29",
        name="T29 Roof Deck Design & Limit States Optimizer",
        pairing_code="T29",
        discipline="structural",
        task_types=("roof_deck_design", "roof_deck_load", "limit_states_check"),
        action_keywords=(
            "roof deck",
            "zone six",
            "limit state",
            "uplift",
            "屋面板",
            "极限状态",
        ),
        governing_standards=("SDI", "AISI S100", "ASCE 7"),
        module_path="ple.engineering.roof_deck_t29",
        entrypoint="optimize_roof_deck_design",
        secondary_entrypoints=("check_zone_six_limit_states",),
        input_spec="deck_catalog: list[DeckSectionProps], "
        "fastener_catalog_by_gauge: dict[int, list[FastenerCandidate]], "
        "zones: list[RoofZoneInput], diaph_geom: dict[str, float], "
        "basis: Literal['LRFD', 'ASD'] = 'LRFD'",
        output_spec="dict[str, Any]",
        applicability="Structural steel roof deck optimization and zone-six limit state verification.",
        status="REGISTERED",
        notes="Full signature verified on disk; verification fix F-5 completed "
        "the adapters (DeckSectionProps + FastenerCandidate with int gauge keys "
        "+ RoofZoneInput) and live-invoked the real solver.",
    ),
    SolverSpec(
        solver_id="fire_safety.fds_convergence.t22",
        name="T22 FDS Fire Convergence Planner",
        pairing_code="T22",
        discipline="fire_safety",
        task_types=("fds_convergence", "fire_convergence", "fds_simulation_plan"),
        action_keywords=(
            "fds",
            "convergence",
            "fire dynamics",
            "grid sensitivity",
            "消防收敛",
            "网格收敛",
        ),
        governing_standards=("NFPA 92", "SFPE", "NIST FDS"),
        module_path="ple.solvers.fire_convergence_planner",
        entrypoint="run_t22_pipeline_offline",
        secondary_entrypoints=("build_t22_dag", "build_t22_requirement_mapper"),
        input_spec=(
            "instruction_text: str, original_fds_text: str, crash_log_text: str, "
            "patched_fds_text: str, report_markdown: str, t_end_s: float, "
            "total_timeout_sec: float = 21600.0, "
            "rerun_metrics: dict[str, float] | None = None (keyword-only)"
        ),
        output_spec="T22RunArtifact",
        applicability="Fire dynamics simulator (FDS) mesh convergence planning and offline pipeline execution.",
        status="REGISTERED",
        notes=(
            "P3-D3: dict-in entry verified live "
            "(dispatch + invoke with JSON inputs matches direct call); "
            "no input adapter needed."
        ),
    ),
    SolverSpec(
        solver_id="fire_safety.les_mesh.t23",
        name="T23 LES Nested Multi-Mesh Fire Solver",
        pairing_code="T23",
        discipline="fire_safety",
        task_types=("les_mesh", "nested_multimesh", "d_star_resolution"),
        action_keywords=(
            "les",
            "d_star",
            "d*",
            "multimesh",
            "nested mesh",
            "大涡模拟",
            "嵌套网格",
        ),
        governing_standards=("NIST FDS", "SFPE", "NFPA 92"),
        module_path="ple.engineering.les_mesh_solver",
        entrypoint="solve_t23_les_mesh",
        secondary_entrypoints=("calc_d_star", "design_nested_multimesh"),
        input_spec="payload: dict, ram_limit_gb: float = 3.0",
        output_spec="dict",
        applicability="Large-eddy simulation (LES) characteristic fire diameter D* and nested multi-mesh design.",
        status="REGISTERED",
        notes=(
            "P3-D3: dict-in entry verified live "
            "(dispatch + invoke with JSON inputs matches direct call); "
            "no input adapter needed."
        ),
    ),
    SolverSpec(
        solver_id="hvac_economics.lcca.t24",
        name="T24 Condensate Life-Cycle Cost Analysis (LCCA)",
        pairing_code="T24",
        discipline="hvac_economics",
        task_types=("lcca", "lcc", "condensate_lcca", "life_cycle_cost"),
        action_keywords=(
            "lcca",
            "lcc",
            "condensate",
            "thermal utilities",
            "npv",
            "冷凝水",
            "全生命周期成本",
        ),
        governing_standards=("NIST Handbook 135", "ASHRAE"),
        module_path="ple.engineering.t24_condensate_lcca",
        entrypoint="run_lcca_yearly",
        secondary_entrypoints=("calc_thermal_utilities",),
        input_spec="alt: AlternativeConfig, util: UtilityResult, fin: FinancialConfig",
        output_spec="LccaResult",
        applicability="Condensate recovery / thermal utility life-cycle cost analysis.",
        status="REGISTERED",
        notes="Full signature verified on disk; verification fix F-5 completed "
        "the adapters (AlternativeConfig.from_dict + FinancialConfig.from_dict "
        "+ UtilityResult) and live-invoked the real solver.",
    ),
    SolverSpec(
        solver_id="commissioning_hydronics.flushing.t25",
        name="T25 PCW Hydronic Flushing Calculator",
        pairing_code="T25",
        discipline="commissioning_hydronics",
        task_types=("pcw_flushing", "hydronic_flushing", "pipe_flushing"),
        action_keywords=(
            "flushing",
            "pcw",
            "bsria",
            "bg29",
            "min velocity",
            "冲洗",
            "冲洗流速",
        ),
        governing_standards=("BSRIA BG 29", "BSRIA BG 29/2021"),
        module_path="ple.engineering.t25_pcw_flushing_calculator",
        entrypoint="bsria_bg29_min_velocity_m_s",
        secondary_entrypoints=("water_properties",),
        input_spec="nps_in: float",
        output_spec="float (minimum flushing velocity in m/s)",
        applicability="Pre-commission cleaning and flushing minimum velocity per BSRIA BG 29.",
        status="REGISTERED",
        notes=(
            "P3-D3: dict-in entry verified live "
            "(dispatch + invoke with JSON inputs matches direct call); "
            "no input adapter needed."
        ),
    ),
    SolverSpec(
        solver_id="cost_estimation.forensic.t13",
        name="T13 Forensic Cost Estimate Auditor",
        pairing_code="T13",
        discipline="cost_estimation",
        task_types=("cost_estimate", "forensic_estimate", "estimate_audit"),
        action_keywords=(
            "estimate",
            "forensic",
            "cost audit",
            "boq",
            "估算",
            "造价审计",
        ),
        governing_standards=("AACE 18R-97",),
        module_path="ple.engineering.t13_forensic_estimate_auditor",
        entrypoint="build_reconciliation_bridge",
        secondary_entrypoints=("ple.tasks.t13_solver",),
        input_spec=(
            "items: list[LineItemAudit], orig_markups_dollars: dict[str, Decimal], "
            "audited_rates: MarkupRates"
        ),
        output_spec="BridgeResult",
        applicability="Forensic cost estimate audit.",
        status="REGISTERED",
        notes=(
            "P3-D3: adapter builds LineItemAudit/MarkupRates and Decimal values "
            "from JSON strings; live-verified against direct call."
        ),
    ),
    SolverSpec(
        solver_id="commissioning_schedule.witness.t02",
        name="T02 Witness Test Scheduling Solver",
        pairing_code="T02",
        discipline="commissioning_schedule",
        task_types=("witness_schedule", "commissioning_schedule", "ist_schedule"),
        action_keywords=(
            "witness",
            "commissioning schedule",
            "test schedule",
            "见证",
            "见证排期",
        ),
        governing_standards=("ASHRAE Guideline 0", "NFPA 3"),
        module_path="ple.engineering.t02_witness_solver",
        entrypoint="build_witness_package",
        secondary_entrypoints=(),
        input_spec=(
            "inputs: dict, witness_date_iso: str, holidays_iso: list[str], "
            "solar_window: tuple[str, str] = ('10:00', '14:30'), ramp_time_s: int = 120"
        ),
        output_spec="T02WitnessPackage",
        applicability="Commissioning witness test scheduling.",
        status="REGISTERED",
        notes=(
            "P3-D3: entrypoint recorded; adapter coerces JSON solar_window list "
            "to tuple; live-verified against direct call."
        ),
    ),
    SolverSpec(
        solver_id="bim_ifc.datacenter_site.t12",
        name="T12 Data Center Site IFC Solver",
        pairing_code="T12",
        discipline="bim_ifc",
        task_types=("ifc_model", "datacenter_ifc", "bim_ifc_check"),
        action_keywords=(
            "ifc",
            "bim",
            "datacenter site",
            "openbim",
            "模型检查",
        ),
        governing_standards=("ISO 16739", "IFC4"),
        module_path="ple.engineering.t12_datacenter_site_ifc",
        entrypoint="validate_2d_zoning",
        secondary_entrypoints=("solve_grading_and_detention",),
        input_spec="site_cfg: dict",
        output_spec="ZoningAuditResult",
        applicability="Data center site IFC processing.",
        status="REGISTERED",
        notes=(
            "P3-D3: dict-in zoning audit entry recorded and live-verified; "
            "build_ifc_model needs Path/backend and stays unregistered."
        ),
    ),
)

_DEFAULT_REGISTRY: SolverRegistry | None = None


def get_default_registry() -> SolverRegistry:
    """Return the singleton default SolverRegistry populated with PAIRING_TABLE."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = SolverRegistry(PAIRING_TABLE)
    return _DEFAULT_REGISTRY


def list_solvers(
    *,
    discipline: str | None = None,
    include_not_started: bool = False,
) -> list[SolverSpec]:
    """List solvers from the default registry."""
    return get_default_registry().list_solvers(
        discipline=discipline,
        include_not_started=include_not_started,
    )


def dispatch(
    work_item: Mapping[str, Any],
    *,
    task_plan: Any | None = None,
) -> DispatchDecision:
    """Dispatch a work_item against the default SolverRegistry."""
    return get_default_registry().dispatch(work_item, task_plan=task_plan)
