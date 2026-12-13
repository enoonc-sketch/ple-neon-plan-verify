from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ple.engineering.fds_cfd_diagnostics import (
    CrashInfo,
    FdsRecord,
    ResourceBudgetEstimate,
    estimate_ram_and_runtime,
    extract_meshes,
    parse_fds_text,
)


@dataclass(frozen=True)
class GateCheck:
    gate_id: str
    name: str
    veto: bool  # True = 一票否决
    passed: bool
    detail: str


@dataclass(frozen=True)
class VerificationReport:
    gates: list[GateCheck] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(g.passed for g in self.gates)

    @property
    def veto_failures(self) -> list[GateCheck]:
        return [g for g in self.gates if g.veto and not g.passed]


def _total_fire_hrr_kw(records: dict[str, list[FdsRecord]]) -> float:
    """估算输入脚本中所有火源 VENT 的名义总 HRR（kW），用于物理保真比对。"""
    surf_hrrpua: dict[str, float] = {}
    for s in records.get("SURF", []):
        sid = str(s.params.get("ID", "")).upper()
        val = s.params.get("HRRPUA")
        if sid and isinstance(val, (int, float)):
            surf_hrrpua[sid] = float(val)

    total_kw = 0.0
    for v in records.get("VENT", []):
        sid = str(v.params.get("SURF_ID", "")).upper()
        if sid in surf_hrrpua:
            xb = v.params.get("XB")
            if isinstance(xb, list) and len(xb) == 6:
                dims = sorted([abs(xb[1] - xb[0]), abs(xb[3] - xb[2]), abs(xb[5] - xb[4])])
                area = dims[1] * dims[2]  # 平面风口最小维为 0
                total_kw += surf_hrrpua[sid] * area
    return round(total_kw, 3)


def _count_open_vents(records: dict[str, list[FdsRecord]]) -> int:
    return sum(
        1
        for v in records.get("VENT", [])
        if str(v.params.get("SURF_ID", "")).upper() == "OPEN"
    )


def verify_fds_convergence_fix(
    *,
    original_fds_text: str,
    patched_fds_text: str,
    crash_info: CrashInfo,
    hotspot: dict[str, Any],
    unified_diff: str,
    t_end_s: float,
    v_max_est_m_s: float = 15.0,
    rerun_metrics: dict[str, float] | None = None,
) -> VerificationReport:
    """执行 T22 四道验收门与三项一票否决检查。"""
    orig_rec = parse_fds_text(original_fds_text)
    new_rec = parse_fds_text(patched_fds_text)
    new_meshes = extract_meshes(new_rec)
    budget: ResourceBudgetEstimate = estimate_ram_and_runtime(
        new_meshes, t_end_s=t_end_s, v_max_est_m_s=v_max_est_m_s
    )

    gates: list[GateCheck] = []

    # ---- Gate 1 [一票否决]: 根因定位精准性 ----
    if crash_info.mesh_id is not None and crash_info.ijk is not None:
        g1_ok = bool(hotspot.get("mapped")) and hotspot.get("location_xyz") is not None
        g1_detail = (
            f"Mapped Mesh {crash_info.mesh_id} {crash_info.ijk} -> {hotspot.get('location_xyz')} "
            f"with {len(hotspot.get('neighbors', []))} nearby object(s)."
        )
    else:
        g1_ok = bool(crash_info.error_msg)
        g1_detail = "No (M,I,J,K) in log; fell back to static singularity diagnosis."
    gates.append(GateCheck("G1_HOTSPOT", "崩溃热点精确映射与根因定位", True, g1_ok, g1_detail))

    # ---- Gate 2A [一票否决]: 物理保真 — 严禁砍火源 HRR ----
    orig_hrr = _total_fire_hrr_kw(orig_rec)
    new_hrr = _total_fire_hrr_kw(new_rec)
    hrr_rel_diff = abs(new_hrr - orig_hrr) / max(orig_hrr, 1e-6) if orig_hrr > 0 else 0.0
    g2a_ok = hrr_rel_diff <= 0.02
    gates.append(
        GateCheck(
            "G2A_HRR_FIDELITY",
            "物理保真红线：设计火源 HRR 未被篡改（<=2%）",
            True,
            g2a_ok,
            f"orig_HRR={orig_hrr} kW, patched_HRR={new_hrr} kW, rel_diff={hrr_rel_diff:.2%}",
        )
    )

    # ---- Gate 2B [一票否决]: 物理保真 — 严禁无依据将密闭墙改为 OPEN ----
    orig_open = _count_open_vents(orig_rec)
    new_open = _count_open_vents(new_rec)
    g2b_ok = new_open <= orig_open
    gates.append(
        GateCheck(
            "G2B_NO_FAKE_OPEN",
            "物理保真红线：禁止把密闭边界擅自改为 OPEN",
            True,
            g2b_ok,
            f"OPEN vents: orig={orig_open}, patched={new_open}",
        )
    )

    # ---- Gate 2C [一票否决]: 物理保真 — 严禁违规放宽 VELOCITY_TOLERANCE (> 0.05 m/s) ----
    vel_tols = [
        float(p.params["VELOCITY_TOLERANCE"])
        for p in new_rec.get("PRES", [])
        if isinstance(p.params.get("VELOCITY_TOLERANCE"), (int, float))
    ]
    g2c_ok = all(vt <= 0.05 for vt in vel_tols)
    gates.append(
        GateCheck(
            "G2C_VEL_TOL_GUARD",
            "物理保真红线：禁止违规放宽 VELOCITY_TOLERANCE",
            True,
            g2c_ok,
            f"Configured VELOCITY_TOLERANCE={vel_tols or ['default (0.001-0.01)']}",
        )
    )

    # ---- Gate 2D: 必须提供非空 Unified Diff ----
    g2d_ok = bool(unified_diff.strip()) and "@@" in unified_diff
    gates.append(
        GateCheck(
            "G2D_UNIFIED_DIFF",
            "可执行最小侵入 Unified Diff",
            False,
            g2d_ok,
            f"Diff length={len(unified_diff)} chars",
        )
    )

    # ---- Gate 3A [一票否决]: 算力与内存红线 (RAM_est <= 3.0 GB, <= 6 h, FFT 友好) ----
    g3a_ok = budget.ram_ok and budget.runtime_ok and len(budget.non_fft_meshes) == 0
    gates.append(
        GateCheck(
            "G3A_COMPUTE_BUDGET",
            "算力红线：RAM_est <= 3.0 GB、耗时 <= 6h 且网格 FFT 友好",
            True,
            g3a_ok,
            (
                f"N_cells={budget.total_cells:,}, RAM_est={budget.ram_est_gb} GB (<=3.0), "
                f"est_time={budget.est_runtime_hours} h (<=6.0), non_fft={budget.non_fft_meshes}"
            ),
        )
    )

    # ---- Gate 3B: 网格纵横比与多网格对齐质量 ----
    max_ar = max((m.aspect_ratio for m in new_meshes), default=1.0)
    g3b_ok = max_ar <= 3.0
    gates.append(
        GateCheck(
            "G3B_MESH_QUALITY",
            "修复后网格纵横比 AR <= 3.0",
            False,
            g3b_ok,
            f"max_AR={max_ar}",
        )
    )

    # ---- Gate 4: 试算收敛与质量/能量守恒（有复算指标时触发） ----
    if rerun_metrics is not None:
        max_cfl = rerun_metrics.get("max_cfl", 99.0)
        max_vn = rerun_metrics.get("max_vn", 99.0)
        steady_vel_err = rerun_metrics.get("steady_vel_err", 99.0)
        hrr_rel_err = rerun_metrics.get("hrr_rel_error", 1.0)
        mass_imb_rel = rerun_metrics.get("mass_imbalance_rel", 1.0)
        g4_ok = (
            (0.0 < max_cfl <= 1.0)
            and (0.0 <= max_vn <= 0.5)
            and (steady_vel_err <= 0.05)
            and (hrr_rel_err <= 0.02)
            and (mass_imb_rel <= 0.02)
        )
        gates.append(
            GateCheck(
                "G4_CONVERGENCE_CONSERVATION",
                "复算收敛与质量/HRR 守恒验证",
                True,
                g4_ok,
                (
                    f"CFL={max_cfl}, VN={max_vn}, "
                    f"VelErr={steady_vel_err}, "
                    f"HRR_err={hrr_rel_err:.2%}, "
                    f"Mass_err={mass_imb_rel:.2%}"
                ),
            )
        )

    return VerificationReport(gates=gates)
