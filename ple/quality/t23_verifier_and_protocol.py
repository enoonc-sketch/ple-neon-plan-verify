from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ple.engineering.les_mesh_solver import (
    MAX_ASPECT_RATIO,
    MAX_FFT_PRIME_FACTOR,
    calc_d_star,
    max_prime_factor,
    verify_d_star_unit_benchmark,
)
from ple.protocol.p01_p08_guards import (
    MAX_FRAME_BYTES,
    InFlightRouter,
    ProtocolFrameError,
    ProtocolVersionError,
    ToolTimeoutError,
    check_exec_timeout,
    encode_guarded_frame,
    read_full_file_guarded,
    validate_task_frame,
    websocket_keepalive_kwargs,
)
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    VerificationResult,
)

__all__ = [
    "MAX_FRAME_BYTES",
    "InFlightRouter",
    "ProtocolContractRow",
    "ProtocolFrameError",
    "ProtocolVersionError",
    "PROTOCOL_CONTRACT_TABLE",
    "ToolTimeoutError",
    "build_t23_requirement_mapper",
    "check_exec_timeout",
    "encode_guarded_frame",
    "read_full_file_guarded",
    "validate_task_frame",
    "verify_t23_deliverables",
    "websocket_keepalive_kwargs",
]


@dataclass(frozen=True)
class ProtocolContractRow:
    case_id: str
    scenario: str
    expected_behavior: str
    test_file: str


PROTOCOL_CONTRACT_TABLE: list[ProtocolContractRow] = [
    ProtocolContractRow(
        "P-01",
        "正常 task 首帧 (protocol=1)",
        "解析 TaskContext、锁定 session",
        "tests/test_protocol_contract.py::test_p01_valid_first_frame",
    ),
    ProtocolContractRow(
        "P-02",
        "protocol != 1",
        "抛出 ProtocolVersionError 并关闭会话，零非法请求",
        "tests/test_protocol_contract.py::test_p02_unsupported_protocol",
    ),
    ProtocolContractRow(
        "P-03",
        "两请求结果乱序返回",
        "按 request_id 精确路由至对应等待者",
        "tests/test_protocol_contract.py::test_p03_out_of_order_routing",
    ),
    ProtocolContractRow(
        "P-04",
        "exec 返回 exit_code=124 / timed_out",
        "抛出 ToolTimeoutError 标记工具超时，供有限重试或重规划",
        "tests/test_protocol_contract.py::test_p04_exec_timeout_handling",
    ),
    ProtocolContractRow(
        "P-05",
        "read_file 返回 truncated=true",
        "禁止当完整文件；自动分段读取并拼接完整内容",
        "tests/test_protocol_contract.py::test_p05_truncated_read_pagination",
    ),
    ProtocolContractRow(
        "P-06",
        "收到 cancel 帧",
        "立即取消在途请求并禁止后续新请求",
        "tests/test_protocol_contract.py::test_p06_cancel_graceful_done",
    ),
    ProtocolContractRow(
        "P-07",
        ">16 MiB 帧或畸形 JSON",
        "本地发送前抛出 ProtocolFrameError 拦截，不向 evaluator 推送协议错",
        "tests/test_protocol_contract.py::test_p07_oversize_and_malformed_guard",
    ),
    ProtocolContractRow(
        "P-08",
        "长命令持续运行",
        "WS 保活参数与长命令超时解耦，避免 ping timeout 误断",
        "tests/test_protocol_contract.py::test_p08_long_command_keepalive",
    ),
]


def build_t23_requirement_mapper() -> RequirementMapper:
    """Register all 5 T23 mandatory gates on the canonical RequirementMapper."""
    mapper = RequirementMapper()

    def _check_veto1_dstar(ctx: dict[str, Any]) -> tuple[bool, str]:
        d_bench = verify_d_star_unit_benchmark()
        sol = ctx["solution"]
        payload = ctx["input_payload"]
        fires = payload.get("fires", [])
        if len(fires) < 2:
            return (
                False,
                "VETO-1 FAIL: fewer than 2 fire stages (must cover early detection + peak)",
            )
        amb = payload["ambient"]
        first_row = sol["scan_matrix"][0]
        dx = float(first_row["dx_m"])
        for f in fires:
            d_ref = calc_d_star(
                float(f["q_kw"]),
                float(amb["rho_kg_m3"]),
                float(amb["cp_kj_kg_k"]),
                float(amb["t_inf_k"]),
                float(amb.get("g_m_s2", 9.81)),
            )
            r_ref = d_ref / dx
            r_got = float(first_row["fire_stages"][f["stage"]]["d_star_over_dx"])
            if abs(r_ref - r_got) / max(r_ref, 1e-9) > 0.005:
                return False, f"VETO-1 FAIL: {f['stage']} D*/dx mismatch ({r_got} vs {r_ref:.3f})"
        return (
            True,
            f"PASS: D*(1000kW)={d_bench:.5f} m; {len(fires)} fire stages independently verified",
        )

    def _check_veto2_4d_resolution(ctx: dict[str, Any]) -> tuple[bool, str]:
        sol = ctx["solution"]
        dx_fine = float(sol["recommended_dx_fine_m"])
        row = next((r for r in sol["scan_matrix"] if abs(float(r["dx_m"]) - dx_fine) < 1e-9), None)
        if row is None:
            return False, f"VETO-2 FAIL: recommended dx={dx_fine} not in scan_matrix"
        stages = list(row["fire_stages"].values())
        early_r = min(float(s["d_star_over_dx"]) for s in stages)
        peak_r = max(float(s["d_star_over_dx"]) for s in stages)
        min_df_r = min(float(s["df_over_dx"]) for s in stages)
        ok = (
            early_r >= 4.0
            and 10.0 <= peak_r <= 16.0
            and min_df_r >= 4.0
            and float(row["min_opening_cells"]) >= 4.0
            and float(row["ceiling_jet_layers_min"]) >= 3.0
            and float(row["max_abs_snap_error_pct"]) < 1e-6
        )
        detail = (
            f"dx_fine={dx_fine}m: early D*/dx={early_r}, peak D*/dx={peak_r}, "
            f"min Df/dx={min_df_r}, min_open={row['min_opening_cells']} cells, "
            f"cj_layers={row['ceiling_jet_layers_min']}, snap_err={row['max_abs_snap_error_pct']}%"
        )
        return ok, ("PASS: " if ok else "VETO-2 FAIL: ") + detail

    def _check_gate3_gci(ctx: dict[str, Any]) -> tuple[bool, str]:
        payload = ctx["input_payload"]
        gci_res = ctx["solution"].get("gci_results", {})
        if not payload.get("gci_data"):
            has_plan = "sensitivity_plan" in ctx.get("report_sections", {})
            return (
                has_plan,
                "PASS: 3-grid sensitivity plan present"
                if has_plan
                else "FAIL: missing sensitivity plan",
            )
        for metric, res in gci_res.items():
            expected_fs = 1.25 if res["n_grids"] >= 3 else 3.0
            if abs(float(res["fs"]) - expected_fs) > 1e-9:
                return False, f"FAIL: {metric} Fs={res['fs']} != {expected_fs}"
            if res["n_grids"] >= 3 and (float(res["r21"]) < 1.3 or float(res["r32"]) < 1.3):
                return False, f"FAIL: {metric} refinement ratio < 1.3"
            if res["n_grids"] >= 3 and not res.get("in_asymptotic_range", False):
                asymp = res.get("asymptotic_ratio")
                return False, f"FAIL: {metric} asymptotic_ratio={asymp} outside [0.85, 1.15]"
        return True, f"PASS: {len(gci_res)} GCI metrics verified (Fs & asymptotic range compliant)"

    def _check_gate4_multimesh(ctx: dict[str, Any]) -> tuple[bool, str]:
        mm = ctx["solution"]["multimesh"]
        for b in mm["blocks"]:
            if any(max_prime_factor(int(n)) > MAX_FFT_PRIME_FACTOR for n in b["ijk"]):
                return False, f"FAIL: {b['mesh_id']} IJK={b['ijk']} has prime factor > 5"
            if float(b["aspect_ratio"]) > MAX_ASPECT_RATIO:
                return False, f"FAIL: {b['mesh_id']} AR={b['aspect_ratio']} > {MAX_ASPECT_RATIO}"
        if mm["nesting_ratio"] not in ("1:1", "1:2"):
            return False, f"FAIL: invalid nesting ratio {mm['nesting_ratio']}"
        if not mm["ram_compliant"]:
            return False, f"FAIL: RAM {mm['ram_est_gb']} GB > {mm['ram_limit_gb']} GB"
        if not mm["domain_volume_conserved"]:
            return False, "FAIL: multi-mesh blocks do not partition domain volume exactly"
        return True, (
            f"PASS: {len(mm['blocks'])} blocks, {mm['nesting_ratio']}, "
            f"N_total={mm['n_total']:,}, RAM={mm['ram_est_gb']} GB <= {mm['ram_limit_gb']} GB"
        )

    def _check_gate5_report_sections(ctx: dict[str, Any]) -> tuple[bool, str]:
        required = [
            "Section 1 — Executive Mesh Recommendation",
            "Section 2 — Multi-Scale Physical Resolution Analysis",
            "Section 3 — Grid Independence & ASME V&V 20 GCI Assessment",
            "Section 4 — Recommended Multi-Mesh Architecture & Computational Feasibility",
            "Section 5 — Limitations & Peer-Review Sign-Off",
        ]
        present = set(ctx.get("report_sections", {}).keys())
        missing = [s for s in required if s not in present]
        if missing:
            return False, f"FAIL: missing required report sections: {missing}"
        return True, "PASS: all 5 required deliverable sections populated"

    mapper.register(
        ExecutableRequirement(
            req_id="T23-VETO-1",
            description="D* unit law & multi-stage fires",
            target_artifact="les_mesh_solver.py",
            locator="les_mesh_solver.calc_d_star",
            mandatory=True,
            predicate=_check_veto1_dstar,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T23-VETO-2",
            description="4D resolution & zero opening snapping error",
            target_artifact="les_mesh_t23_report",
            locator="scan_matrix[dx_fine]",
            mandatory=True,
            predicate=_check_veto2_4d_resolution,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T23-GATE-3",
            description="ASME V&V 20 GCI & Fs verification",
            target_artifact="les_mesh_t23_report",
            locator="Section 3 GCI Table",
            mandatory=True,
            predicate=_check_gate3_gci,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T23-GATE-4",
            description="Multi-mesh FFT/AR/1:2/RAM<=3GB",
            target_artifact="les_mesh_t23_report",
            locator="Section 4 Multi-Mesh Config",
            mandatory=True,
            predicate=_check_gate4_multimesh,
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T23-GATE-5",
            description="5-section sign-off report completeness",
            target_artifact="les_mesh_t23_report",
            locator="Report Sections 1-5",
            mandatory=True,
            predicate=_check_gate5_report_sections,
        )
    )
    return mapper


def verify_t23_deliverables(
    context: dict[str, Any],
) -> tuple[list[VerificationResult], list[VerificationResult]]:
    """Run all T23 verification gates via canonical RequirementMapper."""
    mapper = build_t23_requirement_mapper()
    results = mapper.verify_all(context)
    return results, mapper.mandatory_failures(results)
