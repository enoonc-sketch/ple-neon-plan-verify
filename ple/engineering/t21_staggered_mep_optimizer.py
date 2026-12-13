"""t21_staggered_mep_optimizer.py — Solver & Engineering Engine for T21 (data-hall-mep-routing-offset)."""

from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode
from ple.planner.parser import ParsedInstruction, parse_instruction

Vec3 = tuple[float, float, float]


# ---------------------------------------------------------------------------
# 1. Exact 3D Computational Geometry (Segment-to-AABB & Segment-to-Segment)
# ---------------------------------------------------------------------------


def _vsub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vdot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vnorm(a: Vec3) -> float:
    return math.sqrt(_vdot(a, a))


def seg_to_aabb_exact_3d(p1: Vec3, p2: Vec3, box_min: Vec3, box_max: Vec3) -> float:
    """Exact analytical minimum Euclidean distance between 3D segment P1->P2 and AABB [box_min, box_max].

    f(t) = dist^2(P(t), AABB) is convex and piecewise quadratic on [0, 1] with at most 6 breakpoints
    where P_i(t) crosses box_min[i] or box_max[i]. Evaluating the exact quadratic minimum on every
    sub-interval yields machine-precision exact distance with zero AABB-over-segment bloat.
    """
    d = _vsub(p2, p1)
    if _vdot(d, d) <= 1e-18:
        sq = 0.0
        for i in range(3):
            if p1[i] < box_min[i]:
                sq += (box_min[i] - p1[i]) ** 2
            elif p1[i] > box_max[i]:
                sq += (p1[i] - box_max[i]) ** 2
        return math.sqrt(sq)

    breaks = {0.0, 1.0}
    for i in range(3):
        if abs(d[i]) > 1e-15:
            for bound in (box_min[i], box_max[i]):
                t = (bound - p1[i]) / d[i]
                if 0.0 < t < 1.0:
                    breaks.add(t)

    pts = sorted(breaks)
    best_sq = float("inf")

    def _eval_sq(t: float) -> float:
        sq = 0.0
        for i in range(3):
            v = p1[i] + t * d[i]
            if v < box_min[i]:
                sq += (box_min[i] - v) ** 2
            elif v > box_max[i]:
                sq += (v - box_max[i]) ** 2
        return sq

    for idx in range(len(pts) - 1):
        t0, t1 = pts[idx], pts[idx + 1]
        tm = 0.5 * (t0 + t1)
        a_coef = 0.0
        b_coef = 0.0
        for i in range(3):
            vm = p1[i] + tm * d[i]
            if vm < box_min[i]:
                diff0 = p1[i] - box_min[i]
                a_coef += d[i] * d[i]
                b_coef += 2.0 * diff0 * d[i]
            elif vm > box_max[i]:
                diff0 = p1[i] - box_max[i]
                a_coef += d[i] * d[i]
                b_coef += 2.0 * diff0 * d[i]

        candidates = [t0, t1]
        if a_coef > 1e-18:
            t_star = -b_coef / (2.0 * a_coef)
            if t0 < t_star < t1:
                candidates.append(t_star)

        for tc in candidates:
            sq = _eval_sq(tc)
            if sq < best_sq:
                best_sq = sq
                if best_sq <= 1e-18:
                    return 0.0
    return math.sqrt(max(0.0, best_sq))


def seg_to_seg_exact_3d(p1: Vec3, p2: Vec3, q1: Vec3, q2: Vec3) -> float:
    """Exact minimum Euclidean distance between two 3D line segments (Ericson algorithm)."""
    u = _vsub(p2, p1)
    v = _vsub(q2, q1)
    w = _vsub(p1, q1)
    a = _vdot(u, u)
    b = _vdot(u, v)
    c = _vdot(v, v)
    d = _vdot(u, w)
    e = _vdot(v, w)
    eps = 1e-12

    if a <= eps and c <= eps:
        return _vnorm(w)
    if a <= eps:
        s = 0.0
        t = min(1.0, max(0.0, e / c))
    else:
        if c <= eps:
            t = 0.0
            s = min(1.0, max(0.0, -d / a))
        else:
            denom = a * c - b * b
            s = min(1.0, max(0.0, (b * e - c * d) / denom)) if denom > eps else 0.0
            t = (b * s + e) / c
            if t < 0.0:
                t = 0.0
                s = min(1.0, max(0.0, -d / a))
            elif t > 1.0:
                t = 1.0
                s = min(1.0, max(0.0, (b - d) / a))

    cp = (p1[0] + s * u[0], p1[1] + s * u[1], p1[2] + s * u[2])
    cq = (q1[0] + t * v[0], q1[1] + t * v[1], q1[2] + t * v[2])
    return _vnorm(_vsub(cp, cq))


# ---------------------------------------------------------------------------
# 2. Fabrication Angle & Concentric Offset Helpers
# ---------------------------------------------------------------------------


def verify_fabrication_angles(
    waypoints: list[Vec3],
    allowed_angles_deg: list[float],
    min_seg_m: float,
    angle_tol_deg: float = 0.1,
) -> dict[str, Any]:
    """Validate discrete turning angles (45°/90°) and minimum straight segment length."""
    violations: list[str] = []
    fittings: list[dict[str, Any]] = []
    if len(waypoints) < 2:
        return {"passed": False, "violations": ["Route has fewer than 2 waypoints"], "fittings": []}

    seg_vecs: list[Vec3] = []
    seg_lens: list[float] = []
    for i in range(len(waypoints) - 1):
        v = _vsub(waypoints[i + 1], waypoints[i])
        L = _vnorm(v)
        seg_vecs.append(v)
        seg_lens.append(L)
        if L + 1e-6 < min_seg_m:
            violations.append(f"Segment {i} length {L:.4f}m < min_seg_m {min_seg_m:.4f}m")

    for i in range(len(seg_vecs) - 1):
        l1, l2 = seg_lens[i], seg_lens[i + 1]
        if l1 <= 1e-9 or l2 <= 1e-9:
            continue
        cos_th = max(-1.0, min(1.0, _vdot(seg_vecs[i], seg_vecs[i + 1]) / (l1 * l2)))
        theta_deg = math.degrees(math.acos(cos_th))
        if theta_deg <= angle_tol_deg:
            continue
        matched = any(abs(theta_deg - a) <= angle_tol_deg for a in allowed_angles_deg)
        fittings.append(
            {"vertex_index": i + 1, "point": list(waypoints[i + 1]), "angle_deg": round(theta_deg, 3), "valid": matched}
        )
        if not matched:
            violations.append(
                f"Vertex {i + 1} angle {theta_deg:.3f}° not in allowed {allowed_angles_deg} (±{angle_tol_deg}°)"
            )

    return {
        "passed": len(violations) == 0,
        "violations": violations,
        "fittings": fittings,
        "total_length_m": sum(seg_lens),
    }


def concentric_offset_shift(delta_w: float, theta_deg: float) -> float:
    """Axial lead shift Δs = Δw * tan(θ/2) so parallel pipes stay concentric through an elbow."""
    return delta_w * math.tan(math.radians(theta_deg) / 2.0)


# ---------------------------------------------------------------------------
# 3. Hydraulics (Darcy-Weisbach + Colebrook-White) & Airflow (Huebscher)
# ---------------------------------------------------------------------------


def friction_factor_colebrook(re_num: float, rel_rough: float) -> float:
    """Solve Colebrook-White friction factor initialized with Haaland explicit estimate."""
    if re_num <= 0:
        return 0.0
    if re_num < 2300.0:
        return 64.0 / re_num
    inv_sqrt_f = -1.8 * math.log10((rel_rough / 3.7) ** 1.11 + 6.9 / re_num)
    f = 1.0 / (inv_sqrt_f**2)
    for _ in range(15):
        rhs = -2.0 * math.log10(rel_rough / 3.7 + 2.51 / (re_num * math.sqrt(f)))
        f_new = 1.0 / (rhs**2)
        if abs(f_new - f) < 1e-12:
            return f_new
        f = f_new
    return f


def calc_hydraulics_dw(
    waypoints: list[Vec3],
    d_in_m: float,
    flow_m3_s: float,
    rho: float = 999.9,
    mu: float = 1.428e-3,
    rough_m: float = 4.5e-5,
    k_map: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Compute Darcy-Weisbach friction + minor loss and straight-line baseline delta (%)."""
    if k_map is None:
        k_map = {45: 0.16, 90: 0.60}
    area = math.pi * (d_in_m**2) / 4.0
    vel = flow_m3_s / area
    q_dyn = 0.5 * rho * (vel**2)
    re_num = rho * vel * d_in_m / mu
    f = friction_factor_colebrook(re_num, rough_m / d_in_m)

    total_len = 0.0
    k_sum = 0.0
    elbow_counts = {45: 0, 90: 0}
    vecs = [_vsub(waypoints[i + 1], waypoints[i]) for i in range(len(waypoints) - 1)]
    lens = [_vnorm(v) for v in vecs]
    total_len = sum(lens)

    for i in range(len(vecs) - 1):
        if lens[i] <= 1e-9 or lens[i + 1] <= 1e-9:
            continue
        ang = math.degrees(math.acos(max(-1.0, min(1.0, _vdot(vecs[i], vecs[i + 1]) / (lens[i] * lens[i + 1])))))
        if abs(ang - 45.0) <= 1.0:
            k_sum += k_map.get(45, 0.16)
            elbow_counts[45] += 1
        elif abs(ang - 90.0) <= 1.0:
            k_sum += k_map.get(90, 0.60)
            elbow_counts[90] += 1

    dp_friction_kpa = (f * (total_len / d_in_m) * q_dyn) / 1000.0
    dp_minor_kpa = (k_sum * q_dyn) / 1000.0
    dp_total_kpa = dp_friction_kpa + dp_minor_kpa

    straight_len = _vnorm(_vsub(waypoints[-1], waypoints[0]))
    dp_straight_kpa = (f * (straight_len / d_in_m) * q_dyn) / 1000.0
    delta_pct = ((dp_total_kpa - dp_straight_kpa) / dp_straight_kpa * 100.0) if dp_straight_kpa > 1e-9 else 0.0

    return {
        "velocity_m_s": round(vel, 4),
        "reynolds": round(re_num, 1),
        "friction_factor": round(f, 6),
        "total_length_m": round(total_len, 4),
        "straight_length_m": round(straight_len, 4),
        "elbow_counts": elbow_counts,
        "k_sum": round(k_sum, 4),
        "dp_straight_kpa": round(dp_straight_kpa, 3),
        "dp_friction_kpa": round(dp_friction_kpa, 3),
        "dp_minor_kpa": round(dp_minor_kpa, 3),
        "dp_total_kpa": round(dp_total_kpa, 3),
        "delta_pct": round(delta_pct, 2),
    }


def calc_duct_airflow(
    waypoints: list[Vec3],
    width_m: float,
    height_m: float,
    flow_m3_s: float,
    rho_air: float = 1.20,
    mu_air: float = 1.81e-5,
    rough_m: float = 9.0e-5,
    turning_vanes: bool = True,
) -> dict[str, Any]:
    """Compute rectangular duct airflow pressure drop using Huebscher equivalent diameter."""
    area = width_m * height_m
    aspect_ratio = max(width_m, height_m) / min(width_m, height_m)
    d_eq = 1.30 * ((width_m * height_m) ** 0.625) / ((width_m + height_m) ** 0.25)
    vel = flow_m3_s / area
    q_dyn = 0.5 * rho_air * (vel**2)
    re_num = rho_air * vel * d_eq / mu_air
    f = friction_factor_colebrook(re_num, rough_m / d_eq)

    vecs = [_vsub(waypoints[i + 1], waypoints[i]) for i in range(len(waypoints) - 1)]
    lens = [_vnorm(v) for v in vecs]
    total_len = sum(lens)
    c_90 = 0.25 if turning_vanes else 1.20
    c_45 = 0.14 if turning_vanes else 0.35
    c_sum = 0.0
    for i in range(len(vecs) - 1):
        if lens[i] <= 1e-9 or lens[i + 1] <= 1e-9:
            continue
        ang = math.degrees(math.acos(max(-1.0, min(1.0, _vdot(vecs[i], vecs[i + 1]) / (lens[i] * lens[i + 1])))))
        if abs(ang - 45.0) <= 1.0:
            c_sum += c_45
        elif abs(ang - 90.0) <= 1.0:
            c_sum += c_90

    dp_friction_pa = f * (total_len / d_eq) * q_dyn
    dp_minor_pa = c_sum * q_dyn
    dp_total_pa = dp_friction_pa + dp_minor_pa
    straight_len = _vnorm(_vsub(waypoints[-1], waypoints[0]))
    dp_straight_pa = f * (straight_len / d_eq) * q_dyn
    delta_pct = ((dp_total_pa - dp_straight_pa) / dp_straight_pa * 100.0) if dp_straight_pa > 1e-9 else 0.0

    return {
        "d_eq_m": round(d_eq, 4),
        "aspect_ratio": round(aspect_ratio, 3),
        "turning_vanes": turning_vanes,
        "velocity_m_s": round(vel, 3),
        "dp_straight_pa": round(dp_straight_pa, 2),
        "dp_friction_pa": round(dp_friction_pa, 2),
        "dp_minor_pa": round(dp_minor_pa, 2),
        "dp_total_pa": round(dp_total_pa, 2),
        "delta_pct": round(delta_pct, 2),
    }


# ---------------------------------------------------------------------------
# 4. Staggered Grid Environment & Discrete 0°/45°/90° A* Router
# ---------------------------------------------------------------------------


@dataclass
class BoxObstacle:
    id: str
    kind: str  # "column" | "beam" | "nec_no_water"
    bmin: Vec3
    bmax: Vec3


@dataclass
class StaggeredHallModel:
    obstacles: list[BoxObstacle]
    constraints: dict[str, Any]
    beams_raw: list[dict[str, Any]]
    bounds_xy: tuple[float, float, float, float]

    @classmethod
    def from_schema(cls, data: dict[str, Any]) -> StaggeredHallModel:
        obstacles: list[BoxObstacle] = []
        xs: list[float] = []
        ys: list[float] = []
        z_ceil = float(data.get("ceiling_z_m", 6.0))

        for col in data.get("columns", []):
            cx, cy = float(col["x"]), float(col["y"])
            fp = float(col.get("fireproofing_m", 0.05))
            hx = float(col["w_bare_m"]) / 2.0 + fp
            hy = float(col["d_bare_m"]) / 2.0 + fp
            obstacles.append(BoxObstacle(col["id"], "column", (cx - hx, cy - hy, 0.0), (cx + hx, cy + hy, z_ceil)))
            xs.extend([cx - hx, cx + hx])
            ys.extend([cy - hy, cy + hy])

        for beam in data.get("beams", []):
            p1, p2 = beam["p1"], beam["p2"]
            hw = float(beam["width_m"]) / 2.0
            bos = float(beam["bos_m"])
            bmin = (min(p1[0], p2[0]) - hw, min(p1[1], p2[1]) - hw, bos)
            bmax = (max(p1[0], p2[0]) + hw, max(p1[1], p2[1]) + hw, z_ceil)
            obstacles.append(BoxObstacle(beam["id"], "beam", bmin, bmax))
            xs.extend([bmin[0], bmax[0]])
            ys.extend([bmin[1], bmax[1]])

        for zone in data.get("nec_no_water_zones", []):
            obstacles.append(BoxObstacle(zone["id"], "nec_no_water", tuple(zone["bmin"]), tuple(zone["bmax"])))

        for rt in data.get("routes", []):
            for key in ("start_m", "end_m"):
                if key in rt:
                    xs.append(float(rt[key][0]))
                    ys.append(float(rt[key][1]))

        pad = 2.0
        bounds = (
            min(xs, default=0.0) - pad,
            max(xs, default=30.0) + pad,
            min(ys, default=0.0) - pad,
            max(ys, default=20.0) + pad,
        )
        return cls(
            obstacles=obstacles, constraints=data["constraints"], beams_raw=data.get("beams", []), bounds_xy=bounds
        )

    def segment_is_clear(
        self,
        p1: Vec3,
        p2: Vec3,
        r_env: float,
        route_type: str,
        route_path: str,
        placed_routes: list[dict[str, Any]],
        tol_m: float = 0.02,
    ) -> bool:
        ab_sep = float(self.constraints.get("ab_min_sep_m", 1.20))
        min_z = float(self.constraints.get("min_clear_z_m", 3.30))
        if min(p1[2], p2[2]) - r_env < min_z - 1e-6:
            return False

        for obs in self.obstacles:
            if obs.kind == "nec_no_water" and route_type != "water":
                continue
            d = seg_to_aabb_exact_3d(p1, p2, obs.bmin, obs.bmax)
            if d < r_env + tol_m:
                return False

        for prev in placed_routes:
            prev_pts = prev["waypoints_m"]
            prev_r = float(prev["r_env_m"])
            is_opposite_2n = (
                route_path in ("A", "B")
                and prev.get("path") in ("A", "B")
                and route_path != prev.get("path")
                and prev.get("type") == route_type
            )
            req_dist = max(r_env + prev_r + tol_m, ab_sep if is_opposite_2n else 0.0)
            for i in range(len(prev_pts) - 1):
                q1, q2 = tuple(prev_pts[i]), tuple(prev_pts[i + 1])
                if seg_to_seg_exact_3d(p1, p2, q1, q2) < req_dist:
                    return False
        return True


def _collinear_simplify(pts: list[Vec3], tol: float = 1e-5) -> list[Vec3]:
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        v1 = _vsub(pts[i], out[-1])
        v2 = _vsub(pts[i + 1], pts[i])
        n1, n2 = _vnorm(v1), _vnorm(v2)
        if n1 <= tol or n2 <= tol:
            continue
        if _vdot(v1, v2) / (n1 * n2) > 1.0 - 1e-7:
            continue
        out.append(pts[i])
    out.append(pts[-1])
    return out


class DiscreteAngleRouter:
    """8-direction (0°/45°/90° planar + vertical Z-layer) A* router respecting fabrication & hydraulic costs."""

    DIRS_2D: ClassVar[tuple[tuple[int, int], ...]] = (
        (1, 0),
        (1, 1),
        (0, 1),
        (-1, 1),
        (-1, 0),
        (-1, -1),
        (0, -1),
        (1, -1),
    )

    def __init__(self, hall: StaggeredHallModel, grid_step_m: float = 0.50) -> None:
        self.hall = hall
        self.step = grid_step_m

    def route_single(
        self,
        route_spec: dict[str, Any],
        placed_routes: list[dict[str, Any]],
        z_layers: list[float],
    ) -> list[Vec3]:
        start: Vec3 = tuple(route_spec["start_m"])
        goal: Vec3 = tuple(route_spec["end_m"])
        r_env = float(route_spec["r_env_m"])
        rtype = route_spec["type"]
        rpath = route_spec.get("path", "COMMON")

        if self.hall.segment_is_clear(start, goal, r_env, rtype, rpath, placed_routes):
            return [start, goal]

        def to_grid(p: Vec3) -> tuple[int, int, int]:
            zi = min(range(len(z_layers)), key=lambda k: abs(z_layers[k] - p[2]))
            return (round(p[0] / self.step), round(p[1] / self.step), zi)

        def to_world(g: tuple[int, int, int]) -> Vec3:
            return (g[0] * self.step, g[1] * self.step, z_layers[g[2]])

        s_node = to_grid(start)
        g_node = to_grid(goal)
        min_x, max_x, min_y, max_y = self.hall.bounds_xy

        pq: list[tuple[float, float, tuple[int, int, int, int]]] = []
        start_state = (s_node[0], s_node[1], s_node[2], -1)
        heapq.heappush(pq, (_vnorm(_vsub(start, goal)), 0.0, start_state))
        best_g: dict[tuple[int, int, int, int], float] = {start_state: 0.0}
        parent: dict[tuple[int, int, int, int], tuple[int, int, int, int]] = {}

        while pq:
            _, g_cost, state = heapq.heappop(pq)
            gx, gy, gz, h_idx = state
            if (gx, gy, gz) == g_node:
                chain: list[Vec3] = []
                curr = state
                while curr in parent:
                    chain.append(to_world((curr[0], curr[1], curr[2])))
                    curr = parent[curr]
                chain.append(start)
                chain.reverse()
                chain[-1] = goal
                return _collinear_simplify(chain)

            if g_cost > best_g.get(state, float("inf")) + 1e-9:
                continue

            p_curr = to_world((gx, gy, gz))
            for new_h, (dx, dy) in enumerate(self.DIRS_2D):
                if h_idx != -1:
                    diff = abs(new_h - h_idx)
                    diff = min(diff, 8 - diff)
                    if diff > 2:
                        continue
                    turn_penalty = 0.0 if diff == 0 else (0.35 if diff == 1 else 1.40)
                else:
                    turn_penalty = 0.0

                nx, ny = gx + dx, gy + dy
                p_next = to_world((nx, ny, gz))
                if not (min_x <= p_next[0] <= max_x and min_y <= p_next[1] <= max_y):
                    continue
                if not self.hall.segment_is_clear(p_curr, p_next, r_env, rtype, rpath, placed_routes):
                    continue

                step_cost = _vnorm(_vsub(p_next, p_curr)) + turn_penalty
                n_state = (nx, ny, gz, new_h)
                ng = g_cost + step_cost
                if ng < best_g.get(n_state, float("inf")):
                    best_g[n_state] = ng
                    parent[n_state] = state
                    heur = _vnorm(_vsub(p_next, goal))
                    heapq.heappush(pq, (ng + heur, ng, n_state))

            for dz in (-1, 1):
                nz = gz + dz
                if 0 <= nz < len(z_layers):
                    p_next = to_world((gx, gy, nz))
                    if self.hall.segment_is_clear(p_curr, p_next, r_env, rtype, rpath, placed_routes):
                        n_state = (gx, gy, nz, h_idx)
                        ng = g_cost + abs(z_layers[nz] - z_layers[gz]) + 1.80
                        if ng < best_g.get(n_state, float("inf")):
                            best_g[n_state] = ng
                            parent[n_state] = state
                            heapq.heappush(pq, (ng + _vnorm(_vsub(p_next, goal)), ng, n_state))

        raise RuntimeError(f"No collision-free discrete route found for {route_spec['id']}")


def detect_trapeze_supports(
    waypoints: list[Vec3], beams_raw: list[dict[str, Any]], max_unsupported_span_m: float = 3.0
) -> list[dict[str, Any]]:
    """Identify offset spans lacking overhead beam support and generate supplemental trapeze steel locations."""
    supports: list[dict[str, Any]] = []
    for i in range(len(waypoints) - 1):
        p1, p2 = waypoints[i], waypoints[i + 1]
        seg_len = _vnorm(_vsub(p2, p1))
        n_pts = max(1, math.ceil(seg_len / max_unsupported_span_m))
        for k in range(1, n_pts + 1):
            t = k / (n_pts + 1)
            mx = p1[0] + t * (p2[0] - p1[0])
            my = p1[1] + t * (p2[1] - p1[1])
            mz = p1[2] + t * (p2[2] - p1[2])
            min_beam_dist = min(
                (
                    seg_to_seg_exact_3d(
                        (mx, my, 0.0), (mx, my, 0.0), (b["p1"][0], b["p1"][1], 0.0), (b["p2"][0], b["p2"][1], 0.0)
                    )
                    for b in beams_raw
                ),
                default=99.0,
            )
            if min_beam_dist > 0.60:
                supports.append(
                    {
                        "coord_m": [round(mx, 3), round(my, 3), round(mz, 3)],
                        "nearest_beam_offset_m": round(min_beam_dist, 3),
                        "support_type": "Supplemental Steel Trapeze + Seismic Lateral Brace",
                    }
                )
    return supports


def build_t21_execution_plan(
    instruction: str,
    total_timeout_s: float = 21600.0,
) -> tuple[ParsedInstruction, WorkDAG, BudgetManager, BudgetSplit]:
    """Canonical harness entry wiring: parse_instruction + WorkDAG + BudgetManager/BudgetSplit."""
    parsed = parse_instruction(instruction)
    budget = BudgetManager(total_timeout_s=total_timeout_s)
    dag = WorkDAG(
        [
            WorkNode(node_id="N1_PARSE", title="Parse staggered grid & corridor map", phase="PLAN"),
            WorkNode(
                node_id="N2_SOLVE",
                title="Run discrete 0/45/90 3D MEP routing & hydraulics",
                phase="WORK",
                depends_on=["N1_PARSE"],
            ),
            WorkNode(
                node_id="N3_REPORT",
                title="Compile 5-section engineering design report",
                phase="WORK",
                depends_on=["N2_SOLVE"],
            ),
            WorkNode(
                node_id="N4_VERIFY",
                title="Independent 5-gate verification & RequirementMapper",
                phase="VERIFY",
                depends_on=["N2_SOLVE", "N3_REPORT"],
            ),
            WorkNode(
                node_id="N5_FINALIZE",
                title="Finalize deliverables within wrap-up reserve",
                phase="FINALIZE",
                depends_on=["N4_VERIFY"],
            ),
        ]
    )
    return parsed, dag, budget, budget.split


def solve_t21(input_json: Path, output_json: Path) -> dict[str, Any]:
    """End-to-end T21 solver: Tiered priority allocation -> 0°/45°/90° routing -> Hydraulics -> Trapeze."""
    data = json.loads(input_json.read_text(encoding="utf-8"))
    hall = StaggeredHallModel.from_schema(data)
    router = DiscreteAngleRouter(hall, grid_step_m=float(data.get("grid_step_m", 0.50)))
    z_layers = sorted({float(z) for z in data.get("z_layers_m", [3.60, 4.05, 4.45])})

    priority_rank = {"busway": 0, "duct": 1, "water": 2, "branch": 3}
    ordered_routes = sorted(
        data["routes"], key=lambda r: (priority_rank.get(r["type"], 9), r.get("path", "Z"), r["id"])
    )

    placed: list[dict[str, Any]] = []
    for rt in ordered_routes:
        wps = router.route_single(rt, placed, z_layers)
        rec = dict(rt)
        rec["waypoints_m"] = [list(p) for p in wps]
        rec["fabrication_check"] = verify_fabrication_angles(
            wps,
            hall.constraints["busway_allowed_angles_deg"],
            float(hall.constraints["busway_min_seg_m"]) if rt["type"] == "busway" else 0.30,
        )
        if rt["type"] == "water":
            rec["hydraulics"] = calc_hydraulics_dw(wps, float(rt["id_m"]), float(rt["flow_m3_s"]))
        elif rt["type"] == "duct":
            rec["airflow"] = calc_duct_airflow(
                wps, float(rt["width_m"]), float(rt["height_m"]), float(rt["flow_m3_s"]), turning_vanes=True
            )
        rec["trapeze_supports"] = detect_trapeze_supports(wps, hall.beams_raw)
        placed.append(rec)

    out = dict(data)
    out["routes"] = placed
    output_json.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out
