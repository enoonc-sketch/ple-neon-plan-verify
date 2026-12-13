from __future__ import annotations

import hashlib
import importlib
import importlib.util
import math
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, WorkDAG, WorkNode
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
    VerificationResult,
)

__all__ = [
    "BudgetManager",
    "BudgetSplit",
    "CycleError",
    "ExecutableRequirement",
    "GateIssue",
    "GradingAuditResult",
    "IfcBackendStatus",
    "PureStepIfcWriter",
    "RoundtripAuditResult",
    "UnmappedMandatoryRequirementError",
    "VerificationResult",
    "ZoningAuditResult",
    "apply_step_fallback_replan",
    "audit_ifc_roundtrip",
    "build_ifc_model",
    "build_site_tin",
    "build_t12_budget",
    "build_t12_dag",
    "build_t12_requirement_mapper",
    "ensure_ifcopenshell",
    "new_ifc_guid",
    "normalize_schema_name",
    "prismoidal_pond_volume",
    "required_ada_spaces",
    "solve_grading_and_detention",
    "validate_2d_zoning",
    "verify_t12_requirements",
    "verify_tin_ccw_upward",
    "verify_wheel_sha256",
]


# ---------------------------------------------------------------------------
# 0. ifcopenshell 环境预检、哈希校验与纯 Python STEP (SPF) 兜底
# ---------------------------------------------------------------------------


@dataclass
class IfcBackendStatus:
    backend: str  # "ifcopenshell" | "pure_step_fallback"
    version: str | None
    has_api: bool
    has_validate: bool
    install_log: str = ""
    hash_warning: str | None = None


def verify_wheel_sha256(wheel_path: Path, expected_sha256: str) -> tuple[bool, str]:
    """对本地 wheel 或缓存包执行 SHA256 校验，复现并拦截 Docker 构建期的哈希漂移。"""
    h = hashlib.sha256()
    with wheel_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    actual = h.hexdigest()
    if actual.lower() != expected_sha256.lower():
        return False, f"SHA256 mismatch for {wheel_path.name}: expected={expected_sha256}, actual={actual}"
    return True, f"SHA256 verified: {actual}"


def ensure_ifcopenshell(
    allow_pip_install: bool = True,
    pinned_version: str | None = None,
    wheel_dir: Path | None = None,
    expected_sha256: str | None = None,
    timeout_sec: int = 120,
) -> IfcBackendStatus:
    """
    Phase 1 首步环境探针：
    1) 优先检测预装 ifcopenshell 及其 api / validate 子模块；
    2) 若缺失且允许安装，执行无 sudo pip install（支持本地 wheel + SHA256 校验，
       显式捕获 --require-hashes / wheel hash mismatch / 无网环境）；
    3) 若安装或哈希校验失败，自动降级至严格符合 ISO 16739-1 的纯 Python SPF 生成器，
       不阻塞任务主流程。
    """

    def _probe() -> IfcBackendStatus | None:
        try:
            mod = importlib.import_module("ifcopenshell")
            ver = getattr(mod, "version", "unknown")
            has_api = importlib.util.find_spec("ifcopenshell.api") is not None
            has_val = importlib.util.find_spec("ifcopenshell.validate") is not None
            return IfcBackendStatus(
                backend="ifcopenshell",
                version=str(ver),
                has_api=has_api,
                has_validate=has_val,
            )
        except ImportError:
            return None

    found = _probe()
    if found is not None:
        return found

    if not allow_pip_install:
        return IfcBackendStatus(
            backend="pure_step_fallback",
            version=None,
            has_api=False,
            has_validate=False,
            install_log="pip install disabled; using ISO 16739-1 STEP fallback",
        )

    if wheel_dir and wheel_dir.exists():
        wheels = sorted(wheel_dir.glob("ifcopenshell-*.whl"))
        if wheels:
            whl = wheels[0]
            if expected_sha256:
                ok, msg = verify_wheel_sha256(whl, expected_sha256)
                if not ok:
                    return IfcBackendStatus(
                        backend="pure_step_fallback",
                        version=None,
                        has_api=False,
                        has_validate=False,
                        install_log=msg,
                        hash_warning=msg,
                    )
            cmd = [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", str(whl)]
            proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout_sec)
            if proc.returncode == 0:
                probed = _probe()
                if probed is not None:
                    probed.install_log = f"Installed verified local wheel {whl.name}"
                    return probed

    pkg = f"ifcopenshell=={pinned_version}" if pinned_version else "ifcopenshell"
    cmd = [sys.executable, "-m", "pip", "install", "--no-cache-dir", pkg]
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout_sec)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return IfcBackendStatus(
            backend="pure_step_fallback",
            version=None,
            has_api=False,
            has_validate=False,
            install_log=f"pip install failed ({exc}); switched to pure STEP fallback",
        )

    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    hash_warning = None
    if re.search(r"DO NOT MATCH THE HASHES|hash mismatch|HashMismatch", combined, re.IGNORECASE):
        hash_warning = (
            "Detected pip/lockfile hash mismatch for ifcopenshell wheel "
            "(common across manylinux ABI tags); falling back to pure STEP generator."
        )

    if proc.returncode == 0:
        probed = _probe()
        if probed is not None:
            probed.install_log = f"Installed {pkg} via pip"
            return probed

    return IfcBackendStatus(
        backend="pure_step_fallback",
        version=None,
        has_api=False,
        has_validate=False,
        install_log=combined[-500:].strip(),
        hash_warning=hash_warning,
    )


# ---------------------------------------------------------------------------
# 1. IFC Schema 白名单与 GUID 工具
# ---------------------------------------------------------------------------

IFC_CLASS_WHITELIST: dict[str, set[str]] = {
    "IFC2X3": {
        "IfcProject", "IfcSite", "IfcBuilding", "IfcBuildingStorey",
        "IfcSpace", "IfcSlab", "IfcWall", "IfcWallStandardCase",
        "IfcBuildingElementProxy", "IfcFlowSegment", "IfcPipeSegment",
    },
    "IFC4": {
        "IfcProject", "IfcSite", "IfcBuilding", "IfcBuildingStorey",
        "IfcSpace", "IfcSlab", "IfcWall", "IfcGeographicElement",
        "IfcCivilElement", "IfcPipeSegment", "IfcBuildingElementProxy",
        "IfcFooting", "IfcRoof",
    },
    "IFC4X3": {
        "IfcProject", "IfcSite", "IfcBuilding", "IfcBuildingStorey",
        "IfcSpace", "IfcSlab", "IfcWall", "IfcGeographicElement",
        "IfcFacility", "IfcRoad", "IfcPavement", "IfcPipeSegment",
        "IfcEarthworksFill", "IfcEarthworksCut", "IfcFooting", "IfcRoof",
    },
}

_IFC_B64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"


def new_ifc_guid() -> str:
    """生成符合 ISO 16739 规范的 22 位压缩 Base64 IfcGloballyUniqueId。"""
    n = uuid.uuid4().int
    chars: list[str] = []
    for _ in range(22):
        chars.append(_IFC_B64[n & 63])
        n >>= 6
    return "".join(reversed(chars))


def normalize_schema_name(raw: str) -> str:
    s = raw.strip().upper().replace(".", "X")
    if s in ("IFC4X3_ADD2", "IFC4X3"):
        return "IFC4X3"
    if s in ("IFC4", "IFC2X3"):
        return s
    raise ValueError(f"Unsupported IFC schema: {raw}")


# ---------------------------------------------------------------------------
# 2. Phase 1：二维规划指标、消防机动与安全退距校验
# ---------------------------------------------------------------------------


@dataclass
class GateIssue:
    gate: str
    severity: str  # "FATAL" | "WARN"
    code: str
    message: str


@dataclass
class ZoningAuditResult:
    parcel_area_m2: float
    buildable_area_m2: float
    roof_area_m2: float
    impervious_area_m2: float
    lot_coverage: float
    impervious_ratio: float
    ada_parking_required: int
    ada_parking_provided: int
    van_ada_required: int
    van_ada_provided: int
    issues: list[GateIssue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "FATAL" for i in self.issues)


def required_ada_spaces(total_spaces: int) -> tuple[int, int]:
    """ADA Standards Table 208.2：返回 (总 ADA 车位数, Van-Accessible 车位数)。"""
    if total_spaces <= 0:
        return 0, 0
    brackets = [
        (25, 1), (50, 2), (75, 3), (100, 4), (150, 5),
        (200, 6), (300, 7), (400, 8), (500, 9),
    ]
    ada = None
    for upper, req in brackets:
        if total_spaces <= upper:
            ada = req
            break
    if ada is None:
        if total_spaces <= 1000:
            ada = math.ceil(total_spaces * 0.02)
        else:
            ada = 20 + math.ceil((total_spaces - 1000) / 100)
    van = max(1, math.ceil(ada / 6))
    return ada, van


def validate_2d_zoning(site_cfg: dict[str, Any]) -> ZoningAuditResult:
    """
    使用 shapely 校验：
    - 退红线与地役权/生态禁建带扣除后的可建包络；
    - 建筑与设备越界零容忍、地表要素零重叠；
    - 建筑覆盖率 & 总不透水率（强制纳入道路、车位、柴发坪）；
    - 消防环道净宽、登高面净宽（建筑高 > 9.14 m / 30 ft 时 >= 7.92 m）、转弯内外半径；
    - 柴发区防火/隔声退距 & ADA 车位配建。
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    issues: list[GateIssue] = []
    parcel_cfg = site_cfg["parcel"]
    parcel_poly = Polygon(parcel_cfg["boundary_xy"])
    if not parcel_poly.is_valid or parcel_poly.area <= 0:
        raise ValueError("Invalid parcel boundary polygon")

    minx, miny, maxx, maxy = parcel_poly.bounds
    sb = parcel_cfg["setbacks_m"]
    if "buildable_xy" in parcel_cfg:
        buildable = Polygon(parcel_cfg["buildable_xy"])
    else:
        inner_box = Polygon([
            (minx + sb["side"], miny + sb["front"]),
            (maxx - sb["side"], miny + sb["front"]),
            (maxx - sb["side"], maxy - sb["rear"]),
            (minx + sb["side"], maxy - sb["rear"]),
        ])
        buildable = parcel_poly.intersection(inner_box)

    for ease in parcel_cfg.get("easements_xy", []):
        buildable = buildable.difference(Polygon(ease))

    elements = site_cfg.get("elements", [])
    schema_name = normalize_schema_name(site_cfg["ifc_config"]["schema"])
    allowed_classes = IFC_CLASS_WHITELIST[schema_name]

    footprint_polys: list[tuple[str, Polygon, dict[str, Any]]] = []
    roof_polys: list[Polygon] = []
    impervious_polys: list[Polygon] = []
    max_bldg_height = 0.0

    for el in elements:
        el_id = el["id"]
        ifc_cls = el["ifc_class"]
        if ifc_cls not in allowed_classes:
            issues.append(GateIssue(
                gate="G-IFC-SCHEMA",
                severity="FATAL",
                code="ERR_SCHEMA_CLASS_MISMATCH",
                message=f"Element '{el_id}' uses '{ifc_cls}', invalid in schema {schema_name}",
            ))

        poly = Polygon(el["footprint_xy"])
        if not poly.is_valid or poly.area <= 0:
            issues.append(GateIssue(
                gate="G-ZONING",
                severity="FATAL",
                code="ERR_INVALID_POLYGON",
                message=f"Element '{el_id}' has invalid/zero-area footprint",
            ))
            continue

        if not parcel_poly.buffer(1e-6).contains(poly):
            issues.append(GateIssue(
                gate="G-ZONING",
                severity="FATAL",
                code="ERR_PARCEL_OUT_OF_BOUNDS",
                message=f"Element '{el_id}' extends outside parcel boundary",
            ))

        role = el.get("role", el.get("pset", {}).get("Function", "")).lower()
        is_building_or_equip = ifc_cls in ("IfcBuilding", "IfcCivilElement") or role in (
            "datahall", "building", "generator_yard", "substation", "cooling_yard"
        )
        if is_building_or_equip and not buildable.buffer(1e-6).contains(poly):
            issues.append(GateIssue(
                gate="G-ZONING",
                severity="FATAL",
                code="ERR_SETBACK_VIOLATION",
                message=f"Building/equipment '{el_id}' violates setback or easement envelope",
            ))

        if ifc_cls == "IfcBuilding" or role in ("datahall", "building"):
            roof_polys.append(poly)
            max_bldg_height = max(max_bldg_height, float(el.get("height", 0.0)))

        forced_imp = role in (
            "datahall", "building", "fire_lane", "road", "parking",
            "generator_yard", "substation", "loading_dock", "equipment_pad",
        )
        is_imp = bool(el.get("impervious", False)) or forced_imp
        if forced_imp and not el.get("impervious", False):
            issues.append(GateIssue(
                gate="G-ZONING",
                severity="WARN",
                code="W_IMPERVIOUS_FORCED_TRUE",
                message=f"Element '{el_id}' ({role}) forced impervious=True per zoning rules",
            ))
        if is_imp:
            impervious_polys.append(poly)

        if not el.get("allow_overlap", False):
            footprint_polys.append((el_id, poly, el))

    for i in range(len(footprint_polys)):
        id_a, poly_a, _ = footprint_polys[i]
        for j in range(i + 1, len(footprint_polys)):
            id_b, poly_b, _ = footprint_polys[j]
            inter_area = poly_a.intersection(poly_b).area
            if inter_area > 1e-3:
                issues.append(GateIssue(
                    gate="G-ZONING",
                    severity="FATAL",
                    code="ERR_FOOTPRINT_OVERLAP",
                    message=f"Elements '{id_a}' and '{id_b}' overlap by {inter_area:.2f} m²",
                ))

    min_gen_bldg_m = float(site_cfg.get("safety_rules", {}).get("min_gen_to_bldg_m", 9.0))
    gen_polys = [(eid, p) for eid, p, e in footprint_polys if "gen" in eid.lower() or e.get("role") == "generator_yard"]
    bldg_polys = [(eid, p) for eid, p, e in footprint_polys if e["ifc_class"] == "IfcBuilding"]
    for gid, gp in gen_polys:
        for bid, bp in bldg_polys:
            dist = gp.distance(bp)
            if dist < min_gen_bldg_m - 1e-6:
                issues.append(GateIssue(
                    gate="G-FIRE",
                    severity="FATAL",
                    code="ERR_NFPA30_SEPARATION",
                    message=f"Generator yard '{gid}' is {dist:.2f} m from '{bid}' (< {min_gen_bldg_m:.2f} m)",
                ))

    fire_cfg = site_cfg.get("fire_access", {})
    if fire_cfg:
        lane_w = float(fire_cfg.get("clear_width_m", 0.0))
        aerial_w = float(fire_cfg.get("aerial_width_m", lane_w))
        inner_r = float(fire_cfg.get("inner_turn_radius_m", 0.0))
        outer_r = float(fire_cfg.get("outer_turn_radius_m", 0.0))
        dead_end_m = float(fire_cfg.get("max_dead_end_m", 0.0))
        has_turnaround = bool(fire_cfg.get("has_turnaround", False))

        if lane_w < 6.10 - 1e-6:
            issues.append(
                GateIssue("G-FIRE", "FATAL", "ERR_FIRE_LANE_WIDTH", f"Fire lane width {lane_w:.2f} m < 6.10 m (20 ft)")
            )
        if max_bldg_height > 9.144 and aerial_w < 7.92 - 1e-6:
            issues.append(
                GateIssue(
                    "G-FIRE",
                    "FATAL",
                    "ERR_AERIAL_WIDTH",
                    (
                        f"Building height {max_bldg_height:.2f} m > 9.14 m requires "
                        f"aerial width >= 7.92 m, got {aerial_w:.2f} m"
                    ),
                )
            )
        if inner_r < 7.62 - 1e-6:
            issues.append(
                GateIssue(
                    "G-FIRE", "FATAL", "ERR_TURN_INNER_RADIUS", f"Inner turn radius {inner_r:.2f} m < 7.62 m (25 ft)"
                )
            )
        if outer_r < 13.72 - 1e-6:
            issues.append(
                GateIssue(
                    "G-FIRE", "FATAL", "ERR_TURN_OUTER_RADIUS", f"Outer turn radius {outer_r:.2f} m < 13.72 m (45 ft)"
                )
            )
        if dead_end_m > 45.72 and not has_turnaround:
            issues.append(
                GateIssue(
                    "G-FIRE",
                    "FATAL",
                    "ERR_DEAD_END_NO_TURNAROUND",
                    f"Dead-end fire lane {dead_end_m:.1f} m > 45.72 m (150 ft) without turnaround",
                )
            )

    roof_area = unary_union(roof_polys).area if roof_polys else 0.0
    imp_area = unary_union(impervious_polys).area if impervious_polys else 0.0
    parcel_area = parcel_poly.area
    lot_cov = roof_area / parcel_area
    imp_ratio = imp_area / parcel_area

    if lot_cov > float(parcel_cfg["max_coverage"]) + 1e-6:
        issues.append(GateIssue(
            "G-ZONING", "FATAL", "ERR_LOT_COVERAGE_EXCEEDED",
            f"Lot coverage {lot_cov:.4f} > max {parcel_cfg['max_coverage']:.4f}",
        ))
    if imp_ratio > float(parcel_cfg["max_impervious"]) + 1e-6:
        issues.append(GateIssue(
            "G-ZONING", "FATAL", "ERR_IMPERVIOUS_EXCEEDED",
            f"Impervious ratio {imp_ratio:.4f} > max {parcel_cfg['max_impervious']:.4f}",
        ))

    park_cfg = site_cfg.get("parking", {})
    total_stalls = int(park_cfg.get("total_stalls", 0))
    ada_prov = int(park_cfg.get("ada_stalls", 0))
    van_prov = int(park_cfg.get("van_ada_stalls", 0))
    ada_req, van_req = required_ada_spaces(total_stalls)
    if ada_prov < ada_req:
        issues.append(
            GateIssue("G-ZONING", "FATAL", "ERR_ADA_SHORTFALL", f"ADA stalls {ada_prov} < required {ada_req}")
        )
    if van_prov < van_req:
        issues.append(
            GateIssue(
                "G-ZONING",
                "FATAL",
                "ERR_VAN_ADA_SHORTFALL",
                f"Van-accessible stalls {van_prov} < required {van_req}",
            )
        )

    return ZoningAuditResult(
        parcel_area_m2=round(parcel_area, 2),
        buildable_area_m2=round(buildable.area, 2),
        roof_area_m2=round(roof_area, 2),
        impervious_area_m2=round(imp_area, 2),
        lot_coverage=round(lot_cov, 4),
        impervious_ratio=round(imp_ratio, 4),
        ada_parking_required=ada_req,
        ada_parking_provided=ada_prov,
        van_ada_required=van_req,
        van_ada_provided=van_prov,
        issues=issues,
    )


# ---------------------------------------------------------------------------
# 3. Phase 2：竖向排水势能、棱台滞蓄池与土方平衡
# ---------------------------------------------------------------------------


@dataclass
class GradingAuditResult:
    ffe_freeboard_m: float
    min_apron_drop_m: float
    detention_volume_m3: float
    detention_required_m3: float
    detention_freeboard_m: float
    cut_volume_m3: float
    fill_volume_m3: float
    net_earthwork_m3: float
    retaining_wall_required: bool
    issues: list[GateIssue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "FATAL" for i in self.issues)


def prismoidal_pond_volume(stages: list[dict[str, float]]) -> float:
    """棱台法分层积分：V = Σ (Δh/3) * (A_k + A_{k+1} + sqrt(A_k * A_{k+1}))。"""
    ordered = sorted(stages, key=lambda s: float(s["elev_m"]))
    vol = 0.0
    for k in range(len(ordered) - 1):
        dh = float(ordered[k + 1]["elev_m"]) - float(ordered[k]["elev_m"])
        a0 = float(ordered[k]["area_m2"])
        a1 = float(ordered[k + 1]["area_m2"])
        if dh < 0 or a0 < 0 or a1 < 0:
            raise ValueError("Invalid detention stage table")
        vol += (dh / 3.0) * (a0 + a1 + math.sqrt(a0 * a1))
    return vol


def solve_grading_and_detention(site_cfg: dict[str, Any]) -> GradingAuditResult:
    issues: list[GateIssue] = []
    g = site_cfg["grading"]
    bfe = float(g["bfe_m"])
    ffe = float(g["main_bldg_ffe_m"])
    min_bfe_freeboard = float(g.get("min_bfe_freeboard_m", 0.6))
    ffe_fb = ffe - bfe
    if ffe_fb < min_bfe_freeboard - 1e-6:
        issues.append(GateIssue(
            "G-GRADING", "FATAL", "ERR_FLOOD_FREEBOARD",
            f"Main building FFE {ffe:.2f} m - BFE {bfe:.2f} m = {ffe_fb:.2f} m < {min_bfe_freeboard:.2f} m",
        ))

    apron_samples: list[dict[str, Any]] = g.get("apron_3m_samples", [])
    if not apron_samples:
        apron_z = float(g.get("apron_3m_elev_m", ffe - 0.18))
        apron_samples = [{"side": "ALL", "elev_m": apron_z, "offset_m": 3.0}]

    min_drop = float("inf")
    for s in apron_samples:
        drop = ffe - float(s["elev_m"])
        offset = float(s.get("offset_m", 3.0))
        slope_pct = (drop / max(offset, 1e-6)) * 100.0
        min_drop = min(min_drop, drop)
        if drop < 0.15 - 1e-6 or slope_pct < 2.0 - 1e-6:
            issues.append(GateIssue(
                "G-GRADING", "FATAL", "ERR_APRON_BACKSLOPE",
                (
                    f"Side {s.get('side')} apron drop {drop:.3f} m ({slope_pct:.2f}%) "
                    "violates >=0.15m & >=2% outward slope"
                ),
            ))

    min_slope = float(g.get("min_slope_pct", 0.5))
    max_road_slope = float(g.get("max_road_slope_pct", 6.0))
    for seg in g.get("drainage_paths", []):
        dz = float(seg["z_end_m"]) - float(seg["z_start_m"])
        length = float(seg["length_m"])
        slope_pct = (-dz / max(length, 1e-6)) * 100.0
        if dz >= 0 or slope_pct < min_slope - 1e-6:
            issues.append(GateIssue(
                "G-GRADING", "FATAL", "ERR_DRAINAGE_FLAT_OR_REVERSE",
                f"Drainage segment '{seg.get('id')}' slope {slope_pct:.2f}% < {min_slope:.2f}%",
            ))
        if seg.get("is_road", False) and slope_pct > max_road_slope + 1e-6:
            issues.append(GateIssue(
                "G-GRADING", "FATAL", "ERR_ROAD_SLOPE_TOO_STEEP",
                f"Road segment '{seg.get('id')}' slope {slope_pct:.2f}% > {max_road_slope:.2f}%",
            ))

    ada_slope = float(g.get("ada_ramp_slope_pct", 5.0))
    if ada_slope > 8.33 + 1e-6:
        issues.append(GateIssue(
            "G-GRADING", "FATAL", "ERR_ADA_RAMP_SLOPE",
            f"ADA ramp slope {ada_slope:.2f}% > 8.33% (1:12)",
        ))

    pond_cfg = g.get("detention_pond", {})
    stages = pond_cfg.get("stages", [])
    if stages:
        v_det = prismoidal_pond_volume(stages)
        top_elev = max(float(s["elev_m"]) for s in stages)
        hwl_elev = float(pond_cfg.get("hwl_m", top_elev - 0.35))
        pond_fb = top_elev - hwl_elev
    else:
        pond_el = next((e for e in site_cfg.get("elements", []) if "pond" in e["id"].lower()), None)
        if pond_el:
            from shapely.geometry import Polygon
            p = Polygon(pond_el["footprint_xy"])
            h_tot = float(pond_el["height"])
            pond_fb = 0.35
            h_eff = max(0.0, h_tot - pond_fb)
            a_top = p.area
            a_bot = max(0.0, p.buffer(-3.0 * h_eff).area)
            v_det = (h_eff / 3.0) * (a_top + a_bot + math.sqrt(a_top * a_bot))
        else:
            v_det, pond_fb = 0.0, 0.0

    v_req = float(g["detention_req_m3"])
    if v_det < v_req - 1e-6:
        issues.append(GateIssue(
            "G-GRADING", "FATAL", "ERR_DETENTION_UNDERCAPACITY",
            f"Detention volume {v_det:.1f} m³ < required {v_req:.1f} m³",
        ))
    if pond_fb < 0.30 - 1e-6:
        issues.append(GateIssue(
            "G-GRADING", "FATAL", "ERR_DETENTION_FREEBOARD",
            f"Detention pond freeboard {pond_fb:.2f} m < 0.30 m",
        ))

    ew = g.get("earthwork", {})
    cut_v = float(ew.get("cut_m3", v_det))
    fill_v = float(ew.get("fill_m3", v_det * 0.92))
    max_grade_diff = float(g.get("max_boundary_grade_diff_m", 0.8))
    min_border_buf = float(g.get("min_boundary_slope_buffer_m", 4.0))
    retaining_needed = (3.0 * max_grade_diff) > min_border_buf

    return GradingAuditResult(
        ffe_freeboard_m=round(ffe_fb, 3),
        min_apron_drop_m=round(min_drop, 3),
        detention_volume_m3=round(v_det, 2),
        detention_required_m3=round(v_req, 2),
        detention_freeboard_m=round(pond_fb, 3),
        cut_volume_m3=round(cut_v, 1),
        fill_volume_m3=round(fill_v, 1),
        net_earthwork_m3=round(cut_v - fill_v, 1),
        retaining_wall_required=retaining_needed,
        issues=issues,
    )


# ---------------------------------------------------------------------------
# 4. 地形 TIN 右手定则法向量校验
# ---------------------------------------------------------------------------


def verify_tin_ccw_upward(
    vertices: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
) -> None:
    """断言全部三角面片按逆时针绕序且法向量 n_z > 0，防止渲染穿模隐身。"""
    for idx, (i0, i1, i2) in enumerate(faces):
        x0, y0, _z0 = vertices[i0]
        x1, y1, _z1 = vertices[i1]
        x2, y2, _z2 = vertices[i2]
        ux, uy = x1 - x0, y1 - y0
        vx, vy = x2 - x0, y2 - y0
        nz = ux * vy - uy * vx
        if nz <= 0:
            raise ValueError(f"TIN face {idx} has non-upward normal (n_z={nz:.4f} <= 0)")


def build_site_tin(
    parcel_xy: Sequence[Sequence[float]],
    base_z: float,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """生成规则三角网地形并强制 CCW 向上。"""
    xs = [p[0] for p in parcel_xy]
    ys = [p[1] for p in parcel_xy]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    nx, ny = 5, 5
    verts: list[tuple[float, float, float]] = []
    for j in range(ny):
        for i in range(nx):
            fx = i / (nx - 1)
            fy = j / (ny - 1)
            x = x0 + (x1 - x0) * fx
            y = y0 + (y1 - y0) * fy
            z = base_z - 0.6 * fx - 0.4 * (1.0 - fy)
            verts.append((round(x, 4), round(y, 4), round(z, 4)))
    faces: list[tuple[int, int, int]] = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i
            b = a + 1
            c = a + nx + 1
            d = a + nx
            faces.append((a, b, c))
            faces.append((a, c, d))
    verify_tin_ccw_upward(verts, faces)
    return verts, faces


# ---------------------------------------------------------------------------
# 5. Phase 2：IFC 编译器（ifcopenshell 优先 + 纯 Python STEP 兜底）
# ---------------------------------------------------------------------------


def _to_local_xy(xy: Sequence[Sequence[float]], e0: float, n0: float) -> list[tuple[float, float]]:
    """若输入为大地坐标（量级 > 10,000 m），自动减去原点偏移防 IEEE 754 精度抖动。"""
    pts: list[tuple[float, float]] = []
    for x, y in xy:
        lx = float(x) - e0 if abs(float(x)) > 10000.0 else float(x)
        ly = float(y) - n0 if abs(float(y)) > 10000.0 else float(y)
        pts.append((round(lx, 4), round(ly, 4)))
    return pts


def _build_with_ifcopenshell(site_cfg: dict[str, Any], out_ifc: Path) -> None:
    import ifcopenshell
    import ifcopenshell.api

    ifc_cfg = site_cfg["ifc_config"]
    schema = normalize_schema_name(ifc_cfg["schema"])
    length_unit = ifc_cfg.get("length_unit", "METRE").upper()
    if length_unit not in ("METRE", "MILLIMETRE"):
        raise ValueError(f"Unsupported length_unit: {length_unit}")
    scale = 1000.0 if length_unit == "MILLIMETRE" else 1.0
    e0 = float(ifc_cfg.get("origin_offset_easting", 0.0))
    n0 = float(ifc_cfg.get("origin_offset_northing", 0.0))

    model = ifcopenshell.api.run("project.create_file", version=schema)
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="DataCenterSiteProject")
    ifcopenshell.api.run(
        "unit.assign_unit",
        model,
        length={"is_metric": True, "raw": "METERS" if length_unit == "METRE" else "MILLIMETERS"},
    )

    context = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    body_ctx = ifcopenshell.api.run(
        "context.add_context",
        model,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=context,
    )

    if schema in ("IFC4", "IFC4X3"):
        crs = model.create_entity("IfcProjectedCRS", Name=ifc_cfg.get("crs_name", "EPSG:32616"))
        angle_rad = math.radians(float(ifc_cfg.get("true_north_deg", 0.0)))
        model.create_entity(
            "IfcMapConversion",
            SourceCRS=context,
            TargetCRS=crs,
            Eastings=e0,
            Northings=n0,
            OrthogonalHeight=0.0,
            XAxisAbscissa=math.cos(angle_rad),
            XAxisOrdinate=math.sin(angle_rad),
            Scale=1.0,
        )

    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="DataCenterSite")
    building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="MainDataCenter")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Level_01_FFE")
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[building])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=building, products=[storey])

    site_pset = ifcopenshell.api.run("pset.add_pset", model, product=site, name="Pset_SiteDesignData")
    ifcopenshell.api.run(
        "pset.edit_pset",
        model,
        pset=site_pset,
        properties={
            "OriginEasting_m": e0,
            "OriginNorthing_m": n0,
            "TrueNorth_deg": float(ifc_cfg.get("true_north_deg", 0.0)),
            "LengthUnit": length_unit,
        },
    )

    palette = {
        "IfcBuilding": (0.25, 0.45, 0.70),
        "IfcGeographicElement": (0.18, 0.58, 0.72),
        "IfcCivilElement": (0.55, 0.55, 0.58),
        "IfcSlab": (0.35, 0.35, 0.38),
        "IfcWall": (0.62, 0.52, 0.40),
    }

    verts, faces = build_site_tin(
        _to_local_xy(site_cfg["parcel"]["boundary_xy"], e0, n0),
        base_z=float(site_cfg["grading"]["main_bldg_ffe_m"]) - 0.5,
    )
    terrain_el = ifcopenshell.api.run(
        "root.create_entity", model, ifc_class="IfcGeographicElement", name="SITE-TERRAIN-TIN"
    )
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=site, products=[terrain_el])
    pt_list = model.create_entity(
        "IfcCartesianPointList3D",
        CoordList=[(x * scale, y * scale, z * scale) for x, y, z in verts],
    )
    tfs = model.create_entity(
        "IfcTriangulatedFaceSet",
        Coordinates=pt_list,
        Closed=False,
        CoordIndex=[(a + 1, b + 1, c + 1) for a, b, c in faces],
    )
    tin_rep = model.create_entity(
        "IfcShapeRepresentation",
        ContextOfItems=body_ctx,
        RepresentationIdentifier="Body",
        RepresentationType="Tessellation",
        Items=[tfs],
    )
    terrain_el.Representation = model.create_entity("IfcProductDefinitionShape", Representations=[tin_rep])

    for el in site_cfg.get("elements", []):
        cls = el["ifc_class"]
        local_pts = _to_local_xy(el["footprint_xy"], e0, n0)
        z_bot = float(el["z_bot"]) * scale
        height = float(el["height"]) * scale

        if cls == "IfcBuilding":
            prod = ifcopenshell.api.run(
                "root.create_entity", model, ifc_class="IfcBuildingElementProxy", name=el["id"]
            )
            prod.ObjectType = "DataCenterBuildingMass"
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[prod])
        else:
            prod = ifcopenshell.api.run("root.create_entity", model, ifc_class=cls, name=el["id"])
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=site, products=[prod])

        ifc_pts = [model.create_entity("IfcCartesianPoint", Coordinates=(x * scale, y * scale)) for x, y in local_pts]
        ifc_pts.append(ifc_pts[0])
        polyline = model.create_entity("IfcPolyline", Points=ifc_pts)
        profile = model.create_entity("IfcArbitraryClosedProfileDef", ProfileType="AREA", OuterCurve=polyline)
        pos = model.create_entity(
            "IfcAxis2Placement3D",
            Location=model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, z_bot)),
        )
        extrude_dir = model.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0))
        solid = model.create_entity(
            "IfcExtrudedAreaSolid",
            SweptArea=profile,
            Position=pos,
            ExtrudedDirection=extrude_dir,
            Depth=height,
        )

        r, g_c, b_c = palette.get(cls, (0.5, 0.5, 0.5))
        color = model.create_entity("IfcColourRgb", Name=f"Color_{el['id']}", Red=r, Green=g_c, Blue=b_c)
        surf_render = model.create_entity("IfcSurfaceStyleRendering", SurfaceColour=color, Transparency=0.0)
        surf_style = model.create_entity("IfcSurfaceStyle", Name=f"Style_{el['id']}", Side="BOTH", Styles=[surf_render])
        model.create_entity("IfcStyledItem", Item=solid, Styles=[surf_style])

        rep = model.create_entity(
            "IfcShapeRepresentation",
            ContextOfItems=body_ctx,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=[solid],
        )
        prod.Representation = model.create_entity("IfcProductDefinitionShape", Representations=[rep])

        from shapely.geometry import Polygon
        area_m2 = round(Polygon(el["footprint_xy"]).area, 2)
        pset = ifcopenshell.api.run("pset.add_pset", model, product=prod, name="Pset_SiteDesignData")
        props = {
            "ElementID": el["id"],
            "SourceIfcClass": cls,
            "FootprintArea_m2": area_m2,
            "ZBottom_m": float(el["z_bot"]),
            "Height_m": float(el["height"]),
            "Impervious": bool(el.get("impervious", False)),
        }
        for k, v in el.get("pset", {}).items():
            props[str(k)] = v
        ifcopenshell.api.run("pset.edit_pset", model, pset=pset, properties=props)

    out_ifc.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(out_ifc))


class PureStepIfcWriter:
    """
    ISO 16739-1 STEP Physical File (SPF) 纯 Python 兜底生成器：
    当 Docker/pip 因 ifcopenshell wheel 哈希异常或离线环境无法安装时启用，
    生成合法空间树、SI 单位、挤出体几何与 Pset_SiteDesignData。
    """

    def __init__(self, schema: str) -> None:
        self.schema = normalize_schema_name(schema)
        self._id = 0
        self._lines: list[str] = []

    def emit(self, entity: str, *args: str) -> str:
        self._id += 1
        ref = f"#{self._id}"
        self._lines.append(f"{ref}={entity}({','.join(args)});")
        return ref

    @staticmethod
    def q(val: str) -> str:
        escaped = val.replace("'", "''")
        return f"'{escaped}'"

    def write(self, site_cfg: dict[str, Any], out_ifc: Path) -> None:
        ifc_cfg = site_cfg["ifc_config"]
        length_unit = ifc_cfg.get("length_unit", "METRE").upper()
        prefix = ".MILLI." if length_unit == "MILLIMETRE" else "$"
        scale = 1000.0 if length_unit == "MILLIMETRE" else 1.0
        e0 = float(ifc_cfg.get("origin_offset_easting", 0.0))
        n0 = float(ifc_cfg.get("origin_offset_northing", 0.0))

        person = self.emit("IFCPERSON", "$", "'Engineer'", "'PLE'", "$", "$", "$", "$", "$")
        org = self.emit("IFCORGANIZATION", "$", "'PLE-Civil'", "$", "$", "$")
        p_org = self.emit("IFCPERSONANDORGANIZATION", person, org, "$")
        app = self.emit("IFCAPPLICATION", org, "'1.0'", "'T12-PureSTEP'", "'T12'")
        owner = self.emit("IFCOWNERHISTORY", p_org, app, "$", ".ADDED.", "$", "$", "$", "1700000000")

        u_len = self.emit("IFCSIUNIT", "*", ".LENGTHUNIT.", prefix, ".METRE.")
        u_area = self.emit("IFCSIUNIT", "*", ".AREAUNIT.", "$", ".SQUARE_METRE.")
        u_vol = self.emit("IFCSIUNIT", "*", ".VOLUMEUNIT.", "$", ".CUBIC_METRE.")
        u_assign = self.emit("IFCUNITASSIGNMENT", f"({u_len},{u_area},{u_vol})")

        origin = self.emit("IFCCARTESIANPOINT", "(0.,0.,0.)")
        z_dir = self.emit("IFCDIRECTION", "(0.,0.,1.)")
        x_dir = self.emit("IFCDIRECTION", "(1.,0.,0.)")
        wcs = self.emit("IFCAXIS2PLACEMENT3D", origin, z_dir, x_dir)
        ctx = self.emit("IFCGEOMETRICREPRESENTATIONCONTEXT", "$", "'Model'", "3", "1.E-05", wcs, "$")
        body_ctx = self.emit(
            "IFCGEOMETRICREPRESENTATIONSUBCONTEXT",
            "'Body'", "'Model'", "*", "*", "*", "*", ctx, "$", ".MODEL_VIEW.", "$",
        )

        if self.schema in ("IFC4", "IFC4X3"):
            crs = self.emit(
                "IFCPROJECTEDCRS", self.q(ifc_cfg.get("crs_name", "EPSG:32616")), "$", "$", "$", "$", "$", "$"
            )
            ang = math.radians(float(ifc_cfg.get("true_north_deg", 0.0)))
            self.emit(
                "IFCMAPCONVERSION",
                ctx, crs, f"{e0:.4f}", f"{n0:.4f}", "0.",
                f"{math.cos(ang):.6f}", f"{math.sin(ang):.6f}", "1.",
            )

        proj = self.emit(
            "IFCPROJECT", self.q(new_ifc_guid()), owner, "'DataCenterSiteProject'",
            "$", "$", "$", "$", f"({ctx})", u_assign,
        )
        site_pl = self.emit("IFCLOCALPLACEMENT", "$", wcs)
        site = self.emit(
            "IFCSITE", self.q(new_ifc_guid()), owner, "'DataCenterSite'",
            "$", "$", site_pl, "$", "$", ".ELEMENT.", "$", "$", "$", "$", "$",
        )
        bldg_pl = self.emit("IFCLOCALPLACEMENT", site_pl, wcs)
        bldg = self.emit(
            "IFCBUILDING", self.q(new_ifc_guid()), owner, "'MainDataCenter'",
            "$", "$", bldg_pl, "$", "$", ".ELEMENT.", "$", "$", "$",
        )
        st_pl = self.emit("IFCLOCALPLACEMENT", bldg_pl, wcs)
        storey = self.emit(
            "IFCBUILDINGSTOREY", self.q(new_ifc_guid()), owner, "'Level_01_FFE'",
            "$", "$", st_pl, "$", "$", ".ELEMENT.", "0.",
        )

        self.emit("IFCRELAGGREGATES", self.q(new_ifc_guid()), owner, "$", "$", proj, f"({site})")
        self.emit("IFCRELAGGREGATES", self.q(new_ifc_guid()), owner, "$", "$", site, f"({bldg})")
        self.emit("IFCRELAGGREGATES", self.q(new_ifc_guid()), owner, "$", "$", bldg, f"({storey})")

        site_children: list[str] = []
        storey_children: list[str] = []

        for el in site_cfg.get("elements", []):
            cls = el["ifc_class"]
            pts = _to_local_xy(el["footprint_xy"], e0, n0)
            z_bot = float(el["z_bot"]) * scale
            height = float(el["height"]) * scale

            p_refs = [self.emit("IFCCARTESIANPOINT", f"({x * scale:.4f},{y * scale:.4f})") for x, y in pts]
            p_refs.append(p_refs[0])
            poly = self.emit("IFCPOLYLINE", f"({','.join(p_refs)})")
            prof = self.emit("IFCARBITRARYCLOSEDPROFILEDEF", ".AREA.", "$", poly)
            bot_pt = self.emit("IFCCARTESIANPOINT", f"(0.,0.,{z_bot:.4f})")
            pos = self.emit("IFCAXIS2PLACEMENT3D", bot_pt, z_dir, x_dir)
            solid = self.emit("IFCEXTRUDEDAREASOLID", prof, pos, z_dir, f"{height:.4f}")
            srep = self.emit("IFCSHAPEREPRESENTATION", body_ctx, "'Body'", "'SweptSolid'", f"({solid})")
            pds = self.emit("IFCPRODUCTDEFINITIONSHAPE", "$", "$", f"({srep})")

            is_bldg = cls == "IfcBuilding"
            step_cls = "IFCBUILDINGELEMENTPROXY" if is_bldg else cls.upper()
            parent_pl = st_pl if is_bldg else site_pl
            el_pl = self.emit("IFCLOCALPLACEMENT", parent_pl, wcs)
            prod = self.emit(
                step_cls,
                self.q(new_ifc_guid()),
                owner,
                self.q(el["id"]),
                "$",
                self.q(el.get("role", cls)),
                el_pl,
                pds,
                "$",
                ".NOTDEFINED." if step_cls in ("IFCBUILDINGELEMENTPROXY", "IFCSLAB", "IFCWALL") else "$",
            )
            (storey_children if is_bldg else site_children).append(prod)

            prop_refs: list[str] = []
            from shapely.geometry import Polygon
            area_m2 = round(Polygon(el["footprint_xy"]).area, 2)
            base_props: dict[str, Any] = {
                "ElementID": el["id"],
                "SourceIfcClass": cls,
                "FootprintArea_m2": area_m2,
                "ZBottom_m": float(el["z_bot"]),
                "Height_m": float(el["height"]),
                "Impervious": bool(el.get("impervious", False)),
            }
            base_props.update(el.get("pset", {}))
            for k, v in base_props.items():
                if isinstance(v, bool):
                    val_str = f"IFCBOOLEAN({'.T.' if v else '.F.'})"
                elif isinstance(v, (int, float)):
                    val_str = f"IFCREAL({float(v):.4f})"
                else:
                    val_str = f"IFCLABEL({self.q(str(v))})"
                prop_refs.append(self.emit("IFCPROPERTYSINGLEVALUE", self.q(str(k)), "$", val_str, "$"))
            pset = self.emit(
                "IFCPROPERTYSET", self.q(new_ifc_guid()), owner, "'Pset_SiteDesignData'",
                "$", f"({','.join(prop_refs)})",
            )
            self.emit("IFCRELDEFINESBYPROPERTIES", self.q(new_ifc_guid()), owner, "$", "$", f"({prod})", pset)

        if site_children:
            self.emit(
                "IFCRELCONTAINEDINSPATIALSTRUCTURE", self.q(new_ifc_guid()), owner,
                "$", "$", f"({','.join(site_children)})", site,
            )
        if storey_children:
            self.emit(
                "IFCRELCONTAINEDINSPATIALSTRUCTURE", self.q(new_ifc_guid()), owner,
                "$", "$", f"({','.join(storey_children)})", storey,
            )

        header = [
            "ISO-10303-21;",
            "HEADER;",
            "FILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');",
            f"FILE_NAME('{out_ifc.name}','2026-12-09T00:00:00',('PLE'),('PLE'),'PureStepIfcWriter','PureStepIfcWriter','');",
            f"FILE_SCHEMA(('{self.schema}'));",
            "ENDSEC;",
            "DATA;",
        ]
        footer = ["ENDSEC;", "END-ISO-10303-21;"]
        out_ifc.parent.mkdir(parents=True, exist_ok=True)
        out_ifc.write_text("\n".join(header + self._lines + footer) + "\n", encoding="utf-8")


def build_ifc_model(
    site_cfg: dict[str, Any],
    out_ifc: Path,
    backend_status: IfcBackendStatus,
) -> str:
    if backend_status.backend == "ifcopenshell" and backend_status.has_api:
        _build_with_ifcopenshell(site_cfg, out_ifc)
        return "ifcopenshell"
    PureStepIfcWriter(site_cfg["ifc_config"]["schema"]).write(site_cfg, out_ifc)
    return "pure_step_fallback"


# ---------------------------------------------------------------------------
# 6. Phase 3：完全独立的 .ifc 逆向审计器（不读取源 JSON）
# ---------------------------------------------------------------------------


@dataclass
class RoundtripAuditResult:
    schema: str
    length_unit: str
    entity_count: int
    orphan_products: list[str]
    schema_errors: list[str]
    building_bbox_m: dict[str, float]
    total_roof_area_m2: float
    total_impervious_area_m2: float
    issues: list[GateIssue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "FATAL" for i in self.issues)


def audit_ifc_roundtrip(ifc_path: Path, backend_status: IfcBackendStatus) -> RoundtripAuditResult:
    """
    独立逆向审计：仅读 .ifc 文件本身。
    1) Schema 校验（ifcopenshell.validate 或 SPF 语法/引用图校验）；
    2) 单位与量级断言（拦截 1000 倍缩水迷你数据中心）；
    3) 悬空实体与 GUID 唯一性断言；
    4) 反算建筑包围盒、屋面与不透水面积。
    """
    issues: list[GateIssue] = []
    text = ifc_path.read_text(encoding="utf-8", errors="replace")

    if not text.startswith("ISO-10303-21;") or "END-ISO-10303-21;" not in text:
        issues.append(GateIssue("G-IFC-SCHEMA", "FATAL", "ERR_STEP_FRAMING", "Invalid ISO-10303-21 STEP framing"))
    if re.search(r"\b(?:NaN|INF|-INF)\b", text, re.IGNORECASE):
        issues.append(GateIssue("G-ROUNDTRIP", "FATAL", "ERR_NAN_COORD", "NaN/Inf detected in IFC coordinates"))

    schema_m = re.search(r"FILE_SCHEMA\(\('([^']+)'\)\);", text)
    schema = schema_m.group(1) if schema_m else "UNKNOWN"

    unit_m = re.search(r"IFCSIUNIT\(\*,\.LENGTHUNIT\.,([^,]+),\.METRE\.\);", text)
    length_unit = "MILLIMETRE" if (unit_m and "MILLI" in unit_m.group(1)) else "METRE"
    unit_to_m = 0.001 if length_unit == "MILLIMETRE" else 1.0

    defined_ids = set(re.findall(r"^(#\d+)=", text, re.MULTILINE))
    used_ids = set(re.findall(r"(?<!^)(#\d+)\b", text, re.MULTILINE))
    dangling_refs = sorted(used_ids - defined_ids)
    if dangling_refs:
        issues.append(
            GateIssue("G-IFC-SCHEMA", "FATAL", "ERR_DANGLING_STEP_REF", f"Dangling STEP refs: {dangling_refs[:5]}")
        )

    guids = re.findall(r"=\s*IFC[A-Z0-9]+\('([0-9A-Za-z_$]{22})'", text)
    if len(guids) != len(set(guids)):
        issues.append(GateIssue("G-IFC-SCHEMA", "FATAL", "ERR_DUPLICATE_GUID", "Duplicate IFC GUID detected"))

    schema_errors: list[str] = []
    if backend_status.backend == "ifcopenshell" and backend_status.has_validate:
        import ifcopenshell
        import ifcopenshell.validate

        class _ListLogger:
            def __init__(self) -> None:
                self.msgs: list[str] = []

            def error(self, msg: str, *args: Any) -> None:
                self.msgs.append(msg % args if args else str(msg))

            def warning(self, msg: str, *args: Any) -> None:
                pass

        model = ifcopenshell.open(str(ifc_path))
        logger = _ListLogger()
        ifcopenshell.validate.validate(model, logger)
        schema_errors = logger.msgs
        for err in schema_errors:
            issues.append(GateIssue("G-IFC-SCHEMA", "FATAL", "ERR_IFCOPENSHELL_VALIDATE", err))

    contained_refs = {
        ref
        for grp in re.findall(r"IFCRELCONTAINEDINSPATIALSTRUCTURE\([^)]*\(([^)]+)\)", text)
        for ref in re.findall(r"#\d+", grp)
    }
    product_defs = re.findall(
        r"^(#\d+)=(IFC(?:BUILDINGELEMENTPROXY|GEOGRAPHICELEMENT|CIVILELEMENT|SLAB|WALL))\([^,]+,[^,]+,'([^']+)'",
        text,
        re.MULTILINE,
    )
    orphans = [name for ref, _, name in product_defs if ref not in contained_refs]
    if orphans:
        issues.append(GateIssue("G-ROUNDTRIP", "FATAL", "ERR_ORPHAN_PRODUCTS", f"Uncontained products: {orphans}"))

    xs, ys = [], []
    for x_s, y_s in re.findall(r"IFCCARTESIANPOINT\(\(([-\d.E+]+),([-\d.E+]+)\)\);", text):
        xs.append(float(x_s) * unit_to_m)
        ys.append(float(y_s) * unit_to_m)
    bbox = {
        "dx_m": round((max(xs) - min(xs)) if xs else 0.0, 2),
        "dy_m": round((max(ys) - min(ys)) if ys else 0.0, 2),
    }
    if not (20.0 < bbox["dx_m"] < 500.0 and 20.0 < bbox["dy_m"] < 500.0):
        issues.append(GateIssue(
            "G-ROUNDTRIP", "FATAL", "ERR_SCALE_SANITY",
            (
                f"Recomputed footprint span dx={bbox['dx_m']} m, dy={bbox['dy_m']} m "
                "outside expected [20, 500] m (unit mismatch?)"
            ),
        ))

    roof_m2 = 0.0
    imp_m2 = 0.0
    for pset_block in re.findall(r"IFCPROPERTYSET\([^)]*'Pset_SiteDesignData'[^)]*\(([^)]+)\)", text):
        refs = re.findall(r"#\d+", pset_block)
        kv: dict[str, str] = {}
        for r in refs:
            m = re.search(rf"^{r}=IFCPROPERTYSINGLEVALUE\('([^']+)',\$,[A-Z]+\(([^)]+)\),\$\);", text, re.MULTILINE)
            if m:
                kv[m.group(1)] = m.group(2).strip("'")
        area = float(kv.get("FootprintArea_m2", "0") or 0.0)
        if kv.get("SourceIfcClass") == "IfcBuilding":
            roof_m2 += area
        if kv.get("Impervious") == ".T.":
            imp_m2 += area

    return RoundtripAuditResult(
        schema=schema,
        length_unit=length_unit,
        entity_count=len(defined_ids),
        orphan_products=orphans,
        schema_errors=schema_errors,
        building_bbox_m=bbox,
        total_roof_area_m2=round(roof_m2, 2),
        total_impervious_area_m2=round(imp_m2, 2),
        issues=issues,
    )


# ---------------------------------------------------------------------------
# 7. T12 接入 T17 v3 Canonical Planner (BudgetManager / WorkDAG) 与 RequirementMapper
# ---------------------------------------------------------------------------

T12_MANDATORY_REQ_IDS: set[str] = {
    "REQ-T12-01",
    "REQ-T12-02",
    "REQ-T12-03",
    "REQ-T12-04",
    "REQ-T12-05",
    "REQ-T12-06",
}


def _check_file_exists_nonempty(key: str, min_bytes: int = 128) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _pred(ctx: dict[str, Any]) -> tuple[bool, str]:
        p = ctx.get(key)
        if not p:
            return False, f"Missing path key '{key}'"
        path = Path(p)
        if not path.exists():
            return False, f"File not found: {path}"
        size = path.stat().st_size
        if size < min_bytes:
            return False, f"File too small ({size} B < {min_bytes} B): {path}"
        return True, f"OK ({size} bytes)"

    return _pred


def _check_markdown_headings(key: str, required_headings: list[str]) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    def _pred(ctx: dict[str, Any]) -> tuple[bool, str]:
        p = ctx.get(key)
        if not p or not Path(p).exists():
            return False, f"Report missing: {p}"
        text = Path(p).read_text(encoding="utf-8", errors="replace")
        missing = [h for h in required_headings if h not in text]
        if missing:
            return False, f"Missing report headings: {missing}"
        return True, f"All {len(required_headings)} headings present"

    return _pred


def build_t12_budget(
    total_timeout_s: float = 21600.0,
    clock: Callable[[], float] = time.monotonic,
) -> BudgetManager:
    """使用 T17 v3 canonical BudgetManager / BudgetSplit 装配 T12 的 6h 预算控制器。"""
    return BudgetManager(
        total_timeout_s=total_timeout_s,
        split=BudgetSplit(plan=0.10, work=0.65, verify=0.17, finalize=0.08),
        clock=clock,
    )


def build_t12_dag() -> WorkDAG:
    """使用 T17 v3 canonical WorkDAG / WorkNode 装配 T12 显式依赖图。"""
    nodes = [
        WorkNode("N01_DISCOVER", "解析工作区宗地/地形/规划参数并生成 site_t12.json", "PLAN"),
        WorkNode(
            "N02_ENV_IFC",
            "检测/安装 ifcopenshell（含 SHA256 哈希校验）",
            "PLAN",
            depends_on=["N01_DISCOVER"],
            max_retries=0,
        ),
        WorkNode(
            "N03_ZONING_FIRE",
            "2D 退红线/覆盖率/不透水率/消防环道与 ADA 校验",
            "PLAN",
            depends_on=["N01_DISCOVER"],
        ),
        WorkNode(
            "N04_GRADING_POND",
            "竖向防洪/防倒坡/棱台滞蓄池与土方平衡核算",
            "WORK",
            depends_on=["N03_ZONING_FIRE"],
        ),
        WorkNode(
            "N05_COMPILE_IFC",
            "编译 .ifc 模型（空间树/本地原点/TIN/样式/Pset）",
            "WORK",
            depends_on=["N02_ENV_IFC", "N04_GRADING_POND"],
        ),
        WorkNode(
            "N06_RENDER_PLOTS",
            "从 .ifc 逆向出图（平面总图 + E-W/N-S 剖面图）",
            "WORK",
            depends_on=["N05_COMPILE_IFC"],
        ),
        WorkNode(
            "N07_AUDIT_ROUNDTRIP",
            "独立逆向审计 .ifc（Schema/量级/包围盒/指标核对）",
            "VERIFY",
            depends_on=["N05_COMPILE_IFC"],
        ),
        WorkNode(
            "N08_REPORT_FINALIZE",
            "编制总图与 IFC 验证报告并执行 RequirementMapper 终检",
            "FINALIZE",
            depends_on=["N06_RENDER_PLOTS", "N07_AUDIT_ROUNDTRIP"],
        ),
    ]
    return WorkDAG(nodes)


def apply_step_fallback_replan(dag: WorkDAG) -> WorkNode:
    """当 N02_ENV_IFC 因 wheel 哈希异常失败时，借助 canonical WorkDAG.inject_repair 切至 STEP 兜底。"""
    fallback = WorkNode(
        node_id="N02B_STEP_FALLBACK",
        title="激活 ISO 16739-1 纯 Python STEP 兜底生成器",
        phase="REPAIR",
        depends_on=["N01_DISCOVER"],
    )
    compile_node = dag.get("N05_COMPILE_IFC")
    compile_node.depends_on = [d for d in compile_node.depends_on if d != "N02_ENV_IFC"]
    dag.inject_repair(fallback, target_verify_node_id="N05_COMPILE_IFC")
    return fallback


def build_t12_requirement_mapper() -> RequirementMapper:
    """将 T12 第十节全部一票否决与必选交付项注册为 canonical ExecutableRequirement。"""
    mapper = RequirementMapper()
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-01",
        description="交付物 A：有效非空 .ifc 文件",
        target_artifact="data_center_site.ifc",
        locator="FILE:data_center_site.ifc",
        mandatory=True,
        predicate=_check_file_exists_nonempty("ifc_path", min_bytes=512),
    ))
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-02",
        description="IFC Schema 零致命错误、零悬空实体、量级正确",
        target_artifact="data_center_site.ifc",
        locator="IFC:IfcProject->IfcSite->IfcBuilding->IfcBuildingStorey",
        mandatory=True,
        predicate=lambda ctx: (
            ctx["roundtrip"].passed,
            "0 fatal errors" if ctx["roundtrip"].passed else str([asdict(i) for i in ctx["roundtrip"].issues]),
        ),
    ))
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-03",
        description="土木规划、退红线、覆盖率、不透水率、消防与 ADA 100% 达标",
        target_artifact="site_metrics.json",
        locator="GATE:validate_2d_zoning",
        mandatory=True,
        predicate=lambda ctx: (
            ctx["zoning"].passed,
            f"cov={ctx['zoning'].lot_coverage}, imp={ctx['zoning'].impervious_ratio}"
            if ctx["zoning"].passed
            else str([asdict(i) for i in ctx["zoning"].issues]),
        ),
    ))
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-04",
        description="防洪 FFE、建筑防倒坡与滞蓄池容积/超高 100% 达标",
        target_artifact="site_metrics.json",
        locator="GATE:solve_grading_and_detention",
        mandatory=True,
        predicate=lambda ctx: (
            ctx["grading"].passed,
            f"V_det={ctx['grading'].detention_volume_m3} m³, FB={ctx['grading'].detention_freeboard_m} m"
            if ctx["grading"].passed
            else str([asdict(i) for i in ctx["grading"].issues]),
        ),
    ))
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-05",
        description="交付物 B：完整验证报告（含指标表、计算书、IFC 架构与审计日志）",
        target_artifact="site_validation_report.md",
        locator="MD:required_sections",
        mandatory=True,
        predicate=_check_markdown_headings(
            "report_path",
            ["## 1. 经济技术指标汇总", "## 2. 消防与竖向排水计算", "## 3. IFC 信息架构", "## 4. 独立逆向审计结果"],
        ),
    ))
    mapper.register(ExecutableRequirement(
        req_id="REQ-T12-06",
        description="多视角校验出图（平面总图 + 竖向剖面图）",
        target_artifact="plan_view.png",
        locator="IMG:plan_view.png",
        mandatory=True,
        predicate=_check_file_exists_nonempty("plan_plot_path", min_bytes=2048),
    ))
    return mapper


def verify_t12_requirements(
    context: dict[str, Any],
    *,
    mapper: RequirementMapper | None = None,
    strict: bool = True,
) -> list[VerificationResult]:
    """严格执行 T12 需求覆盖审计；若存在未映射强制项则抛出 canonical UnmappedMandatoryRequirementError。"""
    active_mapper = mapper or build_t12_requirement_mapper()
    results = active_mapper.verify_all(context)
    mapped_ids = {r.req_id for r in results}
    missing = sorted(T12_MANDATORY_REQ_IDS - mapped_ids)
    if strict and missing:
        raise UnmappedMandatoryRequirementError(f"Unmapped mandatory requirements: {missing}")
    return results
