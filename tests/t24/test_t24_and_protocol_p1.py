from __future__ import annotations

import asyncio
import unittest
from typing import Any

from ple.engineering.t24_condensate_lcca import (
    AlternativeConfig,
    FinancialConfig,
    ThermalConfig,
    calc_thermal_utilities,
    run_lcca_yearly,
    solve_t24_from_dict,
    verify_with_upv_star,
)
from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import CycleError, NodeStatus, WorkDAG, WorkNode
from ple.planner.parser import parse_instruction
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
from ple.quality.critic import build_default_critic, measure_precision_recall
from ple.quality.requirement_mapper import (
    ExecutableRequirement,
    RequirementMapper,
    UnmappedMandatoryRequirementError,
)


def _sample_t24_payload(include_overtemp: bool = False) -> dict[str, Any]:
    alts: list[dict[str, Any]] = [
        {
            "id": "Alt-0_Base",
            "name": "Existing Repair + City Water Tempering",
            "capex_0": 15000,
            "life_yr": 10,
            "replace_cost": 45000,
            "annual_om": 4500,
            "fan_pump_kw": 0.5,
            "uses_tempering_water": True,
            "heat_recovery_eff": 0.0,
        },
        {
            "id": "Alt-1_HX",
            "name": "Plate Heat Exchanger Recovery System",
            "capex_0": 95000,
            "life_yr": 20,
            "replace_cost": 0,
            "annual_om": 2200,
            "fan_pump_kw": 1.8,
            "uses_tempering_water": False,
            "heat_recovery_eff": 0.85,
        },
    ]
    if include_overtemp:
        alts.append(
            {
                "id": "Alt-X_Hot",
                "name": "Undersized Cooler (Over-Temp)",
                "capex_0": 10000,
                "life_yr": 20,
                "replace_cost": 0,
                "annual_om": 1000,
                "fan_pump_kw": 0.2,
                "uses_tempering_water": False,
                "heat_recovery_eff": 0.0,
                "actual_t_out_c": 64.0,
            }
        )
    return {
        "financial": {
            "study_period_yr": 20,
            "rate_basis": "real",
            "discount_rate": 0.03,
            "general_inflation": 0.025,
            "elec_usd_kwh": 0.14,
            "elec_real_esc": 0.01,
            "gas_usd_therm": 1.25,
            "gas_real_esc": 0.015,
            "water_sewer_usd_m3": 3.80,
            "om_real_esc": 0.0,
        },
        "thermal": {
            "m_dot_kg_s": 0.80,
            "t_in_c": 92.0,
            "t_out_target_c": 58.0,
            "t_cold_water_c": 15.0,
            "cp_kj_kg_k": 4.19,
            "hours_per_yr": 4500,
            "boiler_eff": 0.82,
        },
        "alternatives": alts,
    }


def _check_gate(ctx: dict[str, Any], gate_id: str) -> tuple[bool, str]:
    for g in ctx.get("gates", []):
        if g.gate_id == gate_id:
            return bool(g.passed), str(g.detail)
    return False, f"Missing gate {gate_id}"


def _build_t24_mapper() -> RequirementMapper:
    mapper = RequirementMapper()
    mapper.register(
        ExecutableRequirement(
            req_id="T24-R01",
            description="POTW discharge temperature <= 60°C enforced",
            target_artifact="lcca_ledger.json",
            locator="gates[G1_POTW_DISCHARGE]",
            mandatory=True,
            predicate=lambda ctx: _check_gate(ctx, "G1_POTW_DISCHARGE"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T24-R02",
            description="Fisher consistency & dual water/sewer + boiler_eff",
            target_artifact="lcca_ledger.json",
            locator="gates[G2,G3]",
            mandatory=True,
            predicate=lambda ctx: (
                _check_gate(ctx, "G2_FISHER_CONSISTENCY")[0]
                and _check_gate(ctx, "G3_THERMAL_UTILITY_RULES")[0],
                "G2+G3 verified",
            ),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T24-R03",
            description="Yearly DCF vs NIST 135 UPV* abs diff < $0.01",
            target_artifact="lcca_ledger.json",
            locator="gates[G5_YEARLY_VS_UPV_STAR]",
            mandatory=True,
            predicate=lambda ctx: _check_gate(ctx, "G5_YEARLY_VS_UPV_STAR"),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T24-R04",
            description="Report contains all 5 mandatory sections",
            target_artifact="report.md",
            locator="Section 1..5",
            mandatory=True,
            predicate=lambda ctx: (
                all(f"Section {i}" in str(ctx.get("report_text", "")) for i in range(1, 6)),
                "All 5 sections present",
            ),
        )
    )
    mapper.register(
        ExecutableRequirement(
            req_id="T24-R05",
            description="Breakeven NS=0 thresholds computed via brentq",
            target_artifact="lcca_ledger.json",
            locator="breakevens",
            mandatory=True,
            predicate=lambda ctx: (bool(ctx.get("breakevens")), f"{len(ctx.get('breakevens', {}))} params"),
        )
    )
    return mapper


class TestProtocolP01ToP08(unittest.TestCase):
    """Real tests against T17 v3 canonical ple/protocol/p01_p08_guards.py (zero mocks)."""

    def test_p01_valid_handshake(self) -> None:
        ctx = validate_task_frame(
            {
                "protocol": 1,
                "session_id": "sess-t24-01",
                "instruction": "Run T24 heat-rejection LCCA",
                "timeout_s": 21600.0,
                "workspace_dir": ".",
            }
        )
        self.assertEqual(ctx.protocol, 1)
        self.assertEqual(ctx.session_id, "sess-t24-01")
        self.assertAlmostEqual(ctx.timeout_s, 21600.0)

    def test_p02_unsupported_protocol_version(self) -> None:
        with self.assertRaises(ProtocolVersionError):
            validate_task_frame(
                {"protocol": 2, "session_id": "sess-bad", "instruction": "t24", "timeout_s": 600.0}
            )

    def test_p03_out_of_order_request_routing(self) -> None:
        async def _run() -> tuple[str, str]:
            router = InFlightRouter()
            f1 = router.register("req-1")
            f2 = router.register("req-2")
            self.assertTrue(router.resolve({"request_id": "req-2", "stdout": "second"}))
            self.assertTrue(router.resolve({"request_id": "req-1", "stdout": "first"}))
            r1 = await f1
            r2 = await f2
            return str(r1["stdout"]), str(r2["stdout"])

        out1, out2 = asyncio.run(_run())
        self.assertEqual((out1, out2), ("first", "second"))

    def test_p04_exec_timeout_replan(self) -> None:
        check_exec_timeout({"exit_code": 0, "timed_out": False})
        with self.assertRaises(ToolTimeoutError):
            check_exec_timeout({"exit_code": 124, "timed_out": True})

    def test_p05_read_file_truncated_guard(self) -> None:
        chunks = [
            {"content": "line1\nline2", "truncated": True},
            {"content": "line3\nline4", "truncated": False},
        ]
        calls: list[tuple[str, int, int]] = []

        async def _reader(path: str, start: int, end: int) -> dict[str, Any]:
            idx = len(calls)
            calls.append((path, start, end))
            return chunks[idx]

        full = asyncio.run(read_full_file_guarded(_reader, "lcca_t24.json", chunk_lines=2))
        self.assertEqual(full, "line1\nline2\nline3\nline4")
        self.assertEqual(len(calls), 2)

    def test_p06_cancel_stops_and_finalizes(self) -> None:
        async def _run() -> None:
            router = InFlightRouter()
            fut = router.register("req-live")
            router.handle_cancel()
            self.assertTrue(router.cancelled)
            self.assertTrue(fut.cancelled())
            with self.assertRaises(asyncio.CancelledError):
                router.register("req-after-cancel")

        asyncio.run(_run())

    def test_p07_oversized_and_nan_blocked(self) -> None:
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"data": float("nan")})
        with self.assertRaises(ProtocolFrameError):
            encode_guarded_frame({"blob": "x" * (MAX_FRAME_BYTES + 1)})
        ok_bytes = encode_guarded_frame({"type": "ping", "ok": True})
        self.assertIn(b'"ping"', ok_bytes)

    def test_p08_long_command_keepalive(self) -> None:
        kw = websocket_keepalive_kwargs(command_timeout_s=600.0)
        self.assertEqual(kw["ping_interval"], 20.0)
        self.assertGreaterEqual(kw["ping_timeout"], 60.0)
        self.assertEqual(kw["max_size"], MAX_FRAME_BYTES)


class TestCanonicalModulesAndT24(unittest.TestCase):
    """Canonical T17 v3 four-module tests, T27 v3 52-sample Critic test, and T24 LCCA tests (zero mocks)."""

    def test_dag_cycle_and_blocked_propagation(self) -> None:
        dag = WorkDAG(
            [
                WorkNode("W1_INGEST", "Ingest T24 JSON", "PLAN"),
                WorkNode("W2_THERMAL", "Thermal calc", "WORK", depends_on=["W1_INGEST"], max_retries=0),
                WorkNode("W3_LCCA_DUAL", "LCCA yearly + UPV*", "WORK", depends_on=["W2_THERMAL"]),
            ]
        )
        self.assertEqual(dag.validate_acyclic(), ["W1_INGEST", "W2_THERMAL", "W3_LCCA_DUAL"])
        blocked = dag.mark_failed("W2_THERMAL", "POTW violation")
        self.assertEqual(blocked, ["W3_LCCA_DUAL"])
        self.assertEqual(dag.get("W3_LCCA_DUAL").status, NodeStatus.BLOCKED)

        with self.assertRaises(CycleError):
            WorkDAG(
                [
                    WorkNode("a", "A", "WORK", depends_on=["b"]),
                    WorkNode("b", "B", "WORK", depends_on=["a"]),
                ]
            )

    def test_budget_cancel_window(self) -> None:
        now = [0.0]
        bm = BudgetManager(total_timeout_s=3600.0, clock=lambda: now[0])
        self.assertFalse(bm.must_enter_finalize())
        bm.mark_cancelled()
        self.assertTrue(bm.must_enter_finalize())
        now[0] = 3590.0
        self.assertLessEqual(bm.safe_call_timeout_s(60.0, "FINALIZE"), 5.0)

    def test_parser_extracts_standards_and_constraints(self) -> None:
        text = "Verify lcca_t24.json and report.md per ASCE 7-22; ensure DCR <= 1.0 and <= 60 deg."
        res = parse_instruction(text)
        self.assertIn("verify", res.verbs)
        self.assertIn("lcca_t24.json", res.files)
        self.assertIn("ASCE 7-22", res.standards)
        self.assertTrue(any("DCR <= 1.0" in c for c in res.constraints))

    def test_t24_upv_star_exact_match(self) -> None:
        raw = _sample_t24_payload(include_overtemp=False)
        fin = FinancialConfig.from_dict(raw["financial"])
        thermal = ThermalConfig.from_dict(raw["thermal"])
        alt = AlternativeConfig.from_dict(raw["alternatives"][1])
        util = calc_thermal_utilities(alt, thermal, fin)
        yr = run_lcca_yearly(alt, util, fin)
        chk = verify_with_upv_star(alt, util, fin, yr)
        self.assertTrue(chk["passed"])
        self.assertLess(chk["lcc_abs_diff"], 0.01)

    def test_critic_shared_52_samples_and_t24_precision_recall(self) -> None:
        critic = build_default_critic(load_samples=True)
        full_report = measure_precision_recall(critic=critic)
        self.assertEqual(full_report.total, 52)
        self.assertEqual(full_report.defect_total, 44)
        self.assertEqual(full_report.clean_total, 8)
        self.assertEqual(full_report.precision, 1.0)
        self.assertEqual(full_report.recall, 1.0)

        t24_report = measure_precision_recall(critic=critic, source_filter="T24")
        self.assertGreaterEqual(t24_report.defect_total, 7)
        self.assertEqual(t24_report.precision, 1.0)
        self.assertEqual(t24_report.recall, 1.0)

    def test_canonical_parser_files_and_formats(self) -> None:
        text = "Calculate and compare lcca_t24.json, export Excel xlsx and pdf report."
        parsed = parse_instruction(text)
        self.assertIn("lcca_t24.json", parsed.files)
        self.assertIn("xlsx", parsed.formats)
        self.assertIn("pdf", parsed.formats)
        self.assertIn("calculate", parsed.verbs)

    def test_canonical_dag_six_stage_t24_and_inject_repair(self) -> None:
        dag = WorkDAG(
            [
                WorkNode("W1_INGEST", "Ingest", "PLAN"),
                WorkNode("W2_THERMAL", "Thermal", "WORK", depends_on=["W1_INGEST"]),
                WorkNode("W3_LCCA_DUAL", "LCCA Dual", "WORK", depends_on=["W2_THERMAL"]),
                WorkNode("W4_SENS_BRENTQ", "Sensitivity", "WORK", depends_on=["W3_LCCA_DUAL"]),
                WorkNode("W5_DELIVERABLES", "Deliverables", "WORK", depends_on=["W4_SENS_BRENTQ"]),
                WorkNode("W6_VERIFY_MAP", "Verify", "VERIFY", depends_on=["W5_DELIVERABLES"], max_retries=0),
            ]
        )
        self.assertEqual(
            dag.validate_acyclic(),
            ["W1_INGEST", "W2_THERMAL", "W3_LCCA_DUAL", "W4_SENS_BRENTQ", "W5_DELIVERABLES", "W6_VERIFY_MAP"],
        )
        for nid in ["W1_INGEST", "W2_THERMAL", "W3_LCCA_DUAL", "W4_SENS_BRENTQ", "W5_DELIVERABLES"]:
            dag.mark_done(nid)
        dag.mark_failed("W6_VERIFY_MAP", "Report missing section")
        dag.inject_repair(
            WorkNode("W6_REPAIR", "Repair report", "REPAIR", depends_on=["W5_DELIVERABLES"]),
            target_verify_node_id="W6_VERIFY_MAP",
        )
        self.assertEqual([n.node_id for n in dag.ready_queue()], ["W6_REPAIR"])

    def test_canonical_budget_split_and_300s_finalize_cap(self) -> None:
        bm = BudgetManager(total_timeout_s=21600.0)
        self.assertIsInstance(bm.split, BudgetSplit)
        self.assertAlmostEqual(bm.phase_budget_s("PLAN"), 2160.0)
        self.assertAlmostEqual(bm.phase_budget_s("WORK"), 14040.0)
        self.assertAlmostEqual(bm.phase_budget_s("VERIFY"), 3672.0)
        self.assertAlmostEqual(bm.phase_budget_s("FINALIZE"), 300.0)

    def test_canonical_requirement_mapper_unmapped_error_and_exec(self) -> None:
        bad_mapper = RequirementMapper()
        with self.assertRaises(UnmappedMandatoryRequirementError):
            bad_mapper.register(
                ExecutableRequirement(
                    req_id="T24-BAD",
                    description="Unmapped mandatory requirement",
                    target_artifact="report.md",
                    locator="Section 1",
                    mandatory=True,
                    predicate=None,
                )
            )

        out = solve_t24_from_dict(_sample_t24_payload(include_overtemp=True))
        out["report_text"] = "Section 1\nSection 2\nSection 3\nSection 4\nSection 5"
        mapper = _build_t24_mapper()
        results = mapper.verify_all(out)
        self.assertEqual(len(results), 5)
        self.assertEqual(mapper.mandatory_failures(results), [])

    def test_t24_life_15_replace_esc_002_residual_alignment(self) -> None:
        raw = _sample_t24_payload(include_overtemp=False)
        raw["financial"]["replace_real_esc"] = 0.02
        fin = FinancialConfig.from_dict(raw["financial"])
        thermal = ThermalConfig.from_dict(raw["thermal"])
        alt_15 = AlternativeConfig.from_dict(
            {
                "id": "Alt-2_AirCooled_15yr",
                "name": "Air-Cooled Condenser (15-yr life)",
                "capex_0": 60000,
                "life_yr": 15,
                "replace_cost": 50000,
                "annual_om": 3000,
                "fan_pump_kw": 2.5,
                "uses_tempering_water": False,
                "heat_recovery_eff": 0.0,
            }
        )
        util = calc_thermal_utilities(alt_15, thermal, fin)
        yr = run_lcca_yearly(alt_15, util, fin)
        chk = verify_with_upv_star(alt_15, util, fin, yr)

        expected_rep_15 = 50000.0 * (1.02**15)
        expected_resid_20 = expected_rep_15 * (10.0 / 15.0)
        expected_pv_resid = expected_resid_20 / (1.03**20)
        self.assertAlmostEqual(yr.pv_residual, expected_pv_resid, places=4)
        self.assertGreater(yr.pv_residual, 0.0)
        self.assertTrue(chk["passed"])
        self.assertLess(chk["lcc_abs_diff"], 0.01)

    def test_t24_end_to_end_gates_and_brentq(self) -> None:
        out = solve_t24_from_dict(_sample_t24_payload(include_overtemp=True))
        self.assertEqual(out["recommended_alt_id"], "Alt-1_HX")
        self.assertFalse(out["utilities"]["Alt-X_Hot"].potw_compliant)
        self.assertTrue(all(g.passed for g in out["gates"]))

        self.assertAlmostEqual(out["results"]["Alt-0_Base"].lcc, 699926.44, delta=0.05)
        self.assertAlmostEqual(out["results"]["Alt-1_HX"].lcc, -243833.74, delta=0.05)
        self.assertAlmostEqual(out["results"]["Alt-1_HX"].ns, 943760.18, delta=0.05)
        self.assertFalse(out["breakevens"]["gas_usd_therm"]["flips_in_domain"])
        self.assertTrue(out["breakevens"]["hours_per_yr"]["flips_in_domain"])
        self.assertTrue(out["breakevens"]["target_capex_0"]["flips_in_domain"])
        self.assertAlmostEqual(out["breakevens"]["hours_per_yr"]["threshold"], 57.88, delta=0.1)
        self.assertAlmostEqual(out["breakevens"]["target_capex_0"]["threshold"], 1_038_760.18, delta=1.0)
