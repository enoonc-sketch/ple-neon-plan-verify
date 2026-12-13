from __future__ import annotations

import unittest

from ple.engineering.mep.mep_routing import (
    MepProblemSpec,
    OrthogonalStratifiedMepSolver,
    RackRowSpec,
)
from ple.engineering.mep.mep_verifier import (
    AABB,
    RouteSegment,
    ServiceSpec,
    SprinklerHead,
    SupportHanger,
    seg_to_aabb_dist_3d,
    seg_to_seg_dist_3d,
    verify_mep_solution,
)
from ple.engineering.mep.mep_workflow import (
    build_mep_requirement_mapper,
    build_mep_work_dag,
    run_mep_pipeline,
)
from ple.planner.dag import NodeStatus
from ple.quality.requirement_mapper import RequirementMapper


def _sample_services() -> dict[str, ServiceSpec]:
    return {
        "CHW": ServiceSpec(
            id="CHW",
            discipline="water",
            width_mm=219.0,
            height_mm=219.0,
            insul_mm=50.0,
            flange_mm=35.0,
            clearance_mm=50.0,
            hanger_mm=60.0,
            max_support_span_mm=3000.0,
            is_round=True,
        ),
        "POWER": ServiceSpec(
            id="POWER",
            discipline="power",
            width_mm=300.0,
            height_mm=150.0,
            clearance_mm=50.0,
            maint_top_mm=150.0,
            hanger_mm=50.0,
            max_support_span_mm=3000.0,
            is_round=False,
        ),
        "TELECOM": ServiceSpec(
            id="TELECOM",
            discipline="telecom",
            width_mm=200.0,
            height_mm=100.0,
            clearance_mm=50.0,
            maint_top_mm=150.0,
            hanger_mm=50.0,
            max_support_span_mm=3000.0,
            is_round=False,
        ),
    }


def _sample_t19_spec(
    beam_bos_mm: float = 5800.0,
    slab_soffit_mm: float = 6400.0,
    sprinkler_z_mm: float = 6100.0,
) -> MepProblemSpec:
    services = _sample_services()
    rows = [
        RackRowSpec(
            row_id=row_id,
            x_start_mm=3600.0,
            x_end_mm=24000.0,
            y_center_mm=3000.0 + idx * 4200.0,
            drop_z_mm=2400.0,
            service_drop_xs_mm={
                "CHW": [13500.0],
                "POWER": [13500.0],
                "TELECOM": [13500.0],
            },
        )
        for idx, row_id in enumerate(["A", "B", "C", "D", "E", "F"])
    ]
    crah_ports = {
        f"CRAH-{i:02d}": (
            1000.0 if i <= 11 else 26800.0,
            1800.0 + ((i - 1) % 11) * 2400.0,
            2600.0,
        )
        for i in range(1, 22)
    }
    return MepProblemSpec(
        elevations_mm={
            "slab_soffit": slab_soffit_mm,
            "governing_beam_bos": beam_bos_mm,
            "min_mep_clear": 3400.0,
        },
        services=services,
        service_sources={
            "CHW": (1800.0, 1200.0, 2600.0),
            "POWER": (2600.0, 1200.0, 2600.0),
            "TELECOM": (25200.0, 1200.0, 2600.0),
        },
        rows=rows,
        crah_ports=crah_ports,
        crah_service_id="CHW",
        obstacles=[
            AABB(
                id="KO-PDU-1A",
                kind="nec_no_water",
                bmin=(500.0, 500.0, 0.0),
                bmax=(1000.0, 1000.0, slab_soffit_mm),
            )
        ],
        sprinklers=[
            SprinklerHead(id="SP-01", pos=(10000.0, 5000.0, sprinkler_z_mm)),
        ],
        power_telecom_min_sep_mm=300.0,
        extra_verify_tol_mm=25.0,
    )


class TestT19MepVerifierAndSolver(unittest.TestCase):
    """T19 几何校验器、3D 分层求解器与工作流端到端测试（共 6 个用例）。"""

    def test_3d_geometry_distances(self) -> None:
        d_skew = seg_to_seg_dist_3d(
            (0.0, 0.0, 0.0), (10.0, 0.0, 0.0),
            (5.0, -5.0, 4.0), (5.0, 5.0, 4.0),
        )
        self.assertAlmostEqual(d_skew, 4.0, places=6)

        d_par = seg_to_seg_dist_3d(
            (0.0, 0.0, 0.0), (10.0, 0.0, 0.0),
            (0.0, 3.0, 4.0), (10.0, 3.0, 4.0),
        )
        self.assertAlmostEqual(d_par, 5.0, places=6)

        d_box = seg_to_aabb_dist_3d(
            (0.0, 0.0, 10.0), (10.0, 0.0, 10.0),
            (2.0, -1.0, 0.0), (4.0, 1.0, 5.0),
        )
        self.assertAlmostEqual(d_box, 5.0, places=5)

    def test_verifier_catches_all_flash_lite_failure_modes(self) -> None:
        services = _sample_services()
        segs = [
            RouteSegment("S-LOW", "CHW", (0.0, 0.0, 3300.0), (6000.0, 0.0, 3300.0)),
            RouteSegment(
                "S-PWR", "POWER", (0.0, 2000.0, 4200.0), (6000.0, 2000.0, 4200.0)
            ),
            RouteSegment(
                "S-TEL", "TELECOM", (0.0, 2100.0, 4200.0), (6000.0, 2100.0, 4200.0)
            ),
            RouteSegment(
                "S-SPR", "TELECOM", (0.0, 5000.0, 4900.0), (6000.0, 5000.0, 4900.0)
            ),
        ]
        rep = verify_mep_solution(
            segments=segs,
            supports=[],
            services=services,
            elevations_mm={"governing_beam_bos": 5500.0, "min_mep_clear": 3400.0},
            obstacles=[],
            sprinklers=[SprinklerHead("SP-1", (3000.0, 5000.0, 5100.0))],
            required_rows=["A", "B"],
            crah_ports={"CRAH-01": (9000.0, 9000.0, 2500.0)},
        )
        self.assertFalse(rep.gate1_geometry_pass)
        self.assertFalse(rep.gate2_coverage_pass)
        self.assertGreater(rep.violation_counts.get("clear_height", 0), 0)
        self.assertGreater(rep.violation_counts.get("power_telecom_separation", 0), 0)
        spr_viols = rep.violation_counts.get("sprinkler_obstruction_offset", 0)
        self.assertGreater(spr_viols, 0)
        self.assertGreater(rep.violation_counts.get("support", 0), 0)
        self.assertEqual(rep.crah_reached, 0)

    def test_solver_covers_6_rows_3_services_and_21_crahs_with_supports_and_drops(
        self,
    ) -> None:
        spec = _sample_t19_spec()
        sol = OrthogonalStratifiedMepSolver().solve(spec)
        r = sol.report_strict_25mm
        self.assertTrue(r.gate2_coverage_pass)
        self.assertEqual(r.crah_reached, 21)
        self.assertEqual(r.crah_total, 21)
        self.assertTrue(all(v == 1.0 for v in r.row_coverage.values()))
        self.assertTrue(all(v == 1.0 for v in r.service_coverage.values()))
        self.assertGreater(r.support_count, 50)
        self.assertGreater(r.drop_count, 21)
        self.assertGreater(len(sol.segments), 60)

    def test_solver_self_solution_passes_gate1_and_gate2_strict_25mm(self) -> None:
        """第 18 项测试：断言求解器自解输出通过独立 verify_mep_solution Gate 1 + Gate 2。"""
        for spec, expect_split in [
            (_sample_t19_spec(5800.0, 6400.0, 6100.0), False),
            (_sample_t19_spec(4800.0, 5500.0, 5100.0), True),
        ]:
            sol = OrthogonalStratifiedMepSolver().solve(spec)
            self.assertEqual(sol.horizontal_split_mode, expect_split)
            indep = verify_mep_solution(
                segments=sol.segments,
                supports=sol.supports,
                services=spec.services,
                elevations_mm=spec.elevations_mm,
                obstacles=spec.obstacles,
                sprinklers=spec.sprinklers,
                required_rows=[r.row_id for r in spec.rows],
                crah_ports=spec.crah_ports,
                power_telecom_min_sep_mm=spec.power_telecom_min_sep_mm,
                extra_tol_mm=spec.extra_verify_tol_mm,
            )
            self.assertTrue(indep.gate1_geometry_pass)
            self.assertTrue(indep.gate2_coverage_pass)
            self.assertEqual(indep.hard_clash_count, 0)
            self.assertEqual(indep.soft_clash_count, 0)
            self.assertEqual(indep.violation_counts.get("ERR_CLASH", 0), 0)
            self.assertEqual(
                indep.violation_counts.get("power_telecom_separation", 0), 0
            )
            self.assertEqual(indep.violation_counts.get("nec_no_water", 0), 0)
            self.assertEqual(indep.violation_counts.get("clear_height", 0), 0)
            self.assertEqual(
                indep.violation_counts.get("sprinkler_obstruction_offset", 0), 0
            )
            self.assertEqual(indep.crah_reached, 21)
            self.assertEqual(indep.crah_total, 21)

    def test_workflow_pipeline_integrates_canonical_modules(self) -> None:
        spec = _sample_t19_spec()
        instr = (
            "Verify and generate clash-free MEP routing for all 6 rows "
            "and 21 CRAH units; write solution.py."
        )
        dag_only = build_mep_work_dag()
        self.assertEqual(len(dag_only.validate_acyclic()), 4)
        mapper = build_mep_requirement_mapper()
        self.assertIsNotNone(mapper)

        parsed, dag, split, sol, results = run_mep_pipeline(instr, spec)
        self.assertIn("solution.py", parsed.files)
        self.assertAlmostEqual(split.work, 0.65)
        self.assertEqual(sol.report_strict_25mm.crah_reached, 21)
        self.assertEqual(len(results), 5)
        self.assertEqual(RequirementMapper.mandatory_failures(results), [])
        self.assertEqual(dag.get("W3_VERIFY_GATES").status, NodeStatus.DONE)
        self.assertEqual(dag.get("W4_EMIT_DELIVERABLES").status, NodeStatus.DONE)

    def test_support_hanger_dataclass(self) -> None:
        sup = SupportHanger("SUP-1", "CHW", "SEG-1", (1.0, 2.0, 3.0), 5000.0)
        self.assertEqual(sup.rod_top_z, 5000.0)


if __name__ == "__main__":
    unittest.main()
