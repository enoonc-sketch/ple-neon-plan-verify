from __future__ import annotations

import math
from dataclasses import dataclass, field

from .mep_verifier import (
    AABB,
    RouteSegment,
    ServiceSpec,
    SprinklerHead,
    SupportHanger,
    Vec3,
    VerificationReport,
    seg_to_aabb_dist_3d,
    verify_mep_solution,
)


@dataclass(frozen=True)
class RackRowSpec:
    row_id: str
    x_start_mm: float
    x_end_mm: float
    y_center_mm: float
    drop_z_mm: float
    service_drop_xs_mm: dict[str, list[float]] = field(default_factory=dict)


@dataclass(frozen=True)
class MepProblemSpec:
    elevations_mm: dict[str, float]  # slab_soffit, governing_beam_bos, min_mep_clear
    services: dict[str, ServiceSpec]
    service_sources: dict[str, Vec3]  # 各服务主管起端接口 (x, y, z)
    rows: list[RackRowSpec]
    crah_ports: dict[str, Vec3]  # CRAH ID -> (x, y, z)
    crah_service_id: str  # 供应 CRAH 的冷冻水服务 ID
    obstacles: list[AABB]
    sprinklers: list[SprinklerHead]
    power_telecom_min_sep_mm: float = 300.0
    extra_verify_tol_mm: float = 25.0


@dataclass(frozen=True)
class ElevationBand:
    service_id: str
    z_trunk_mm: float  # 主干标高（如 Y 向主管）
    z_branch_mm: float  # 支管标高（如 X 向沿机柜排支管）


@dataclass
class MepSolution:
    bands: dict[str, ElevationBand]
    segments: list[RouteSegment]
    supports: list[SupportHanger]
    report_nominal: VerificationReport
    report_strict_25mm: VerificationReport
    horizontal_split_mode: bool = False
    repair_iterations: int = 0


class OrthogonalStratifiedMepSolver:
    """T19 数据驱动三维分层无碰撞 MEP 路由求解器（零硬编码答案）。"""

    TIGHT_HEADROOM_THRESHOLD_MM: float = 1600.0

    def _service_pair_min_center_dist(
        self, a: ServiceSpec, b: ServiceSpec, spec: MepProblemSpec
    ) -> float:
        tol = spec.extra_verify_tol_mm
        env_req = a.radius_env + b.radius_env + tol
        if {a.discipline, b.discipline} == {"power", "telecom"}:
            sep_req = (
                a.radius_phys
                + b.radius_phys
                + spec.power_telecom_min_sep_mm
                + tol
            )
            return max(env_req, sep_req)
        return env_req

    def allocate_elevation_bands(
        self,
        spec: MepProblemSpec,
        force_horizontal_split: bool = False,
    ) -> tuple[dict[str, ElevationBand], bool]:
        """按电上水下 + 净高自适应分配标高：
        - 常规净高（ΔZ >= 1600 mm）：独立垂直叠放（TELECOM > POWER > CHW）；
        - 紧张净高（ΔZ < 1600 mm）：启用 T19 §七水平走廊分流模式，
          POWER 与 TELECOM 共享上层标高，仅靠水平 Y/X 向间距满足强弱电隔离与包络净距，
          CHW 独占下层标高保证电上水下。
        """
        beam_bos = spec.elevations_mm["governing_beam_bos"]
        min_clear = spec.elevations_mm["min_mep_clear"]
        tol = spec.extra_verify_tol_mm
        delta_z = beam_bos - min_clear

        min_sprinkler_z = min(
            (sp.pos[2] for sp in spec.sprinklers), default=beam_bos + 1000.0
        )
        # 顶层最高中心线既不能超过 beam_bos，也优先避开喷淋下 457mm 遮挡带
        upper_cap = beam_bos
        if spec.sprinklers:
            spr_cap = min_sprinkler_z - 457.0 - tol - 5.0
            if spr_cap - min_clear >= 1000.0:
                upper_cap = min(upper_cap, spr_cap)

        order_rank = {
            "telecom": 0,
            "power": 1,
            "duct": 2,
            "water": 3,
            "sprinkler": 4,
        }
        ordered = sorted(
            spec.services.values(),
            key=lambda s: (order_rank.get(s.discipline, 9), s.id),
        )

        # 判断是否需要水平走廊分流（ΔZ < 1600 mm 或强行开启）
        horizontal_split = force_horizontal_split or (
            delta_z < self.TIGHT_HEADROOM_THRESHOLD_MM
        )
        margin_pad = 15.0

        bands: dict[str, ElevationBand] = {}
        if horizontal_split:
            # 水平走廊分流：电气层（telecom + power）共用上层标高，水系统在下层标高
            elec_svcs = [
                s for s in ordered if s.discipline in ("telecom", "power")
            ]
            other_svcs = [
                s for s in ordered if s.discipline not in ("telecom", "power")
            ]

            elec_z = min(
                (beam_bos - s.half_h_env_up - tol - 10.0 for s in elec_svcs),
                default=beam_bos - 200.0 - tol - 10.0,
            )
            for s in elec_svcs:
                # 喷淋顶面限制：seg_top = z + half_h_phys <= min_sprinkler_z - 457 - tol
                if spec.sprinklers:
                    elec_z = min(
                        elec_z,
                        min_sprinkler_z - 457.0 - tol - s.half_h_phys - 10.0,
                    )

            for s in elec_svcs:
                bands[s.id] = ElevationBand(
                    service_id=s.id,
                    z_trunk_mm=elec_z,
                    z_branch_mm=elec_z,
                )

            # 下层水系统：位于电气层之下，满足与全部电气服务的严格包络间距
            cur_z = elec_z
            for s in other_svcs:
                if elec_svcs:
                    req_dz = max(
                        self._service_pair_min_center_dist(e, s, spec)
                        for e in elec_svcs
                    )
                    z_cand = elec_z - req_dz - margin_pad
                else:
                    z_cand = upper_cap - s.half_h_env_up - tol - margin_pad
                min_allowed = min_clear + s.half_h_env_down + tol + 10.0
                z_val = max(z_cand, min_allowed)
                bands[s.id] = ElevationBand(
                    service_id=s.id,
                    z_trunk_mm=z_val,
                    z_branch_mm=z_val,
                )
                cur_z = z_val
            _ = cur_z
            return bands, True

        # 常规净高（ΔZ >= 1600 mm）：按 TELECOM -> POWER -> WATER 自上而下独立垂直分层
        # 每个服务内部主干与支管采用同标高节点切分（消除 T 型三通落差），跨服务严格垂直隔离
        placed: list[tuple[ServiceSpec, float]] = []
        for idx, svc in enumerate(ordered):
            z_top = beam_bos - svc.half_h_env_up - tol - 10.0
            if spec.sprinklers:
                z_top = min(
                    z_top,
                    min_sprinkler_z - 457.0 - tol - svc.half_h_phys - 10.0,
                )
            if idx == 0:
                z_val = z_top
            else:
                z_val = z_top
                for prev_svc, prev_z in placed:
                    req_dz = self._service_pair_min_center_dist(
                        prev_svc, svc, spec
                    )
                    z_val = min(z_val, prev_z - req_dz - margin_pad)

            min_allowed = min_clear + svc.half_h_env_down + tol + 10.0
            if z_val < min_allowed:
                # 净高实际不足以纯垂直叠放，自动回退到水平走廊分流模式
                return self.allocate_elevation_bands(
                    spec, force_horizontal_split=True
                )

            bands[svc.id] = ElevationBand(
                service_id=svc.id,
                z_trunk_mm=z_val,
                z_branch_mm=z_val,
            )
            placed.append((svc, z_val))

        return bands, False

    def _safe_x_corridor(
        self,
        desired_x: float,
        y_min: float,
        y_max: float,
        z: float,
        svc: ServiceSpec,
        obstacles: list[AABB],
        sprinklers: list[SprinklerHead],
        extra_tol: float,
        occupied_xs: list[tuple[float, ServiceSpec]] | None = None,
        spec: MepProblemSpec | None = None,
    ) -> float:
        """搜索最接近 desired_x 且避开 NEC 禁区/柱网/喷淋遮挡/已占走廊的安全 X。"""
        offsets = [0.0]
        for step in range(1, 40):
            delta = step * 150.0
            offsets.extend([delta, -delta])

        for dx in offsets:
            cx = desired_x + dx
            p1, p2 = (cx, y_min, z), (cx, y_max, z)
            ok = True
            for obs in obstacles:
                if obs.kind == "nec_no_water" and svc.discipline not in (
                    "water",
                    "sprinkler",
                ):
                    continue
                d_obs = seg_to_aabb_dist_3d(p1, p2, obs.bmin, obs.bmax)
                if d_obs < (svc.radius_env + extra_tol + 10.0):
                    ok = False
                    break
            if not ok:
                continue
            for sp in sprinklers:
                xy_lim = sp.clear_radius_mm + svc.half_w_phys + extra_tol + 10.0
                if abs(cx - sp.pos[0]) < xy_lim:
                    dz = sp.pos[2] - (z + svc.half_h_phys)
                    if 0.0 <= dz < (sp.clear_below_mm + extra_tol + 10.0):
                        ok = False
                        break
            if not ok:
                continue
            if occupied_xs and spec is not None:
                for ox, osvc in occupied_xs:
                    req = self._service_pair_min_center_dist(svc, osvc, spec)
                    if abs(cx - ox) < req + 15.0:
                        ok = False
                        break
            if ok:
                return cx
        return desired_x

    def _safe_y_corridor(
        self,
        desired_y: float,
        x_min: float,
        x_max: float,
        z: float,
        svc: ServiceSpec,
        obstacles: list[AABB],
        sprinklers: list[SprinklerHead],
        extra_tol: float,
    ) -> float:
        """搜索最接近 desired_y 且避开 NEC 禁区/柱网/喷淋遮挡的安全水平走廊 Y。"""
        offsets = [0.0]
        for step in range(1, 40):
            delta = step * 150.0
            offsets.extend([-delta, delta])

        for dy in offsets:
            cy = desired_y + dy
            p1, p2 = (x_min, cy, z), (x_max, cy, z)
            ok = True
            for obs in obstacles:
                if obs.kind == "nec_no_water" and svc.discipline not in (
                    "water",
                    "sprinkler",
                ):
                    continue
                d_obs = seg_to_aabb_dist_3d(p1, p2, obs.bmin, obs.bmax)
                if d_obs < (svc.radius_env + extra_tol + 10.0):
                    ok = False
                    break
            if not ok:
                continue
            for sp in sprinklers:
                xy_lim = sp.clear_radius_mm + svc.half_w_phys + extra_tol + 10.0
                if abs(cy - sp.pos[1]) < xy_lim:
                    dz = sp.pos[2] - (z + svc.half_h_phys)
                    if 0.0 <= dz < (sp.clear_below_mm + extra_tol + 10.0):
                        ok = False
                        break
            if ok:
                return cy
        return desired_y

    def _generate_supports(
        self,
        segments: list[RouteSegment],
        services: dict[str, ServiceSpec],
        slab_soffit_mm: float,
    ) -> list[SupportHanger]:
        """按规范最大间距为全部水平主干/支管生成支吊架。"""
        supports: list[SupportHanger] = []
        idx = 1
        for seg in segments:
            if seg.role not in ("trunk", "branch"):
                continue
            spec = services[seg.service_id]
            length = seg.length_mm
            if length < 1e-3:
                continue
            count = max(1, math.ceil(length / spec.max_support_span_mm))
            for k in range(count):
                t = (k + 0.5) / count
                pos = (
                    seg.p1[0] + (seg.p2[0] - seg.p1[0]) * t,
                    seg.p1[1] + (seg.p2[1] - seg.p1[1]) * t,
                    seg.p1[2] + (seg.p2[2] - seg.p1[2]) * t,
                )
                supports.append(
                    SupportHanger(
                        support_id=f"SUP-{idx:04d}",
                        service_id=seg.service_id,
                        seg_id=seg.seg_id,
                        pos=pos,
                        rod_top_z=slab_soffit_mm,
                    )
                )
                idx += 1
        return supports

    def solve(
        self, spec: MepProblemSpec, max_repair_iters: int = 6
    ) -> MepSolution:
        """端到端求解 + 真实 Verify -> Repair 外循环（直到 Gate 1 + Gate 2 在 +25mm 严苛公差下通过）。"""
        ordered_ids = sorted(spec.services.keys())
        # 计算任意一对服务间所需最大水平中心距（覆盖强弱电 300mm + R_env + 25mm）
        max_pair_req = 0.0
        svc_list = list(spec.services.values())
        for i in range(len(svc_list)):
            for j in range(i + 1, len(svc_list)):
                max_pair_req = max(
                    max_pair_req,
                    self._service_pair_min_center_dist(
                        svc_list[i], svc_list[j], spec
                    ),
                )
        base_y_step = max(max_pair_req + 40.0, 720.0)

        force_split = False
        y_step = base_y_step
        z_nudge = 0.0
        best_solution: MepSolution | None = None

        for attempt in range(max_repair_iters):
            bands, is_split = self.allocate_elevation_bands(
                spec, force_horizontal_split=force_split
            )
            if z_nudge > 0.0:
                min_clear = spec.elevations_mm["min_mep_clear"]
                tol = spec.extra_verify_tol_mm
                bands = {
                    sid: ElevationBand(
                        sid,
                        max(
                            min_clear
                            + spec.services[sid].half_h_env_down
                            + tol
                            + 5.0,
                            b.z_trunk_mm - z_nudge,
                        ),
                        max(
                            min_clear
                            + spec.services[sid].half_h_env_down
                            + tol
                            + 5.0,
                            b.z_branch_mm - z_nudge,
                        ),
                    )
                    for sid, b in bands.items()
                }

            y_shift_per_svc: dict[str, float] = {}
            for idx, sid in enumerate(ordered_ids):
                y_shift_per_svc[sid] = (idx - (len(ordered_ids) - 1) / 2.0) * y_step

            segments: list[RouteSegment] = []
            seg_counter = 1

            def add_seg(
                sid: str,
                p1: Vec3,
                p2: Vec3,
                role: str,
                row_id: str | None = None,
                target_id: str | None = None,
                _segments: list[RouteSegment] = segments,
            ) -> None:
                nonlocal seg_counter
                if math.dist(p1, p2) < 1.0:
                    return
                _segments.append(
                    RouteSegment(
                        seg_id=f"{sid}-{role[:3].upper()}-{seg_counter:04d}",
                        service_id=sid,
                        p1=p1,
                        p2=p2,
                        role=role,
                        row_id=row_id,
                        target_id=target_id,
                    )
                )
                seg_counter += 1

            def emit_split_y_run(
                sid: str,
                x: float,
                z: float,
                y_stops: list[float],
                role: str = "trunk",
            ) -> None:
                uniq = sorted({round(y, 3) for y in y_stops})
                for k in range(len(uniq) - 1):
                    add_seg(sid, (x, uniq[k], z), (x, uniq[k + 1], z), role=role)

            def emit_split_x_run(
                sid: str,
                y: float,
                z: float,
                x_stops: list[float],
                role: str = "branch",
                row_id: str | None = None,
                target_id: str | None = None,
            ) -> None:
                uniq = sorted({round(x, 3) for x in x_stops})
                for k in range(len(uniq) - 1):
                    add_seg(
                        sid,
                        (uniq[k], y, z),
                        (uniq[k + 1], y, z),
                        role=role,
                        row_id=row_id,
                        target_id=target_id,
                    )

            row_x_min = min((r.x_start_mm for r in spec.rows), default=0.0)
            row_x_max = max((r.x_end_mm for r in spec.rows), default=0.0)
            mid_x = (row_x_min + row_x_max) / 2.0
            all_ys = [r.y_center_mm for r in spec.rows] + [
                p[1] for p in spec.crah_ports.values()
            ]
            y_min_hall = min(all_ys) if all_ys else 0.0
            y_max_hall = max(all_ys) if all_ys else 0.0
            sorted_rows = sorted(spec.rows, key=lambda r: r.y_center_mm)

            # 记录同一标高层的已占主干 X 走廊，避免水平分流模式下不同服务主干重叠
            occupied_trunks_by_z: dict[int, list[tuple[float, ServiceSpec]]] = {}
            trunk_x_by_svc: dict[str, float] = {}

            # 预计算 CRAH 北侧外周联络总管 Y（位于全部机柜排支管与全部 CRAH 之北，绝不穿过起端立管或 NEC 禁区）
            crah_tie_y: float | None = None
            if spec.crah_ports and spec.crah_service_id in spec.services:
                csvc0 = spec.services[spec.crah_service_id]
                cband0 = bands[spec.crah_service_id]
                max_row_y = max(
                    (
                        r.y_center_mm + y_shift_per_svc[spec.crah_service_id]
                        for r in sorted_rows
                    ),
                    default=y_max_hall,
                )
                max_crah_y = max(pt[1] for pt in spec.crah_ports.values())
                min_clear_y = (
                    2.0 * csvc0.radius_env + spec.extra_verify_tol_mm + 120.0
                )
                desired_tie_y = max(max_row_y, max_crah_y) + min_clear_y
                crah_tie_y = self._safe_y_corridor(
                    desired_y=desired_tie_y,
                    x_min=min(
                        [
                            spec.service_sources[spec.crah_service_id][0],
                            *(pt[0] for pt in spec.crah_ports.values()),
                        ]
                    ),
                    x_max=max(
                        [
                            spec.service_sources[spec.crah_service_id][0],
                            *(pt[0] for pt in spec.crah_ports.values()),
                        ]
                    ),
                    z=cband0.z_trunk_mm,
                    svc=csvc0,
                    obstacles=spec.obstacles,
                    sprinklers=spec.sprinklers,
                    extra_tol=spec.extra_verify_tol_mm,
                )

            # 1. 每个服务：起端立管 -> 节点切分纵向主干 -> 节点切分横向排支管 -> 机柜垂直落差
            for sid in ordered_ids:
                svc = spec.services[sid]
                src = spec.service_sources[sid]
                band = bands[sid]
                z_key = round(band.z_trunk_mm / 50.0)
                occ = occupied_trunks_by_z.setdefault(z_key, [])

                row_branch_ys = [
                    r.y_center_mm + y_shift_per_svc[sid] for r in sorted_rows
                ]
                y_lo = min([src[1], *row_branch_ys], default=y_min_hall)
                y_hi = max(
                    [
                        src[1],
                        *row_branch_ys,
                        *(
                            [crah_tie_y]
                            if (crah_tie_y is not None and sid == spec.crah_service_id)
                            else []
                        ),
                    ],
                    default=y_max_hall,
                )

                trunk_x = self._safe_x_corridor(
                    desired_x=src[0],
                    y_min=y_lo,
                    y_max=y_hi,
                    z=band.z_trunk_mm,
                    svc=svc,
                    obstacles=spec.obstacles,
                    sprinklers=spec.sprinklers,
                    extra_tol=spec.extra_verify_tol_mm,
                    occupied_xs=occ,
                    spec=spec,
                )
                occ.append((trunk_x, svc))
                trunk_x_by_svc[sid] = trunk_x

                # 起端立管与接入主干段（均在各自节点处切分）
                p_riser_top = (src[0], src[1], band.z_trunk_mm)
                add_seg(sid, src, p_riser_top, role="riser")
                if abs(trunk_x - src[0]) >= 1.0:
                    add_seg(
                        sid,
                        p_riser_top,
                        (trunk_x, src[1], band.z_trunk_mm),
                        role="trunk",
                    )

                # 纵向主干在所有支管接点与起端 Y（及 CRAH 外周联络管 Y）处显式切分，确保 T 型节点共端点零自碰
                trunk_y_stops = [src[1], *row_branch_ys]
                if crah_tie_y is not None and sid == spec.crah_service_id:
                    trunk_y_stops.append(crah_tie_y)
                emit_split_y_run(
                    sid=sid,
                    x=trunk_x,
                    z=band.z_trunk_mm,
                    y_stops=trunk_y_stops,
                    role="trunk",
                )

                # 各排横向支管在主干接点与全部机柜落差 X 处显式切分
                for row, branch_y in zip(sorted_rows, row_branch_ys, strict=True):
                    drop_xs = row.service_drop_xs_mm.get(sid) or [
                        (row.x_start_mm + row.x_end_mm) / 2.0
                    ]
                    x_stops = [trunk_x, row.x_start_mm, row.x_end_mm, *drop_xs]
                    emit_split_x_run(
                        sid=sid,
                        y=branch_y,
                        z=band.z_branch_mm,
                        x_stops=x_stops,
                        role="branch",
                        row_id=row.row_id,
                    )
                    for dx in drop_xs:
                        add_seg(
                            sid,
                            (dx, branch_y, band.z_branch_mm),
                            (dx, branch_y, row.drop_z_mm),
                            role="drop",
                            row_id=row.row_id,
                        )

            # 2. CRAH 外周双侧主干（西廊 + 东廊）+ 南侧外周联络总管（绝不横穿机柜排）
            if spec.crah_ports and spec.crah_service_id in spec.services:
                csid = spec.crah_service_id
                csvc = spec.services[csid]
                cband = bands[csid]
                c_trunk_x = trunk_x_by_svc[csid]
                c_z = cband.z_trunk_mm
                min_self_sep = 2.0 * csvc.radius_env + spec.extra_verify_tol_mm + 40.0

                west_crahs = sorted(
                    [
                        (cid, pt)
                        for cid, pt in spec.crah_ports.items()
                        if pt[0] <= mid_x
                    ],
                    key=lambda kv: kv[1][1],
                )
                east_crahs = sorted(
                    [
                        (cid, pt)
                        for cid, pt in spec.crah_ports.items()
                        if pt[0] > mid_x
                    ],
                    key=lambda kv: kv[1][1],
                )

                assert crah_tie_y is not None
                tie_y = crah_tie_y

                # 计算西廊与东廊 CRAH 纵向集管 X（与机柜排 CHW 主干保持 >= 2*R_env + tol 安全间距）
                tie_x_stops: list[float] = [c_trunk_x]
                header_plans: list[tuple[float, list[tuple[str, Vec3]]]] = []

                if west_crahs:
                    west_desired_x = min(pt[0] for _, pt in west_crahs)
                    if abs(west_desired_x - c_trunk_x) < min_self_sep:
                        west_desired_x = c_trunk_x - min_self_sep
                    west_y_lo = min(tie_y, *(pt[1] for _, pt in west_crahs))
                    west_y_hi = max(tie_y, *(pt[1] for _, pt in west_crahs))
                    west_x = self._safe_x_corridor(
                        desired_x=west_desired_x,
                        y_min=west_y_lo,
                        y_max=west_y_hi,
                        z=c_z,
                        svc=csvc,
                        obstacles=spec.obstacles,
                        sprinklers=spec.sprinklers,
                        extra_tol=spec.extra_verify_tol_mm,
                    )
                    # 确保西廊与 CHW 主干间不触发同服务自碰
                    if abs(west_x - c_trunk_x) < min_self_sep:
                        west_x = c_trunk_x - min_self_sep
                    tie_x_stops.append(west_x)
                    header_plans.append((west_x, west_crahs))

                if east_crahs:
                    east_desired_x = max(pt[0] for _, pt in east_crahs)
                    east_y_lo = min(tie_y, *(pt[1] for _, pt in east_crahs))
                    east_y_hi = max(tie_y, *(pt[1] for _, pt in east_crahs))
                    east_x = self._safe_x_corridor(
                        desired_x=east_desired_x,
                        y_min=east_y_lo,
                        y_max=east_y_hi,
                        z=c_z,
                        svc=csvc,
                        obstacles=spec.obstacles,
                        sprinklers=spec.sprinklers,
                        extra_tol=spec.extra_verify_tol_mm,
                    )
                    if abs(east_x - row_x_max) < min_self_sep:
                        east_x = row_x_max + min_self_sep
                    tie_x_stops.append(east_x)
                    header_plans.append((east_x, east_crahs))



                # 南侧外周联络管在所有接点处切分（共端点零自碰）
                emit_split_x_run(
                    sid=csid,
                    y=tie_y,
                    z=c_z,
                    x_stops=tie_x_stops,
                    role="trunk",
                )

                # 西/东两侧 CRAH 外周纵向集管 + 短水平接管 + 精确端口垂直落差
                for hx, group in header_plans:
                    y_stops = [tie_y, *(pt[1] for _, pt in group)]
                    emit_split_y_run(
                        sid=csid,
                        x=hx,
                        z=c_z,
                        y_stops=y_stops,
                        role="trunk",
                    )
                    for cid, port in group:
                        p_tap = (hx, port[1], c_z)
                        p_over = (port[0], port[1], c_z)
                        if math.dist(p_tap, p_over) >= 1.0:
                            add_seg(
                                csid, p_tap, p_over, role="branch", target_id=cid
                            )
                        add_seg(csid, p_over, port, role="drop", target_id=cid)

            supports = self._generate_supports(
                segments, spec.services, spec.elevations_mm["slab_soffit"]
            )
            req_rows = [r.row_id for r in spec.rows]

            rep_nom = verify_mep_solution(
                segments=segments,
                supports=supports,
                services=spec.services,
                elevations_mm=spec.elevations_mm,
                obstacles=spec.obstacles,
                sprinklers=spec.sprinklers,
                required_rows=req_rows,
                crah_ports=spec.crah_ports,
                power_telecom_min_sep_mm=spec.power_telecom_min_sep_mm,
                extra_tol_mm=0.0,
            )
            rep_strict = verify_mep_solution(
                segments=segments,
                supports=supports,
                services=spec.services,
                elevations_mm=spec.elevations_mm,
                obstacles=spec.obstacles,
                sprinklers=spec.sprinklers,
                required_rows=req_rows,
                crah_ports=spec.crah_ports,
                power_telecom_min_sep_mm=spec.power_telecom_min_sep_mm,
                extra_tol_mm=spec.extra_verify_tol_mm,
            )

            best_solution = MepSolution(
                bands=bands,
                segments=segments,
                supports=supports,
                report_nominal=rep_nom,
                report_strict_25mm=rep_strict,
                horizontal_split_mode=is_split,
                repair_iterations=attempt,
            )
            if rep_strict.gate1_geometry_pass and rep_strict.gate2_coverage_pass:
                return best_solution

            # Verify -> Repair 针对性修复策略
            v = rep_strict.violation_counts
            if v.get("clear_height", 0) > 0 or v.get("ERR_CLASH", 0) > 0:
                if not is_split:
                    force_split = True
                else:
                    y_step *= 1.15
            if v.get("power_telecom_separation", 0) > 0:
                y_step *= 1.20
            if v.get("sprinkler_obstruction_offset", 0) > 0:
                z_nudge += 100.0

        assert best_solution is not None
        return best_solution


def solve_mep_routing(spec: MepProblemSpec, max_repair_iters: int = 6) -> MepSolution:
    """Module-level entrypoint for the solver registry (P3-D3).

    The registry resolves entrypoints by dotted getattr and cannot inject
    ``self`` for instance methods; this wrapper constructs the stateless
    solver and delegates. Route-length optimization is out of scope here.
    """
    return OrthogonalStratifiedMepSolver().solve(spec, max_repair_iters)
