from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class AABB:
    id: str
    kind: str  # "beam" | "column" | "nec_no_water" | "aisle_clear" | "obstacle"
    bmin: Vec3
    bmax: Vec3


@dataclass(frozen=True)
class SprinklerHead:
    id: str
    pos: Vec3  # (x, y, z_deflector) in mm
    clear_radius_mm: float = 450.0
    clear_below_mm: float = 457.0  # NFPA 13 18-inch deflector clearance


@dataclass(frozen=True)
class ServiceSpec:
    id: str
    discipline: str  # "water" | "power" | "telecom" | "duct" | "sprinkler"
    width_mm: float  # 矩形宽或圆管外径 OD
    height_mm: float  # 矩形高或圆管外径 OD
    insul_mm: float = 0.0
    flange_mm: float = 0.0
    clearance_mm: float = 50.0
    maint_top_mm: float = 0.0
    hanger_mm: float = 60.0
    max_support_span_mm: float = 3000.0
    is_round: bool = True

    @property
    def half_w_phys(self) -> float:
        return self.width_mm / 2.0 + self.insul_mm + self.flange_mm

    @property
    def half_h_phys(self) -> float:
        return self.height_mm / 2.0 + self.insul_mm + self.flange_mm

    @property
    def half_w_env(self) -> float:
        return self.half_w_phys + self.clearance_mm

    @property
    def half_h_env_down(self) -> float:
        return self.half_h_phys + self.hanger_mm + self.clearance_mm

    @property
    def half_h_env_up(self) -> float:
        return self.half_h_phys + self.maint_top_mm + self.clearance_mm

    @property
    def radius_phys(self) -> float:
        return max(self.half_w_phys, self.half_h_phys)

    @property
    def radius_env(self) -> float:
        return max(self.half_w_env, self.half_h_env_down, self.half_h_env_up)


@dataclass(frozen=True)
class RouteSegment:
    seg_id: str
    service_id: str
    p1: Vec3  # mm
    p2: Vec3  # mm
    role: str = "trunk"  # "trunk" | "branch" | "drop" | "riser"
    row_id: str | None = None
    target_id: str | None = None

    @property
    def length_mm(self) -> float:
        return math.dist(self.p1, self.p2)


@dataclass(frozen=True)
class SupportHanger:
    support_id: str
    service_id: str
    seg_id: str
    pos: Vec3  # 管中心附着点 (mm)
    rod_top_z: float  # 上部结构锚固标高 (mm)


@dataclass(frozen=True)
class Violation:
    code: str
    severity: str  # "HARD" | "SOFT"
    entity_a: str
    entity_b: str
    margin_mm: float  # < 0 表示侵犯量
    detail: str


@dataclass
class VerificationReport:
    gate1_geometry_pass: bool
    gate2_coverage_pass: bool
    hard_clash_count: int
    soft_clash_count: int
    violation_counts: dict[str, int]
    violations: list[Violation]
    row_coverage: dict[str, float]
    service_coverage: dict[str, float]
    crah_reached: int
    crah_total: int
    total_length_mm: float
    bend_90_count: int
    z_flip_count: int
    support_count: int
    drop_count: int
    min_clearance_mm: float


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def seg_to_seg_dist_3d(p1: Vec3, q1: Vec3, p2: Vec3, q2: Vec3) -> float:
    """精确解析三维两线段最小欧氏距离（处理平行与退化点）。"""
    d1 = _sub(q1, p1)
    d2 = _sub(q2, p2)
    r = _sub(p1, p2)
    a = _dot(d1, d1)
    e = _dot(d2, d2)
    f = _dot(d2, r)
    eps = 1e-9

    if a <= eps and e <= eps:
        return math.dist(p1, p2)
    if a <= eps:
        s = 0.0
        t = _clamp(f / e)
    else:
        c = _dot(d1, r)
        if e <= eps:
            t = 0.0
            s = _clamp(-c / a)
        else:
            b = _dot(d1, d2)
            denom = a * e - b * b
            s = _clamp((b * f - c * e) / denom) if abs(denom) > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = _clamp(-c / a)
            elif t > 1.0:
                t = 1.0
                s = _clamp((b - c) / a)

    c1 = (p1[0] + d1[0] * s, p1[1] + d1[1] * s, p1[2] + d1[2] * s)
    c2 = (p2[0] + d2[0] * t, p2[1] + d2[1] * t, p2[2] + d2[2] * t)
    return math.dist(c1, c2)


def _point_to_aabb_dist(pt: Vec3, bmin: Vec3, bmax: Vec3) -> float:
    dx = max(bmin[0] - pt[0], 0.0, pt[0] - bmax[0])
    dy = max(bmin[1] - pt[1], 0.0, pt[1] - bmax[1])
    dz = max(bmin[2] - pt[2], 0.0, pt[2] - bmax[2])
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def seg_to_aabb_dist_3d(p: Vec3, q: Vec3, bmin: Vec3, bmax: Vec3) -> float:
    """精确求解三维线段到 AABB 的最小欧氏距离（凸函数黄金分割收敛）。"""
    lo, hi = 0.0, 1.0
    inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
    inv_phi2 = (3.0 - math.sqrt(5.0)) / 2.0

    def f(t: float) -> float:
        pt = (
            p[0] + (q[0] - p[0]) * t,
            p[1] + (q[1] - p[1]) * t,
            p[2] + (q[2] - p[2]) * t,
        )
        return _point_to_aabb_dist(pt, bmin, bmax)

    c = lo + inv_phi2 * (hi - lo)
    d = lo + inv_phi * (hi - lo)
    fc, fd = f(c), f(d)
    for _ in range(42):
        if fc < fd:
            hi, d, fd = d, c, fc
            c = lo + inv_phi2 * (hi - lo)
            fc = f(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + inv_phi * (hi - lo)
            fd = f(d)
    return min(fc, fd, f(0.0), f(1.0))


def _shares_endpoint(a: RouteSegment, b: RouteSegment, tol_mm: float = 2.0) -> bool:
    if a.service_id != b.service_id:
        return False
    return (
        math.dist(a.p1, b.p1) <= tol_mm
        or math.dist(a.p1, b.p2) <= tol_mm
        or math.dist(a.p2, b.p1) <= tol_mm
        or math.dist(a.p2, b.p2) <= tol_mm
    )


def verify_mep_solution(
    segments: list[RouteSegment],
    supports: list[SupportHanger],
    services: dict[str, ServiceSpec],
    elevations_mm: dict[str, float],
    obstacles: list[AABB],
    sprinklers: list[SprinklerHead],
    required_rows: list[str],
    crah_ports: dict[str, Vec3],
    power_telecom_min_sep_mm: float = 300.0,
    extra_tol_mm: float = 0.0,
) -> VerificationReport:
    """独立校验器：Gate 1（几何/规范零冲突）+ Gate 2（拓扑/覆盖/支吊架完整度）。"""
    violations: list[Violation] = []
    min_margin = float("inf")
    hard_clashes = 0
    soft_clashes = 0

    beam_bos = elevations_mm["governing_beam_bos"]
    min_clear = elevations_mm["min_mep_clear"]

    # 1. MEP x MEP 碰撞 & 强弱电隔离 & 电上水下检查
    n = len(segments)
    for i in range(n):
        si = segments[i]
        spec_i = services[si.service_id]
        for j in range(i + 1, n):
            sj = segments[j]
            if _shares_endpoint(si, sj):
                continue
            spec_j = services[sj.service_id]
            d = seg_to_seg_dist_3d(si.p1, si.p2, sj.p1, sj.p2)

            phys_req = spec_i.radius_phys + spec_j.radius_phys
            env_req = spec_i.radius_env + spec_j.radius_env + extra_tol_mm
            margin = d - env_req
            min_margin = min(min_margin, margin)

            if d < phys_req:
                hard_clashes += 1
                violations.append(
                    Violation(
                        "ERR_CLASH",
                        "HARD",
                        si.seg_id,
                        sj.seg_id,
                        d - phys_req,
                        "MEP hard clash",
                    )
                )
            elif d < env_req:
                soft_clashes += 1
                violations.append(
                    Violation(
                        "ERR_CLASH",
                        "SOFT",
                        si.seg_id,
                        sj.seg_id,
                        margin,
                        "MEP envelope/clearance clash",
                    )
                )

            discs = {spec_i.discipline, spec_j.discipline}
            if discs == {"power", "telecom"}:
                edge_gap = d - (spec_i.radius_phys + spec_j.radius_phys)
                req_sep = power_telecom_min_sep_mm + extra_tol_mm
                if edge_gap < req_sep:
                    msg = (
                        f"Power-telecom edge gap {edge_gap:.1f}mm "
                        f"< {power_telecom_min_sep_mm:.1f}mm"
                    )
                    violations.append(
                        Violation(
                            "power_telecom_separation",
                            "HARD",
                            si.seg_id,
                            sj.seg_id,
                            edge_gap - req_sep,
                            msg,
                        )
                    )

            if discs == {"water", "power"}:
                w_seg, p_seg = (
                    (si, sj) if spec_i.discipline == "water" else (sj, si)
                )
                d_xy = seg_to_seg_dist_3d(
                    (w_seg.p1[0], w_seg.p1[1], 0.0),
                    (w_seg.p2[0], w_seg.p2[1], 0.0),
                    (p_seg.p1[0], p_seg.p1[1], 0.0),
                    (p_seg.p2[0], p_seg.p2[1], 0.0),
                )
                if d_xy < (spec_i.half_w_phys + spec_j.half_w_phys):
                    if min(w_seg.p1[2], w_seg.p2[2]) > max(p_seg.p1[2], p_seg.p2[2]):
                        violations.append(
                            Violation(
                                "nec_no_water",
                                "HARD",
                                w_seg.seg_id,
                                p_seg.seg_id,
                                -1.0,
                                "Water pipe routed directly above power busway/tray",
                            )
                        )

    # 2. 净高边界 (clear_height) + 结构梁柱/NEC禁区碰撞
    for s in segments:
        spec = services[s.service_id]
        top_z = max(s.p1[2], s.p2[2]) + spec.half_h_env_up + extra_tol_mm
        bot_z = min(s.p1[2], s.p2[2]) - spec.half_h_env_down - extra_tol_mm

        if s.role in ("trunk", "branch"):
            if bot_z < min_clear:
                violations.append(
                    Violation(
                        "clear_height",
                        "HARD",
                        s.seg_id,
                        "min_mep_clear",
                        bot_z - min_clear,
                        f"BOP_env {bot_z:.1f}mm < min_clear {min_clear:.1f}mm",
                    )
                )
            if top_z > beam_bos:
                hard_clashes += 1
                violations.append(
                    Violation(
                        "ERR_CLASH",
                        "HARD",
                        s.seg_id,
                        "governing_beam_bos",
                        beam_bos - top_z,
                        f"TOP_env {top_z:.1f}mm > beam_bos {beam_bos:.1f}mm",
                    )
                )

        for obs in obstacles:
            d_obs = seg_to_aabb_dist_3d(s.p1, s.p2, obs.bmin, obs.bmax)
            req = spec.radius_env + extra_tol_mm
            if obs.kind == "nec_no_water":
                if spec.discipline in ("water", "sprinkler") and d_obs < req:
                    violations.append(
                        Violation(
                            "nec_no_water",
                            "HARD",
                            s.seg_id,
                            obs.id,
                            d_obs - req,
                            "NEC 110.26 violation",
                        )
                    )
            elif d_obs < req:
                hard_clashes += 1
                violations.append(
                    Violation(
                        "ERR_CLASH",
                        "HARD",
                        s.seg_id,
                        obs.id,
                        d_obs - req,
                        f"Obstacle clash ({obs.kind})",
                    )
                )

        # 3. NFPA 13 喷淋遮挡检查 (sprinkler_obstruction_offset)
        for sp in sprinklers:
            d_xy = seg_to_seg_dist_3d(
                (s.p1[0], s.p1[1], 0.0),
                (s.p2[0], s.p2[1], 0.0),
                (sp.pos[0], sp.pos[1], 0.0),
                (sp.pos[0], sp.pos[1], 0.0),
            )
            seg_top = max(s.p1[2], s.p2[2]) + spec.half_h_phys
            dz_below = sp.pos[2] - seg_top
            xy_limit = sp.clear_radius_mm + spec.half_w_phys + extra_tol_mm
            z_limit = sp.clear_below_mm + extra_tol_mm
            if d_xy < xy_limit and 0.0 <= dz_below < z_limit:
                msg = (
                    f"NFPA 13 obstruction: d_xy={d_xy:.1f}mm, "
                    f"dz_below={dz_below:.1f}mm"
                )
                violations.append(
                    Violation(
                        "sprinkler_obstruction_offset",
                        "HARD",
                        s.seg_id,
                        sp.id,
                        dz_below - sp.clear_below_mm,
                        msg,
                    )
                )

    # 4. 支吊架完整性检查 (supports)
    supports_by_seg: dict[str, list[SupportHanger]] = {}
    for sup in supports:
        supports_by_seg.setdefault(sup.seg_id, []).append(sup)

    for s in segments:
        if s.role not in ("trunk", "branch"):
            continue
        spec = services[s.service_id]
        min_needed = max(1, math.ceil(s.length_mm / spec.max_support_span_mm))
        actual = len(supports_by_seg.get(s.seg_id, []))
        if actual < min_needed:
            msg = (
                f"Needs >= {min_needed} supports "
                f"(span <= {spec.max_support_span_mm}mm), got {actual}"
            )
            violations.append(
                Violation(
                    "support",
                    "HARD",
                    s.seg_id,
                    "hanger_spacing",
                    float(actual - min_needed),
                    msg,
                )
            )

    # 5. 拓扑覆盖率：排、服务、全部 CRAH 接口闭合
    row_services_hit: dict[str, set[str]] = {r: set() for r in required_rows}
    svc_segments: dict[str, int] = {sid: 0 for sid in services}
    drop_count = 0

    for s in segments:
        svc_segments[s.service_id] = svc_segments.get(s.service_id, 0) + 1
        if s.role == "drop":
            drop_count += 1
        if s.row_id and s.row_id in row_services_hit:
            row_services_hit[s.row_id].add(s.service_id)

    n_services = max(len(services), 1)
    row_cov = {r: len(row_services_hit[r]) / n_services for r in required_rows}
    svc_cov: dict[str, float] = {}
    for sid in services:
        if required_rows:
            hit_cnt = sum(1 for r in required_rows if sid in row_services_hit[r])
            svc_cov[sid] = hit_cnt / len(required_rows)
        else:
            svc_cov[sid] = 1.0 if svc_segments.get(sid, 0) > 0 else 0.0

    crah_reached = 0
    for cid, port in crah_ports.items():
        reached = any(
            math.dist(s.p1, port) <= 5.0 or math.dist(s.p2, port) <= 5.0
            for s in segments
        )
        if reached:
            crah_reached += 1
        else:
            violations.append(
                Violation(
                    "coverage",
                    "HARD",
                    cid,
                    "port_unreached",
                    -1.0,
                    f"CRAH {cid} port not reached",
                )
            )

    # 6. 统计弯头与 Z 向翻弯
    bend_90 = 0
    z_flips = 0
    by_svc: dict[str, list[RouteSegment]] = {}
    for s in segments:
        by_svc.setdefault(s.service_id, []).append(s)
    for segs in by_svc.values():
        for i in range(len(segs) - 1):
            a, b = segs[i], segs[i + 1]
            if math.dist(a.p2, b.p1) <= 2.0:
                v1 = _sub(a.p2, a.p1)
                v2 = _sub(b.p2, b.p1)
                l1, l2 = math.dist(a.p1, a.p2), math.dist(b.p1, b.p2)
                if l1 > 1e-3 and l2 > 1e-3:
                    cos_t = _dot(v1, v2) / (l1 * l2)
                    if abs(cos_t) < 0.25:
                        bend_90 += 1
                    if abs(v1[2]) > 10.0 or abs(v2[2]) > 10.0:
                        z_flips += 1

    v_counts: dict[str, int] = {}
    for v in violations:
        v_counts[v.code] = v_counts.get(v.code, 0) + 1

    gate1_pass = (
        hard_clashes == 0
        and soft_clashes == 0
        and v_counts.get("clear_height", 0) == 0
        and v_counts.get("sprinkler_obstruction_offset", 0) == 0
        and v_counts.get("power_telecom_separation", 0) == 0
        and v_counts.get("nec_no_water", 0) == 0
    )
    gate2_pass = (
        all(cov >= 1.0 for cov in row_cov.values())
        and all(cov >= 1.0 for cov in svc_cov.values())
        and crah_reached == len(crah_ports)
        and v_counts.get("support", 0) == 0
        and drop_count > 0
    )

    return VerificationReport(
        gate1_geometry_pass=gate1_pass,
        gate2_coverage_pass=gate2_pass,
        hard_clash_count=hard_clashes,
        soft_clash_count=soft_clashes,
        violation_counts=v_counts,
        violations=violations,
        row_coverage=row_cov,
        service_coverage=svc_cov,
        crah_reached=crah_reached,
        crah_total=len(crah_ports),
        total_length_mm=sum(s.length_mm for s in segments),
        bend_90_count=bend_90,
        z_flip_count=z_flips,
        support_count=len(supports),
        drop_count=drop_count,
        min_clearance_mm=0.0 if min_margin == float("inf") else min_margin,
    )
