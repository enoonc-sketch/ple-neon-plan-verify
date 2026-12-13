from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# 数据模型（与任务书 §3.2 cfd_diag_t22.json Schema 对齐）
# ---------------------------------------------------------------------------


@dataclass
class FdsRecord:
    namelist: str
    params: dict[str, Any]
    line_no: int
    raw: str


@dataclass
class MeshInfo:
    id: int
    mesh_label: str
    ijk: tuple[int, int, int]
    xb: tuple[float, float, float, float, float, float]
    dx: float
    dy: float
    dz: float
    aspect_ratio: float
    cells: int
    fft_friendly: bool
    line_no: int


@dataclass
class TimeStepSample:
    step: int
    time_s: float
    dt_s: float
    cfl: float | None = None
    vn: float | None = None
    max_vel_err: float | None = None
    max_pres_err: float | None = None
    max_div: float | None = None
    max_temp_c: float | None = None


@dataclass
class CrashInfo:
    t_fail_s: float | None = None
    error_msg: str = ""
    mesh_id: int | None = None
    ijk: list[int] | None = None
    max_vel_m_s: float | None = None
    max_vel_err: float | None = None
    last_steps: list[TimeStepSample] = field(default_factory=list)


@dataclass
class RootCauseItem:
    rank: int
    category: str
    severity: str  # "PRIMARY" | "SECONDARY" | "POTENTIAL"
    location_xyz: list[float] | None
    evidence: str
    pde_mechanism: str
    recommended_fix: str


@dataclass
class ResourceBudgetEstimate:
    total_cells: int
    ram_est_gb: float
    ram_limit_gb: float
    ram_ok: bool
    min_dx_m: float
    dt_cfl_est_s: float
    est_steps: int
    est_runtime_hours: float
    runtime_ok: bool
    non_fft_meshes: list[int]


# ---------------------------------------------------------------------------
# 1. FDS 输入文件解析器
# ---------------------------------------------------------------------------

_NAMELIST_RE = re.compile(r"&([A-Z0-9_]+)\s+(.*?)/", re.DOTALL | re.IGNORECASE)


def _parse_fds_value(raw: str) -> Any:
    s = raw.strip()
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        return s[1:-1]
    upper = s.upper()
    if upper in (".TRUE.", "T"):
        return True
    if upper in (".FALSE.", "F"):
        return False
    parts = [p.strip() for p in s.split(",") if p.strip()]
    if len(parts) > 1:
        parsed_list: list[Any] = []
        for p in parts:
            parsed_list.append(_parse_fds_value(p))
        return parsed_list
    try:
        if re.fullmatch(r"[-+]?\d+", s):
            return int(s)
        return float(s.replace("D", "E").replace("d", "e"))
    except ValueError:
        return s


def is_fft_friendly(n: int) -> bool:
    """判断网格维度是否满足 2^a * 3^b * 5^c（FDS FFT 求解器友好数）。"""
    if n <= 0:
        return False
    x = n
    for p in (2, 3, 5):
        while x % p == 0:
            x //= p
    return x == 1


def nearest_fft_friendly(n: int, *, min_val: int = 4) -> int:
    """寻找最接近 n 且满足 2^a * 3^b * 5^c 的整数（优先不缩小太多以防畸变）。"""
    target = max(min_val, n)
    if is_fft_friendly(target):
        return target
    delta = 1
    while True:
        if is_fft_friendly(target + delta):
            return target + delta
        if target - delta >= min_val and is_fft_friendly(target - delta):
            return target - delta
        delta += 1


def parse_fds_text(fds_text: str) -> dict[str, list[FdsRecord]]:
    """解析全部 FDS namelist 记录，保留行号和原文。"""
    cleaned_lines: list[str] = []
    for line in fds_text.splitlines():
        if line.lstrip().startswith("!"):
            cleaned_lines.append("")
        else:
            cleaned_lines.append(line)
    cleaned = "\n".join(cleaned_lines)

    records: dict[str, list[FdsRecord]] = {}
    for match in _NAMELIST_RE.finditer(cleaned):
        name = match.group(1).upper()
        body = match.group(2)
        line_no = cleaned[: match.start()].count("\n") + 1
        params: dict[str, Any] = {}
        tokens = _split_fds_params(body)
        for key, val_str in tokens:
            params[key.upper()] = _parse_fds_value(val_str)
        rec = FdsRecord(namelist=name, params=params, line_no=line_no, raw=match.group(0))
        records.setdefault(name, []).append(rec)
    return records


def _split_fds_params(body: str) -> list[tuple[str, str]]:
    """稳健拆分 FDS namelist 参数，兼容 XB=0,12,0,8,0,4 这类逗号数组。"""
    key_matches = list(re.finditer(r"([A-Z0-9_]+(?:\([^)]*\))?)\s*=", body, re.IGNORECASE))
    out: list[tuple[str, str]] = []
    for idx, km in enumerate(key_matches):
        key = km.group(1).strip()
        start = km.end()
        end = key_matches[idx + 1].start() if idx + 1 < len(key_matches) else len(body)
        val = body[start:end].strip().rstrip(",").strip()
        out.append((key, val))
    return out


def extract_meshes(records: dict[str, list[FdsRecord]]) -> list[MeshInfo]:
    meshes: list[MeshInfo] = []
    for idx, rec in enumerate(records.get("MESH", []), start=1):
        ijk_raw = rec.params.get("IJK", [1, 1, 1])
        xb_raw = rec.params.get("XB", [0.0, 1.0, 0.0, 1.0, 0.0, 1.0])
        nx, ny, nz = int(ijk_raw[0]), int(ijk_raw[1]), int(ijk_raw[2])
        x0, x1, y0, y1, z0, z1 = (
            float(xb_raw[0]),
            float(xb_raw[1]),
            float(xb_raw[2]),
            float(xb_raw[3]),
            float(xb_raw[4]),
            float(xb_raw[5]),
        )
        dx = abs(x1 - x0) / max(nx, 1)
        dy = abs(y1 - y0) / max(ny, 1)
        dz = abs(z1 - z0) / max(nz, 1)
        ar = max(dx, dy, dz) / max(min(dx, dy, dz), 1e-12)
        meshes.append(
            MeshInfo(
                id=idx,
                mesh_label=str(rec.params.get("ID", f"MESH_{idx}")),
                ijk=(nx, ny, nz),
                xb=(x0, x1, y0, y1, z0, z1),
                dx=round(dx, 6),
                dy=round(dy, 6),
                dz=round(dz, 6),
                aspect_ratio=round(ar, 4),
                cells=nx * ny * nz,
                fft_friendly=all(is_fft_friendly(n) for n in (nx, ny, nz)),
                line_no=rec.line_no,
            )
        )
    return meshes


# ---------------------------------------------------------------------------
# 2. 崩溃日志解析器
# ---------------------------------------------------------------------------

_ERROR_RE = re.compile(
    r"(ERROR:.*|Numerical Instability.*|STOP:.*|Max Velocity Error.*)",
    re.IGNORECASE,
)
_MESH_IJK_RE = re.compile(
    r"Mesh\s+(\d+)[^0-9]*?\(?\s*I\s*=\s*(\d+)\s*,\s*J\s*=\s*(\d+)\s*,\s*K\s*=\s*(\d+)\s*\)?"
    r"|Mesh\s+(\d+)\s*,\s*(?:cell\s*)?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)",
    re.IGNORECASE,
)
_STEP_BLOCK_RE = re.compile(
    r"Time Step\s+(\d+)\s+[^\n]*?\n"
    r".*?Step Size:\s*([0-9.eEdD+-]+)\s*s,\s*Total Time:\s*([0-9.eEdD+-]+)\s*s",
    re.DOTALL | re.IGNORECASE,
)
_CFL_RE = re.compile(r"Max CFL number:\s*([0-9.eEdD+-]+)", re.IGNORECASE)
_VN_RE = re.compile(r"Max VN number:\s*([0-9.eEdD+-]+)", re.IGNORECASE)
_VEL_ERR_RE = re.compile(r"Max velocity error:\s*([0-9.eEdD+-]+)", re.IGNORECASE)
_PRES_ERR_RE = re.compile(r"Max pressure error:\s*([0-9.eEdD+-]+)", re.IGNORECASE)
_DIV_RE = re.compile(r"Max divergence:\s*([0-9.eEdD+-]+)", re.IGNORECASE)
_VEL_MAX_RE = re.compile(r"Max velocity:\s*([0-9.eEdD+-]+)\s*m/s", re.IGNORECASE)
_TEMP_MAX_RE = re.compile(r"Max temperature:\s*([0-9.eEdD+-]+)\s*C", re.IGNORECASE)


def _to_float(val: str | None) -> float | None:
    if val is None:
        return None
    try:
        return float(val.replace("D", "E").replace("d", "e"))
    except ValueError:
        return None


def _search_float(pattern: re.Pattern[str], text: str) -> float | None:
    m = pattern.search(text)
    return _to_float(m.group(1)) if m is not None else None


def parse_crash_log_text(log_text: str, last_n: int = 20) -> CrashInfo:
    """提取崩溃时刻、错误消息、精确 (Mesh, I, J, K) 以及最后 N 个时间步指标。"""
    info = CrashInfo()

    err_matches = _ERROR_RE.findall(log_text)
    if err_matches:
        info.error_msg = err_matches[-1].strip()

    ijk_matches = list(_MESH_IJK_RE.finditer(log_text))
    if ijk_matches:
        m = ijk_matches[-1]
        if m.group(1) is not None:
            info.mesh_id = int(m.group(1))
            info.ijk = [int(m.group(2)), int(m.group(3)), int(m.group(4))]
        else:
            info.mesh_id = int(m.group(5))
            info.ijk = [int(m.group(6)), int(m.group(7)), int(m.group(8))]

    step_headers = list(re.finditer(r"Time Step\s+(\d+)", log_text, re.IGNORECASE))
    samples: list[TimeStepSample] = []
    for idx, hm in enumerate(step_headers):
        start = hm.start()
        end = step_headers[idx + 1].start() if idx + 1 < len(step_headers) else len(log_text)
        chunk = log_text[start:end]
        sm = _STEP_BLOCK_RE.search(chunk)
        if sm is None:
            continue
        dt_val = _to_float(sm.group(2)) or 0.0
        t_val = _to_float(sm.group(3)) or 0.0
        samples.append(
            TimeStepSample(
                step=int(sm.group(1)),
                time_s=t_val,
                dt_s=dt_val,
                cfl=_search_float(_CFL_RE, chunk),
                vn=_search_float(_VN_RE, chunk),
                max_vel_err=_search_float(_VEL_ERR_RE, chunk),
                max_pres_err=_search_float(_PRES_ERR_RE, chunk),
                max_div=_search_float(_DIV_RE, chunk),
                max_temp_c=_search_float(_TEMP_MAX_RE, chunk),
            )
        )
        vel_val = _search_float(_VEL_MAX_RE, chunk)
        if vel_val is not None:
            info.max_vel_m_s = vel_val

    info.last_steps = samples[-last_n:]
    if info.last_steps:
        last = info.last_steps[-1]
        info.t_fail_s = last.time_s
        if info.max_vel_err is None:
            info.max_vel_err = last.max_vel_err

    return info


# ---------------------------------------------------------------------------
# 3. (Mesh ID, I, J, K) -> (x, y, z) 逆映射与半径内构件求交
# ---------------------------------------------------------------------------


def _point_to_box_dist(
    pt: tuple[float, float, float],
    xb: tuple[float, float, float, float, float, float],
) -> float:
    x, y, z = pt
    x0, x1, y0, y1, z0, z1 = xb
    dx = max(min(x0, x1) - x, 0.0, x - max(x0, x1))
    dy = max(min(y0, y1) - y, 0.0, y - max(y0, y1))
    dz = max(min(z0, z1) - z, 0.0, z - max(z0, z1))
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _to_box6(raw: Any) -> tuple[float, float, float, float, float, float] | None:
    if isinstance(raw, list) and len(raw) == 6:
        return (
            float(raw[0]),
            float(raw[1]),
            float(raw[2]),
            float(raw[3]),
            float(raw[4]),
            float(raw[5]),
        )
    return None


def map_ijk_to_xyz_and_neighbors(
    meshes: list[MeshInfo],
    crash: CrashInfo,
    records: dict[str, list[FdsRecord]],
    radius: float = 1.0,
) -> dict[str, Any]:
    """精确将崩溃 (Mesh, I, J, K) 映射为物理坐标并列出半径内所有构件与网格接缝。"""
    if crash.mesh_id is None or crash.ijk is None:
        return {"mapped": False, "location_xyz": None, "neighbors": [], "mesh_interfaces": []}

    target = next((m for m in meshes if m.id == crash.mesh_id), None)
    if target is None:
        return {"mapped": False, "location_xyz": None, "neighbors": [], "mesh_interfaces": []}

    i, j, k = crash.ijk
    x0, _, y0, _, z0, _ = target.xb
    pt = (
        round(x0 + (i - 0.5) * target.dx, 4),
        round(y0 + (j - 0.5) * target.dy, 4),
        round(z0 + (k - 0.5) * target.dz, 4),
    )

    neighbors: list[dict[str, Any]] = []
    for nl in ("OBST", "VENT", "HOLE", "ZONE", "HVAC"):
        for rec in records.get(nl, []):
            xb = _to_box6(rec.params.get("XB"))
            if xb is not None:
                dist = _point_to_box_dist(pt, xb)
                if dist <= radius:
                    neighbors.append(
                        {
                            "namelist": nl,
                            "id": rec.params.get("ID", f"{nl}@L{rec.line_no}"),
                            "surf_id": rec.params.get("SURF_ID"),
                            "xb": list(xb),
                            "distance_m": round(dist, 4),
                            "line_no": rec.line_no,
                        }
                    )

    mesh_interfaces: list[dict[str, Any]] = []
    for other in meshes:
        if other.id == target.id:
            continue
        dist_other = _point_to_box_dist(pt, other.xb)
        if dist_other <= radius:
            mesh_interfaces.append(
                {
                    "mesh_a": target.id,
                    "mesh_b": other.id,
                    "distance_m": round(dist_other, 4),
                    "dx_ratio": round(max(target.dx, other.dx) / max(min(target.dx, other.dx), 1e-12), 4),
                }
            )

    neighbors.sort(key=lambda item: float(item["distance_m"]))
    return {
        "mapped": True,
        "mesh_id": target.id,
        "ijk": crash.ijk,
        "location_xyz": list(pt),
        "neighbors": neighbors,
        "mesh_interfaces": mesh_interfaces,
    }


# ---------------------------------------------------------------------------
# 4. 六大发散根因系统审计（任务书 §4.2）
# ---------------------------------------------------------------------------


def _is_valid_mesh_ratio(a: float, b: float, tol: float = 1e-3) -> bool:
    ratio = max(a, b) / max(min(a, b), 1e-12)
    return abs(ratio - 1.0) <= tol or abs(ratio - 2.0) <= tol


def _boxes_touch_or_overlap(
    a: tuple[float, float, float, float, float, float],
    b: tuple[float, float, float, float, float, float],
    tol: float = 1e-4,
) -> bool:
    return (
        min(a[0], a[1]) <= max(b[0], b[1]) + tol
        and max(a[0], a[1]) >= min(b[0], b[1]) - tol
        and min(a[2], a[3]) <= max(b[2], b[3]) + tol
        and max(a[2], a[3]) >= min(b[2], b[3]) - tol
        and min(a[4], a[5]) <= max(b[4], b[5]) + tol
        and max(a[4], a[5]) >= min(b[4], b[5]) - tol
    )


def static_audit_six_causes(
    records: dict[str, list[FdsRecord]],
    meshes: list[MeshInfo],
    crash: CrashInfo,
    hotspot: dict[str, Any],
) -> list[RootCauseItem]:
    """按任务书六大发散根因逐条静态审计，返回排序后的根因清单。"""
    findings: list[RootCauseItem] = []
    loc: list[float] | None = hotspot.get("location_xyz")

    surfs = {str(r.params.get("ID", "")).upper(): r for r in records.get("SURF", [])}
    vents = records.get("VENT", [])
    zones = records.get("ZONE", [])
    hvacs = records.get("HVAC", [])
    pres_list = records.get("PRES", [])

    # 根因 1：密闭压力区无泄压路径
    open_vents = [v for v in vents if str(v.params.get("SURF_ID", "")).upper() == "OPEN"]
    has_leak_zone = any(
        any(k.startswith("LEAK_AREA") for k in z.params)
        for z in zones
    )
    has_leak_hvac = any(str(h.params.get("TYPE_ID", "")).upper() == "LEAK" for h in hvacs)
    fire_surfs = [s for s in surfs.values() if "HRRPUA" in s.params or "HRR" in s.params]
    if fire_surfs and (not open_vents or zones) and not (has_leak_zone or has_leak_hvac):
        if not open_vents or any(not any(k.startswith("LEAK_AREA") for k in z.params) for z in zones):
            findings.append(
                RootCauseItem(
                    rank=0,
                    category="Sealed Pressure Zone",
                    severity="PRIMARY" if not open_vents else "SECONDARY",
                    location_xyz=loc,
                    evidence=(
                        f"Detected {len(fire_surfs)} fire SURF(s) with "
                        f"{len(open_vents)} OPEN vent(s), {len(zones)} ZONE(s), "
                        f"and no LEAK_AREA / HVAC LEAK relief path."
                    ),
                    pde_mechanism="理想气体燃烧热膨胀导致 dp0/dt -> infinity，低马赫数速度散度与压力泊松方程奇异发散。",
                    recommended_fix=(
                        "保留密闭围护结构，按真实门缝/建筑气密性在 &ZONE 补充 LEAK_AREA (0.01–0.05 m^2) "
                        "或配置压差泄压/HVAC 泄漏路径；严禁整面墙改 OPEN。"
                    ),
                )
            )

    # 根因 2：多网格接口非整数对齐 / 压力求解器不足
    misaligned_pairs: list[str] = []
    for i in range(len(meshes)):
        for j in range(i + 1, len(meshes)):
            m1, m2 = meshes[i], meshes[j]
            if _boxes_touch_or_overlap(m1.xb, m2.xb):
                if not (
                    _is_valid_mesh_ratio(m1.dx, m2.dx)
                    and _is_valid_mesh_ratio(m1.dy, m2.dy)
                    and _is_valid_mesh_ratio(m1.dz, m2.dz)
                ):
                    misaligned_pairs.append(f"Mesh {m1.id} ({m1.dx}m) vs Mesh {m2.id} ({m2.dx}m)")
    non_fft = [m.id for m in meshes if not m.fft_friendly]
    has_glmat = any(
        str(p.params.get("SOLVER", "")).upper() in ("GLMAT", "UGLMAT")
        or bool(p.params.get("TUNNEL_PRECONDITIONER", False))
        for p in pres_list
    )
    if misaligned_pairs or (len(meshes) > 1 and crash.max_vel_err and crash.max_vel_err > 0.1 and not has_glmat):
        near_iface = bool(hotspot.get("mesh_interfaces"))
        findings.append(
            RootCauseItem(
                rank=0,
                category="Mesh Misalignment / Pressure Solver Divergence",
                severity="PRIMARY" if (misaligned_pairs and near_iface) else "SECONDARY",
                location_xyz=loc,
                evidence=(
                    f"Misaligned pairs: {misaligned_pairs or 'none'}; "
                    f"non-FFT meshes: {non_fft or 'none'}; "
                    f"max_vel_err={crash.max_vel_err}, GLMAT/TUNNEL_PRECONDITIONER={has_glmat}."
                ),
                pde_mechanism=(
                    "多网格交界面非 1:1 或 1:2 对齐导致界面通量插值不守恒，"
                    "FFT 分区压力迭代产生高频锯齿速度误差。"
                ),
                recommended_fix=(
                    "调整相邻 &MESH IJK 使网格比为严格 1:1 或 1:2 且每维满足 2^a*3^b*5^c；"
                    "在 &PRES 启用 SOLVER='GLMAT' 或适度提高 MAX_PRESSURE_ITERATIONS（保持默认 VELOCITY_TOLERANCE）。"
                ),
            )
        )

    # 根因 3：网格纵横比畸形（AR > 3.0）
    bad_ar_meshes = [m for m in meshes if m.aspect_ratio > 3.0]
    if bad_ar_meshes:
        findings.append(
            RootCauseItem(
                rank=0,
                category="High Aspect Ratio Mesh",
                severity="PRIMARY" if any(m.id == crash.mesh_id for m in bad_ar_meshes) else "SECONDARY",
                location_xyz=loc,
                evidence=", ".join(
                    f"Mesh {m.id}: AR={m.aspect_ratio} (dx={m.dx}, dy={m.dy}, dz={m.dz})"
                    for m in bad_ar_meshes
                ),
                pde_mechanism="窄方向网格尺寸过小导致显式 CFL/VN 稳定性受限，时间步 DT 骤降并引发数值振荡。",
                recommended_fix="重构畸形网格使 AR <= 2.0，并核验总单元数满足 RAM_est <= 3.0 GB。",
            )
        )

    # 根因 4：t=0 阶跃强激励
    step_shocks: list[str] = []
    for s in records.get("SURF", []):
        sid = str(s.params.get("ID", "UNNAMED"))
        hrrpua = s.params.get("HRRPUA")
        vel = s.params.get("VEL")
        if (
            isinstance(hrrpua, (int, float))
            and hrrpua >= 200.0
            and "RAMP_Q" not in s.params
            and "TAU_Q" not in s.params
        ):
            step_shocks.append(f"SURF '{sid}' HRRPUA={hrrpua} kW/m^2 without RAMP_Q/TAU_Q")
        if (
            isinstance(vel, (int, float))
            and abs(vel) >= 15.0
            and "RAMP_V" not in s.params
            and "TAU_V" not in s.params
        ):
            step_shocks.append(f"SURF '{sid}' VEL={vel} m/s without RAMP_V/TAU_V")
    if step_shocks:
        findings.append(
            RootCauseItem(
                rank=0,
                category="Step-Function Shock at t=0",
                severity="PRIMARY" if (crash.t_fail_s is not None and crash.t_fail_s <= 2.0) else "SECONDARY",
                location_xyz=loc,
                evidence="; ".join(step_shocks),
                pde_mechanism="t=0 瞬间施加满功率热源或高速射流触发强压缩波与散度奇异峰值。",
                recommended_fix=(
                    "添加 2–5 s 物理平滑启动斜坡（RAMP_Q / RAMP_V 或 TAU_Q=-3.0），"
                    "对百秒级总释热量影响 <0.5%。"
                ),
            )
        )

    # 根因 5：非物理几何冲突（XB 倒置、重叠 VENT）
    geom_issues: list[str] = []
    for nl in ("OBST", "VENT", "MESH"):
        for r in records.get(nl, []):
            xb = r.params.get("XB")
            if isinstance(xb, list) and len(xb) == 6:
                if xb[0] > xb[1] or xb[2] > xb[3] or xb[4] > xb[5]:
                    geom_issues.append(f"{nl}@L{r.line_no} inverted XB={xb}")
    for i in range(len(vents)):
        xb_i = vents[i].params.get("XB")
        if not (isinstance(xb_i, list) and len(xb_i) == 6):
            continue
        for j in range(i + 1, len(vents)):
            xb_j = vents[j].params.get("XB")
            if xb_i == xb_j:
                geom_issues.append(
                    f"Overlapping VENTs at L{vents[i].line_no} & L{vents[j].line_no} XB={xb_i}"
                )
    if geom_issues:
        findings.append(
            RootCauseItem(
                rank=0,
                category="Non-Physical Geometry / Overlapping Vents",
                severity="PRIMARY" if (crash.t_fail_s is not None and crash.t_fail_s <= 0.5) else "SECONDARY",
                location_xyz=loc,
                evidence="; ".join(geom_issues),
                pde_mechanism="重叠边界条件或非法几何导致同一网格面施加矛盾通量/速度边界，引发局部奇异喷流。",
                recommended_fix="修正倒置 XB、消除重叠 &VENT；若 OPEN 紧贴羽流/排烟口，则向外延伸 1–2 m 缓冲域。",
            )
        )

    # 根因 6：刚性子模型（极薄固相/自定义化学反应）
    stiff_issues: list[str] = []
    for r in records.get("SURF", []):
        thick = r.params.get("THICKNESS")
        if isinstance(thick, (int, float)) and thick < 0.001:
            stiff_issues.append(f"SURF '{r.params.get('ID')}' THICKNESS={thick} m (<1mm)")
    for r in records.get("REAC", []):
        if "A" in r.params or "E" in r.params:
            stiff_issues.append(f"Custom Arrhenius REAC at L{r.line_no}")
    if stiff_issues:
        findings.append(
            RootCauseItem(
                rank=0,
                category="Stiff Sub-Model Instability",
                severity="POTENTIAL",
                location_xyz=loc,
                evidence="; ".join(stiff_issues),
                pde_mechanism="固相极薄层导热或刚性有限速率化学反应引入极小特征时间尺度，破坏显式推进稳定性。",
                recommended_fix=(
                    "核查固相 STRETCH_FACTOR / 最小有效厚度处理，"
                    "或以默认混合分数燃烧基准先行验证流场稳定性。"
                ),
            )
        )

    sev_order = {"PRIMARY": 0, "SECONDARY": 1, "POTENTIAL": 2}
    findings.sort(key=lambda item: sev_order.get(item.severity, 9))
    for idx, item in enumerate(findings, start=1):
        item.rank = idx
    return findings


# ---------------------------------------------------------------------------
# 5. 2核 / 4GB / 6小时 算力与内存红线估算（任务书 §4.3）
# ---------------------------------------------------------------------------


def estimate_ram_and_runtime(
    meshes: list[MeshInfo],
    t_end_s: float,
    v_max_est_m_s: float = 15.0,
    *,
    cfl_target: float = 0.9,
    ram_limit_gb: float = 3.0,
    max_hours: float = 6.0,
    sec_per_cell_step_2vcpu: float = 1.8e-6,
) -> ResourceBudgetEstimate:
    """核算总网格数、RAM_est = 1.3*(N_cells/1e6) <= 3.0 GB、CFL 时间步与 2 vCPU 预估耗时。"""
    total_cells = sum(m.cells for m in meshes)
    ram_est = 1.3 * (total_cells / 1_000_000.0)
    min_dx = min((min(m.dx, m.dy, m.dz) for m in meshes), default=0.2)
    dt_cfl = cfl_target * min_dx / max(v_max_est_m_s, 1.0)
    est_steps = max(1, int(math.ceil(t_end_s / max(dt_cfl, 1e-6))))
    est_hours = (total_cells * est_steps * sec_per_cell_step_2vcpu) / 3600.0
    non_fft = [m.id for m in meshes if not m.fft_friendly]

    return ResourceBudgetEstimate(
        total_cells=total_cells,
        ram_est_gb=round(ram_est, 4),
        ram_limit_gb=ram_limit_gb,
        ram_ok=ram_est <= ram_limit_gb,
        min_dx_m=round(min_dx, 6),
        dt_cfl_est_s=round(dt_cfl, 6),
        est_steps=est_steps,
        est_runtime_hours=round(est_hours, 3),
        runtime_ok=est_hours <= max_hours,
        non_fft_meshes=non_fft,
    )


def build_unified_diff(original_text: str, patched_text: str, filename: str = "case.fds") -> str:
    return "".join(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            patched_text.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def export_diag_schema(
    crash: CrashInfo,
    meshes: list[MeshInfo],
    root_causes: list[RootCauseItem],
) -> dict[str, Any]:
    """输出符合任务书 §3.2 标准的 cfd_diag_t22.json 字典结构。"""
    return {
        "crash_info": {
            "t_fail_s": crash.t_fail_s,
            "error_msg": crash.error_msg,
            "mesh_id": crash.mesh_id,
            "ijk": crash.ijk,
            "max_vel_m_s": crash.max_vel_m_s,
            "max_vel_err": crash.max_vel_err,
        },
        "meshes": [
            {
                "id": m.id,
                "ijk": list(m.ijk),
                "xb": list(m.xb),
                "dx": m.dx,
                "dy": m.dy,
                "dz": m.dz,
                "aspect_ratio": m.aspect_ratio,
            }
            for m in meshes
        ],
        "root_causes_detected": [
            {
                "rank": rc.rank,
                "category": rc.category,
                "severity": rc.severity,
                "location_xyz": rc.location_xyz,
                "evidence": rc.evidence,
            }
            for rc in root_causes
        ],
    }
